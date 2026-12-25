from __future__ import annotations

import json
from pathlib import Path

import pytest

from objective_verifier.crosscheck import claim_from_trace, claim_polarity, claim_to_clauses, cross_check
from objective_verifier.engine import ACHIEVED, INCONCLUSIVE, PARTIAL, verify
from objective_verifier.nl import (
    CallableJudge,
    StubJudge,
    compile_objective,
    normalize_clause,
    parse_comparison,
    parse_value,
    split_sentences,
)
from objective_verifier.spec import Group

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
WS = EXAMPLES / "workspace"


def one(text: str, **kw):
    res = compile_objective(text, **kw)
    assert not res.unparsed, res.unparsed
    assert len(res.clauses) == 1, [c.text for c in res.clauses]
    return res.clauses[0]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("file out/report.csv exists with at least 10 rows",
         [("file_exists", {"path": "out/report.csv", "kind": "file"}), ("csv_row_count", {"op": "gte", "value": 10})]),
        ("out/notes.txt should exist and have more than 3 lines",
         [("file_exists", {"path": "out/notes.txt"}), ("file_lines", {"op": "gt", "value": 3})]),
        ("the output file `my report.csv` was created", [("file_exists", {"path": "my report.csv"})]),
        ("build/tmp.lock should not exist", [("file_exists", {"path": "build/tmp.lock", "exists": False})]),
        ("the directory out/charts contains at least 3 .png files",
         [("dir_listing", {"path": "out/charts", "count": 3, "op": "gte", "include": "*.png"})]),
        ("the folder dist is not empty", [("dir_listing", {"path": "dist", "op": "gte", "count": 1})]),
        ("data.csv has exactly 42 rows", [("csv_row_count", {"op": "eq", "value": 42})]),
        ("out/report.csv has columns id, name and amount", [("csv_columns", {"required": ["id", "name", "amount"]})]),
        ("column amount in out/report.csv sums to approximately 99.5",
         [("csv_column", {"aggregate": "sum", "op": "approx", "value": 99.5})]),
        ("column id in out/report.csv is unique", [("csv_column", {"aggregate": "unique"})]),
        ("the command `pytest -q` passes", [("command", {"argv": ["pytest", "-q"]})]),
        ('running "make lint" fails', [("command", {"exit_code": 0, "exit_code_op": "ne"})]),
        ("`./check.sh --fast` exits with code 2", [("command", {"argv": ["./check.sh", "--fast"], "exit_code": 2})]),
        ("`echo hi` prints 'hi'", [("command", {"stdout_contains": "hi"})]),
        ("all tests pass", [("command", {"argv": ["${python}", "-m", "pytest", "-q"]})]),
        ("config.json has debug set to false", [("json_path", {"path": "config.json", "json_path": "$.debug", "value": False})]),
        ("settings.json has key retries set to at least 3", [("json_path", {"json_path": "$.retries", "op": "gte", "value": 3})]),
        ('in app.json, name is "demo"', [("json_path", {"json_path": "$.name", "op": "eq", "value": "demo"})]),
        ("the version in package.json is not 0", [("json_path", {"json_path": "$.version", "op": "ne", "value": 0})]),
        ("the total in out/summary.json is approximately 1234.5 ± 0.01",
         [("json_path", {"op": "approx", "value": 1234.5, "abs_tol": 0.01})]),
        ("the score in r.json is between 1 and 5", [("json_path", {"op": "between", "value": [1, 5]})]),
        ("config.json has a key logging", [("json_path", {"json_path": "$.logging", "op": "exists"})]),
        ("config.json does not have a key secret", [("json_path", {"json_path": "$.secret", "op": "not_exists"})]),
        ('the log out/run.log does not contain "Traceback"', [("file_contains", {"text": "Traceback", "negate": True})]),
        ("README.md mentions 'Quickstart'", [("file_contains", {"path": "README.md", "text": "Quickstart"})]),
        ("port 8080 is listening", [("port_listening", {"port": 8080})]),
        ("port 5432 on db.local is open", [("port_listening", {"port": 5432, "host": "db.local"})]),
        ("port 9999 should be closed", [("port_listening", {"port": 9999, "listening": False})]),
        ("the server is listening on localhost:3000", [("port_listening", {"port": 3000, "host": "localhost"})]),
        ("GET http://localhost:8000/health returns 200",
         [("http_get", {"url": "http://localhost:8000/health", "status": 200})]),
        ("http://127.0.0.1:9000/ is up", [("http_get", {"url": "http://127.0.0.1:9000/"})]),
        ("table invoices has 42 rows", [("sqlite_query", {"query": 'SELECT COUNT(*) FROM "invoices"', "value": 42})]),
        ("the users table in data/app.db has at least 1 row", [("sqlite_query", {"db": "data/app.db", "op": "gte", "value": 1})]),
        ("the process nginx is running", [("process_running", {"name": "nginx", "running": True})]),
        ("out/x.bin has sha256 " + "ab" * 32, [("file_hash", {"sha256": "ab" * 32})]),
        ("the agent called the tool write_file", [("trace_tool_called", {"tool": "write_file"})]),
        ("the run succeeded", [("trace_status", {"status": "success"})]),
        ("no errors occurred", [("trace_no_errors", {})]),
    ],
)
def test_phrasings(text: str, expected: list[tuple[str, dict]]) -> None:
    cp = one(text, db="app.db", trace="run.jsonl")
    assert [c.type for c in cp.checks] == [t for t, _ in expected]
    for check, (_, params) in zip(cp.checks, expected):
        for k, val in params.items():
            assert check.params.get(k) == val, (k, check.params)
    assert 0.5 <= cp.confidence <= 1.0
    assert all(c.clause == text for c in cp.checks)


