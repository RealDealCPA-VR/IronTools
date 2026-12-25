from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from objective_verifier.checks import CheckResult, Context, explain_check, run_check
from objective_verifier.compare import CompareError, compare, to_number
from objective_verifier.crosscheck import claim_polarity, claim_to_clauses, cross_check
from objective_verifier.engine import ACHIEVED, NOT_ACHIEVED, PARTIAL, verify
from objective_verifier.jsonpath import JsonPathError, tokenize
from objective_verifier.nl import compile_objective, parse_value, split_sentences
from objective_verifier.report import render_junit
from objective_verifier.spec import Check, Objective, SpecError, parse_objective

TOOL = Path(__file__).resolve().parents[1]


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "objective_verifier", *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=TOOL, env=env, timeout=120)


def _ctx(root: Path, **kw) -> Context:
    return Context(objective=Objective("t", Check("file_exists", {"path": "."}), root=root), **kw)


def test_spec_validation_and_var_cycles(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SpecError):
        parse_objective({"checks": [{"type": "file_exists", "path": "a", "weight": True}]})
    with pytest.raises(SpecError):
        parse_objective({"checks": [{"type": "file_exists", "path": "a", "weight": float("nan")}]})
    with pytest.raises(SpecError):
        parse_objective({"checks": [{"type": "file_exists", "path": "a", "confidence": "high"}]})
    with pytest.raises(SpecError):
        parse_objective({"checks": {"all": [{"type": "file_exists", "path": "a"}], "any": [{"type": "file_exists", "path": "b"}]}})
    with pytest.raises(SpecError):
        parse_objective({"checks": [{"type": "file_exists", "path": "a"}], "meta": "bad"})
    with pytest.raises(SpecError):
        parse_objective({"checks": [{"type": "file_exists", "path": "a"}], "partial_threshold": True})

    # Circular variable definitions raise SpecError instead of silently stopping
    obj = parse_objective({"vars": {"a": "${b}", "b": "${a}"}, "checks": [{"type": "file_exists", "path": "${a}"}]})
    with pytest.raises(SpecError, match="circular"):
        obj.substitute("${a}")

    # Environment variable values containing ${...} are not recursively expanded
    monkeypatch.setenv("OV_LITERAL_VAR", "literal_${not_defined}")
    obj2 = parse_objective({"checks": [{"type": "file_exists", "path": "x"}]})
    assert obj2.substitute("${env:OV_LITERAL_VAR}") == "literal_${not_defined}"


def test_compare_and_jsonpath_edge_cases() -> None:
    assert to_number("Nan") is None
    assert to_number("inf") is None
    assert to_number("-Infinity") is None
    assert to_number(float("nan")) is None
    assert to_number(float("inf")) is None
    assert to_number("42%") == 42.0
    assert to_number("42%%") is None

    assert compare(None, "contains", "None") is False
    assert compare(None, "not_contains", "None") is True
    assert compare(None, "startswith", "No") is False
    assert compare(None, "endswith", "ne") is False
    assert compare(None, "regex", "None") is False

    with pytest.raises(CompareError):
        compare("abc", "regex", "[unclosed")
    with pytest.raises(CompareError):
        compare(1, "approx", 1, abs_tol=-0.1)
    with pytest.raises(CompareError):
        compare("abc", "len_eq", True)
    with pytest.raises(JsonPathError):
        tokenize("   ")