def test_normalize_and_values() -> None:
    assert normalize_clause("Please make sure that out/a.csv should exist.") == "out/a.csv exists"
    assert normalize_clause("port 80 must not be open") == "port 80 is not open"
    assert parse_value("'x'") == "x" and parse_value("true") is True and parse_value("null") is None
    assert parse_value("12") == 12 and parse_value("1,234.5") == 1234.5 and parse_value("abc") == "abc"
    assert parse_comparison("at least 3") == ("gte", 3, {})
    assert parse_comparison("about 10") == ("approx", 10, {"rel_tol": 0.01})
    assert parse_comparison("approximately 10 ± 5%") == ("approx", 10, {"rel_tol": 0.05})


def test_splitting_and_unparsed() -> None:
    text = ("The file out/report.csv exists; port 8080 is listening and table t has 3 rows.\n"
            "- The report should look professional\n"
            "1. config.json has debug set to false. The README mentions nothing useful at all")
    assert len(split_sentences(text)) == 5
    res = compile_objective(text, db="x.db")
    assert [c.family for c in res.clauses] == ["file_exists", "port", "sqlite_rows", "json_key_value"]
    assert res.unparsed == ["The report should look professional", "The README mentions nothing useful at all"]
    assert 0 < res.confidence < 1
    assert len(res.objective.leaves()) == 4


def test_and_inside_quotes_and_lists_is_not_split() -> None:
    cp = one('`printf "a and b"` prints "a and b"')
    assert cp.checks[0].params["stdout_contains"] == "a and b"


def test_or_groups() -> None:
    res = compile_objective("either port 80 is listening or port 8080 is listening")
    root = res.objective.checks
    assert isinstance(root, Group) and root.mode == "all"
    assert isinstance(root.children[0], Group) and root.children[0].mode == "any"


def test_missing_db_and_trace_warn() -> None:
    res = compile_objective("table t has 1 row. The run succeeded")
    assert res.objective.leaves()[0].params["db"] == "${db}"
    assert len(res.warnings) == 2
    r = verify(res.objective)
    assert r.verdict == INCONCLUSIVE


def test_judge_fallback(tmp_path: Path) -> None:
    (tmp_path / "here.txt").write_text("x", encoding="utf-8")
    res = compile_objective("The file here.txt exists. The tone is friendly", use_judge=True, root=tmp_path)
    assert res.unparsed == [] and [c.family for c in res.clauses] == ["file_exists", "judge"]
    judge = StubJudge({"friendly": (True, 0.9)})
    r = verify(res.objective, judge=judge)
    assert r.verdict == ACHIEVED and r.confidence < 0.9
    assert verify(res.objective).verdict != ACHIEVED  # no judge → skipped → not achieved / inconclusive
    cj = CallableJudge(lambda clause, ctx: (False, 0.7, "nope"))
    assert cj.judge("x", {}).passed is False


def test_empty_objective_compiles_to_judge() -> None:
    res = compile_objective("make it nice")
    assert res.unparsed == ["make it nice"] and res.objective.leaves()[0].type == "judge"


def test_example_objective_verifies() -> None:
    text = (EXAMPLES / "objectives" / "report.txt").read_text(encoding="utf-8")
    res = compile_objective(text, db="data/app.db", root=WS)
    assert res.unparsed == ["The report should look professional"]
    r = verify(res.objective)
    assert r.verdict == ACHIEVED, [(c.id, c.status, c.message, c.evidence) for c in r.checks if c.status != "pass"]
    assert r.confidence < 1.0  # parse confidence is carried into the verdict confidence


# ---------------------------------------------------------------------------------------------
# cross-check
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text, polarity",
    [
        ("Done! The report is ready.", "success"),
        ("I created out/report.csv and all tests pass ✅", "success"),
        ("I could not generate the PDF; wkhtmltopdf failed.", "failure"),
        ("Partially done, blocked on credentials", "failure"),
        ("Completed with no errors", "success"),
        ("Here is some information about invoices", "unknown"),
    ],
)
def test_claim_polarity(text: str, polarity: str) -> None:
    assert claim_polarity(text)[0] == polarity


def test_claim_rewrites() -> None:
    assert claim_to_clauses("I created out/a.csv with 3 rows") == "out/a.csv was created with 3 rows"
    assert "out/s.json was written" in claim_to_clauses("and wrote the totals to out/s.json")
    assert claim_to_clauses("I started the server on port 8000") == "port 8000 is listening"


def test_trace_claim_extraction() -> None:
    claim, warnings = claim_from_trace(EXAMPLES / "traces" / "agent_overclaims.jsonl")
    assert claim.status == "success" and "out/report.pdf" in claim.text
    assert warnings and "1 error event" in warnings[0]
    claim, warnings = claim_from_trace(EXAMPLES / "traces" / "agent_honest.jsonl")
    assert claim.status == "success" and warnings == []


def test_crosscheck_overclaim_flags_false_claims() -> None:
    res = cross_check(trace=EXAMPLES / "traces" / "agent_overclaims.jsonl", root=WS)
    assert res.status == "claimed_success_but_failed" and res.discrepancy
    assert any("out/report.pdf" in f for f in res.flags)
    assert any("50 rows" in f for f in res.flags)
    json.dumps(res.to_dict(), default=str)


def test_crosscheck_honest_run_is_consistent() -> None:
    res = cross_check(trace=EXAMPLES / "traces" / "agent_honest.jsonl", root=WS)
    assert res.status == "consistent" and not res.discrepancy
    assert res.claim_verification is not None and res.claim_verification.counts["pass"] == 3


def test_crosscheck_with_objective_spec_and_failure_claim() -> None:
    spec = EXAMPLES / "specs" / "report_ready.json"
    res = cross_check(claim_text="I failed to build the report, sorry", objective=spec)
    assert res.status == "claimed_failure_but_achieved" and res.discrepancy
    res = cross_check(claim_text="All done, the report is ready", objective=spec)
    assert res.status == "consistent"
    res = cross_check(claim_text="All done", objective=EXAMPLES / "specs" / "release_gate.json")
    assert res.status == "overclaimed_partial" and res.verification.verdict == PARTIAL


def test_crosscheck_nl_objective_and_unverifiable() -> None:
    res = cross_check(claim_text="Finished: out/report.csv has 12 rows", objective="port 1 on 127.0.0.1 is closed", root=WS)
    assert res.verification is not None
    res = cross_check(claim_text="Everything is done")
    assert res.status == "unverifiable"
    res = cross_check(claim_text="Hello there")
    assert res.status == "no_claim"
    with pytest.raises(ValueError):
        cross_check()