def test_checks_hardening(tmp_path: Path) -> None:
    # explain_check honors file_absent alias
    assert "does not exist" in explain_check(Check("file_absent", {"path": "tmp.lock"}))

    # file_exists supports non_empty on directories and rejects invalid kind
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    assert run_check(Check("file_exists", {"path": "empty_dir", "kind": "dir", "non_empty": True}), _ctx(tmp_path)).status == "fail"
    (empty_dir / "f.txt").write_text("x", encoding="utf-8")
    assert run_check(Check("file_exists", {"path": "empty_dir", "kind": "dir", "non_empty": True}), _ctx(tmp_path)).status == "pass"
    assert run_check(Check("file_exists", {"path": "empty_dir", "kind": "directory"}), _ctx(tmp_path)).status == "error"

    # file_contains multiline regex & text report real line numbers in evidence
    log = tmp_path / "multi.log"
    log.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    r = run_check(Check("file_contains", {"path": "multi.log", "regex": r"beta.*gamma", "flags": "s"}), _ctx(tmp_path))
    assert r.status == "pass" and "L2:" in r.evidence
    r2 = run_check(Check("file_contains", {"path": "multi.log", "text": "beta\ngamma"}), _ctx(tmp_path))
    assert r2.status == "pass" and "L2:" in r2.evidence
    assert run_check(Check("file_contains", {"path": "multi.log", "text": ""}), _ctx(tmp_path)).status == "error"

    # json_path invalid match mode errors
    assert run_check(Check("json_path", {"json": {"a": 1}, "json_path": "$.a", "match": "every", "value": 1}), _ctx(tmp_path)).status == "error"

    # csv_columns exact reports unexpected extra columns
    csv_p = tmp_path / "c.csv"
    csv_p.write_text("a,b,extra\n1,Nan,3\n", encoding="utf-8")
    r_cols = run_check(Check("csv_columns", {"path": "c.csv", "required": ["a", "b"], "exact": True}), _ctx(tmp_path))
    assert r_cols.status == "fail" and "extra" in r_cols.message

    # csv_column rejects out-of-range / negative integer index and non-numeric cells in sum
    assert run_check(Check("csv_column", {"path": "c.csv", "column": -1, "aggregate": "sum", "value": 3}), _ctx(tmp_path)).status == "error"
    assert run_check(Check("csv_column", {"path": "c.csv", "column": 99, "aggregate": "count", "value": 0}), _ctx(tmp_path)).status == "error"
    assert run_check(Check("csv_column", {"path": "c.csv", "column": "b", "aggregate": "sum", "value": 0}), _ctx(tmp_path)).status == "error"

    # dir_listing accepts single string for contains / not_contains
    assert run_check(Check("dir_listing", {"path": ".", "contains": "c.csv", "not_contains": "*.pdf"}), _ctx(tmp_path)).status == "pass"

    # command missing cwd errors rather than falsely claiming executable not found
    r_cwd = run_check(Check("command", {"argv": [sys.executable, "-c", "print(1)"], "cwd": "no_such_dir"}), _ctx(tmp_path))
    assert r_cwd.status == "error" and "working directory" in r_cwd.message

    # command string argv with unquoted sys.executable works on Windows too
    r_cmd = run_check(Check("command", {"cmd": f"{sys.executable} -c \"print('winok')\"", "stdout_contains": "winok"}), _ctx(tmp_path))
    assert r_cmd.status == "pass"

    # sqlite row_count counts beyond max_rows and handles spaces/# in path
    db_dir = tmp_path / "dir #1"
    db_dir.mkdir()
    db_path = db_dir / "my db#2.sqlite"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE n (v INTEGER)")
        conn.executemany("INSERT INTO n VALUES (?)", [(i,) for i in range(15)])
    conn.close()
    r_sql = run_check(Check("sqlite_query", {"db": "dir #1/my db#2.sqlite", "query": "SELECT v FROM n", "row_count": 15, "max_rows": 5}), _ctx(tmp_path))
    assert r_sql.status == "pass" and r_sql.observed == 15

    # port validation
    assert run_check(Check("port_listening", {"port": 70000}), _ctx(tmp_path)).status == "error"

    # numeric command non-zero exit raises error instead of scraping stdout
    r_num = run_check(Check("numeric", {"argv": [sys.executable, "-c", "import sys; print('err 42'); sys.exit(1)"], "value": 42}), _ctx(tmp_path))
    assert r_num.status == "error"

    # trace_tool_called respects ok=False and doesn't match missing call_ids
    tr = tmp_path / "t.jsonl"
    tr.write_text("\n".join([
        json.dumps({"v": 1, "run_id": "r", "seq": 0, "ts": 1, "type": "tool_call", "data": {"tool": "fn", "args": {}}}),
        json.dumps({"v": 1, "run_id": "r", "seq": 1, "ts": 2, "type": "tool_result", "data": {"ok": True}}),
        json.dumps({"v": 1, "run_id": "r", "seq": 2, "ts": 3, "type": "tool_call", "data": {"tool": "fn", "args": {}, "call_id": "c1"}}),
        json.dumps({"v": 1, "run_id": "r", "seq": 3, "ts": 4, "type": "tool_result", "data": {"call_id": "c1", "ok": False}}),
    ]) + "\n", encoding="utf-8-sig")
    assert run_check(Check("trace_tool_called", {"trace": "t.jsonl", "tool": "fn", "ok": True}), _ctx(tmp_path)).status == "fail"
    assert run_check(Check("trace_tool_called", {"trace": "t.jsonl", "tool": "fn", "ok": False, "min_count": 1}), _ctx(tmp_path)).status == "pass"

    # Crash-truncated IronTrace (malformed final line) is tolerated when earlier valid events exist
    trunc = tmp_path / "truncated.jsonl"
    trunc.write_text(
        json.dumps({"v": 1, "run_id": "r", "seq": 0, "ts": 1.0, "type": "run_start", "data": {"goal": "g", "agent": "a", "inputs": {}}}) + "\n"
        + '{"v": 1, "run_id": "r", "seq": 1, "type": "tool_ca',
        encoding="utf-8",
    )
    xc_trunc = cross_check(trace=trunc, root=tmp_path)
    assert xc_trunc.status == "no_claim" and any("no run_end" in w for w in xc_trunc.trace_warnings)
    # Completely malformed 1-line trace still errors
    garb = tmp_path / "garbage.jsonl"
    garb.write_text("{not valid json\n", encoding="utf-8")
    assert run_check(Check("trace_status", {"trace": "garbage.jsonl"}), _ctx(tmp_path)).status == "error"

    # python predicate tolerates print(..., end='') and non-CP1252 UTF-8 under python -I
    (tmp_path / "uni.txt").write_text("Revenue €100 café 日本語", encoding="utf-8")
    r_py = run_check(
        Check("python", {"code": "print('noisy 日本語', end='')\nresult = '日本語' in read_text('uni.txt') and 'café' in read_text('uni.txt')"}),
        _ctx(tmp_path, allow_python=True),
    )
    assert r_py.status == "pass"


def test_engine_not_and_zero_weight_and_any_critical(tmp_path: Path) -> None:
    (tmp_path / "here.txt").write_text("x", encoding="utf-8")
    p = {"id": "p", "type": "file_exists", "path": "here.txt"}
    f = {"id": "f", "type": "file_exists", "path": "nope.txt"}

    # Failed `not` names the negated check rather than empty "failed: "
    r_not = verify({"checks": {"not": p}}, root=tmp_path)
    assert r_not.verdict == NOT_ACHIEVED and "not(p)" in r_not.reasons[0]

    # Critical check inside a passing `any` group does not force NOT_ACHIEVED when another sibling fails
    r_any = verify({"checks": {"all": [{"any": [dict(f, critical=True), p]}, f]}}, root=tmp_path)
    assert r_any.verdict == PARTIAL

    # All-zero weights still compute sensible score & coverage
    r_zero = verify({"checks": [dict(p, weight=0)]}, root=tmp_path)
    assert r_zero.verdict == ACHIEVED and r_zero.score == 1.0 and r_zero.coverage == 1.0


def test_nl_and_crosscheck_hardening(tmp_path: Path) -> None:
    # Quote-aware sentence splitting preserves semicolons inside backticks
    cmd_text = 'The command `${python} -c "import sys; print(\'ok\')"` prints "ok".'
    assert split_sentences(cmd_text) == [cmd_text]
    compiled = compile_objective(cmd_text, root=tmp_path)
    assert not compiled.unparsed and compiled.objective.leaves()[0].type == "command"
    assert verify(compiled.objective).verdict == ACHIEVED

    # Byte-size comparators handle eq, gt, lt accurately
    b = tmp_path / "b.bin"
    b.write_bytes(b"12345")
    assert verify(compile_objective("b.bin exists with exactly 5 bytes", root=tmp_path).objective).verdict == ACHIEVED
    assert verify(compile_objective("b.bin exists with exactly 10 bytes", root=tmp_path).objective).verdict == NOT_ACHIEVED
    assert verify(compile_objective("b.bin exists with more than 5 bytes", root=tmp_path).objective).verdict == NOT_ACHIEVED
    assert verify(compile_objective("b.bin exists with fewer than 5 bytes", root=tmp_path).objective).verdict == NOT_ACHIEVED

    # Comma-formatted integers parse as int
    assert parse_value("1,000") == 1000 and isinstance(parse_value("1,000"), int)

    # Unclosed quote inside command doesn't crash compile_objective
    bad_cmd = compile_objective('the command `echo "unclosed` passes')
    assert bad_cmd.unparsed

    # claim_polarity does not erase real errors elsewhere because "no errors" appeared earlier
    pol, _ = claim_polarity("Step 1 ran with no errors, but step 2 failed with an error.")
    assert pol == "failure"

    # Trailing period after path in first-person claim does not break compilation
    assert claim_to_clauses("I created out/report.csv.") == "out/report.csv was created."
    xc = cross_check(claim_text="Done! I created out/missing.csv.", root=tmp_path)
    assert xc.discrepancy and any("out/missing.csv" in fl for fl in xc.flags)

    # NL objective ending with .json is compiled, not treated as a missing spec file
    (tmp_path / "cfg.json").write_text('{"debug": false}', encoding="utf-8")
    xc2 = cross_check(claim_text="Done!", objective="the debug in cfg.json", root=tmp_path)
    assert xc2.verification is not None


def test_junit_strips_control_chars_and_cli_flags(tmp_path: Path) -> None:
    (tmp_path / "bin.txt").write_bytes(b"hello\x00world\x07")
    r = verify({"checks": [{"type": "file_contains", "path": "bin.txt", "text": "hello", "negate": True}]}, root=tmp_path)
    xml_text = render_junit(r)
    ET.fromstring(xml_text.split("\n", 1)[1])

    # check-trace --json --out writes to file
    out = tmp_path / "xc.json"
    res = _cli("check-trace", "--claim", "Done! I created missing.txt.", "--root", str(tmp_path), "--json", "--out", str(out))
    assert res.returncode == 1
    assert json.loads(out.read_text(encoding="utf-8"))["discrepancy"] is True

    # verify rejects both spec and --text
    spec = tmp_path / "s.json"
    spec.write_text('{"checks": [{"type": "file_exists", "path": "bin.txt"}]}', encoding="utf-8")
    assert _cli("verify", str(spec), "--text", "bin.txt exists").returncode == 4

    # invalid judge-answers format returns exit 4 cleanly
    bad_judge = tmp_path / "j.json"
    bad_judge.write_text("[]", encoding="utf-8")
    assert _cli("verify", str(spec), "--judge-answers", str(bad_judge)).returncode == 4
