"""Tests for CI/CD output formats (SARIF 2.1.0, JUnit XML, GitHub Job Summary) and gate CLI."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from experiment_engine.compare import compare_results
from experiment_engine.report import (
    SARIF_SCHEMA,
    render,
    render_compare,
    render_compare_github_summary,
    render_compare_junit,
    render_compare_sarif,
    render_github_summary,
    render_junit,
    render_sarif,
    render_text,
)

SRC = Path(__file__).resolve().parents[1] / "src"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _cli(*args: str, io_encoding: str = "utf-8") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": io_encoding}
    return subprocess.run(
        [sys.executable, "-m", "experiment_engine", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=180,
    )


def _assert_no_nulls(obj: Any, path: str = "$") -> None:
    assert obj is not None, f"unexpected null at {path}"
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_nulls(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_nulls(item, f"{path}[{idx}]")


def _assert_valid_sarif(raw: str) -> dict[str, Any]:
    doc = json.loads(raw)
    _assert_no_nulls(doc)
    assert doc["$schema"] == SARIF_SCHEMA
    assert doc["version"] == "2.1.0"
    assert isinstance(doc["runs"], list) and len(doc["runs"]) == 1
    run = doc["runs"][0]
    driver = run["tool"]["driver"]
    assert driver["name"] == "irontools-experiment-engine"
    rule_ids = {r["id"] for r in driver["rules"]}
    for res in run["results"]:
        assert res["ruleId"] in rule_ids
        assert res["level"] in ("error", "warning", "note", "none")
        assert res["message"]["text"]
        uri = res["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        assert uri and "\\" not in uri and not uri.startswith("/")
    return doc


@pytest.fixture(scope="module")
def invoice_results_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("xe_ci") / "inv.results.json"
    p = _cli(
        "run",
        str(EXAMPLES / "invoice_parser" / "experiment.json"),
        "--trials",
        "4",
        "--warmup",
        "0",
        "--mode",
        "thread",
        "--out",
        str(out),
        "--quiet",
    )
    assert p.returncode == 0, p.stderr
    return out


def test_render_sarif_junit_github_summary_from_real_results(invoice_results_path: Path) -> None:
    results = json.loads(invoice_results_path.read_text(encoding="utf-8"))

    doc = _assert_valid_sarif(render_sarif(results, artifact_uri="examples/invoice_parser/experiment.json"))
    findings = doc["runs"][0]["results"]
    assert any(f["ruleId"] == "experiment.gate_failed" and f["properties"]["candidate"] == "buggy" for f in findings)
    assert any(f["ruleId"] in ("experiment.candidate_error", "experiment.candidate_incorrect") for f in findings)

    xml_text = render_junit(results)
    root = ET.fromstring(xml_text)
    assert root.tag == "testsuites"
    suite = root.find("testsuite")
    assert suite is not None
    assert int(suite.get("tests", "0")) == len(results["decision"]["ranking"])
    assert int(suite.get("failures", "0")) >= 1
    buggy_tc = next(tc for tc in suite.findall("testcase") if tc.get("name") == "buggy")
    assert buggy_tc.find("failure") is not None

    gh = render_github_summary(results)
    assert "## " in gh and "invoice-line-parser-shootout" in gh
    assert "| # | Candidate | Status | Correct |" in gh
    assert "❌ gated out" in gh
    assert "<details>" in gh

    txt = render_text(results)
    assert "buggy" in txt


def test_junit_xml_escapes_special_chars_and_no_eligible() -> None:
    synthetic: dict[str, Any] = {
        "experiment": {
            "name": "exp <xml> & \"quotes\"",
            "trials": 1,
            "warmup": 0,
            "selection": {"correctness_threshold": 1.0, "mode": "lexicographic", "objectives": [], "alpha": 0.05, "min_effect": 0.147},
        },
        "cases": [{"id": "case<1>", "input_hash": "abc"}],
        "input_integrity": False,
        "records": [
            {
                "candidate": "crash<cand>&\"",
                "case_id": "case<1>",
                "trial": 0,
                "ok": False,
                "correct": False,
                "error_kind": "exception",
                "error": "Boom <err> & \"bad\"\x00\x07\x1f",
                "detail": "",
                "metrics": {},
            }
        ],
        "summaries": {
            "crash<cand>&\"": {"trials": 1, "ok": 0, "correct": 0, "errors": {"exception": 1}, "metrics": {}}
        },
        "decision": {
            "status": "no_eligible",
            "winner": None,
            "tied": [],
            "ranking": ["crash<cand>&\""],
            "pareto": [],
            "gate": {"crash<cand>&\"": {"passed": False, "rate": 0.0, "correct": 0, "trials": 1}},
            "justification": "No eligible candidate.",
        },
        "seed": 42,
        "elapsed_s": 0.12,
    }
    doc = _assert_valid_sarif(render_sarif(synthetic))
    rule_ids = {f["ruleId"] for f in doc["runs"][0]["results"]}
    assert {"experiment.no_eligible", "experiment.input_integrity", "experiment.gate_failed", "experiment.candidate_error"} <= rule_ids

    root = ET.fromstring(render_junit(synthetic))
    assert root.get("tests") == "1" and root.get("failures") == "1"


def test_compare_regression_ci_formats(invoice_results_path: Path, tmp_path: Path) -> None:
    base = json.loads(invoice_results_path.read_text(encoding="utf-8"))
    same_cmp = compare_results(base, base)
    assert _assert_valid_sarif(render_compare_sarif(same_cmp))["runs"][0]["results"] == []
    assert ET.fromstring(render_compare_junit(same_cmp)).get("failures") == "0"
    assert "## ✅ Experiment Regression Check" in render_compare_github_summary(same_cmp)

    slower = copy.deepcopy(base)
    for rec in slower["records"]:
        if rec["candidate"] == "split" and rec["ok"]:
            rec["metrics"]["wall_time"] *= 5.0
    # Also degrade correctness on one trial of regex to verify correctness regression (p_value=None, delta=None) has zero nulls in SARIF
    for rec in slower["records"]:
        if rec["candidate"] == "regex" and rec["ok"] and rec["correct"]:
            rec["correct"] = False
            break
    reg_cmp = compare_results(base, slower)
    assert reg_cmp["regressions"]
    assert any(r["metric"] == "correctness" for r in reg_cmp["regressions"])

    doc = _assert_valid_sarif(render_compare_sarif(reg_cmp, artifact_uri="new.results.json"))
    assert any(f["ruleId"] == "experiment.regression.correctness" for f in doc["runs"][0]["results"])
    assert any(f["ruleId"] == "experiment.regression.wall_time" for f in doc["runs"][0]["results"])
    root = ET.fromstring(render_compare_junit(reg_cmp))
    assert int(root.get("failures", "0")) >= 1
    assert "## ❌ Experiment Regression Check" in render_compare_github_summary(reg_cmp)

    slow_path = tmp_path / "slow.results.json"
    slow_path.write_text(json.dumps(slower), encoding="utf-8")
    for fmt in ("text", "json", "md", "sarif", "junit", "github-summary"):
        out_f = tmp_path / f"cmp.{fmt}.out"
        p = _cli(
            "compare",
            str(invoice_results_path),
            str(slow_path),
            "--fail-on-regression",
            "--format",
            fmt,
            "--out",
            str(out_f),
        )
        assert p.returncode == 3, f"compare format={fmt}: {p.stderr}"
        content = out_f.read_text(encoding="utf-8")
        if fmt == "sarif":
            _assert_valid_sarif(content)
        elif fmt == "junit":
            assert int(ET.fromstring(content).get("failures", "0")) >= 1
        elif fmt == "json":
            assert json.loads(content)["regressions"]
        elif fmt == "github-summary":
            assert "❌ regression" in content


def test_cli_run_gate_report_formats_and_cp1252(invoice_results_path: Path, tmp_path: Path) -> None:
    # run --format sarif / junit / github-summary / json
    for fmt in ("sarif", "junit", "github-summary", "md", "json"):
        out_res = tmp_path / f"run_{fmt}.results.json"
        p = _cli(
            "run",
            str(EXAMPLES / "invoice_parser" / "experiment.json"),
            "--trials",
            "2",
            "--warmup",
            "0",
            "--mode",
            "thread",
            "--out",
            str(out_res),
            "--format",
            fmt,
        )
        assert p.returncode == 0, f"run format={fmt}: {p.stderr}"
        if fmt == "sarif":
            _assert_valid_sarif(p.stdout)
        elif fmt == "junit":
            ET.fromstring(p.stdout)
        elif fmt == "json":
            assert json.loads(p.stdout)["status"] in ("winner", "tie")
        elif fmt == "github-summary":
            assert "## " in p.stdout

    # gate subcommand: pass, fail on gated, fail on missing candidate, bad input exit 2
    p_ok = _cli("gate", str(invoice_results_path), "--candidate", "split", "--format", "json")
    assert p_ok.returncode == 0 and json.loads(p_ok.stdout)["passed"] is True

    p_fail = _cli("gate", str(invoice_results_path), "--fail-on-gated", "--format", "sarif")
    assert p_fail.returncode == 1
    assert _assert_valid_sarif(p_fail.stdout)["runs"][0]["results"]

    p_fail_j = _cli("gate", str(invoice_results_path), "--candidate", "buggy", "--format", "junit")
    assert p_fail_j.returncode == 1
    assert int(ET.fromstring(p_fail_j.stdout).get("failures", "0")) >= 1

    p_bad = _cli("gate", str(tmp_path / "does_not_exist.json"))
    assert p_bad.returncode == 2

    # report subcommand supports new formats
    for fmt in ("text", "json", "sarif", "junit", "github-summary"):
        p_rep = _cli("report", str(invoice_results_path), "--format", fmt)
        assert p_rep.returncode == 0, f"report format={fmt}: {p_rep.stderr}"

    # CP1252 console encoding safety
    for cmd in (
        ("report", str(invoice_results_path), "--format", "github-summary"),
        ("gate", str(invoice_results_path), "--fail-on-gated", "--format", "github-summary"),
        ("compare", str(invoice_results_path), str(invoice_results_path), "--format", "github-summary"),
    ):
        cp = _cli(*cmd, io_encoding="cp1252")
        assert cp.returncode in (0, 1)
        assert "UnicodeEncodeError" not in cp.stderr

    # Unknown format raises ValueError
    with pytest.raises(ValueError):
        render({}, "bogus")
    with pytest.raises(ValueError):
        render_compare({}, "bogus")


def test_gate_sarif_junit_policy_accuracy_and_invalid_json_results(
    invoice_results_path: Path, tmp_path: Path
) -> None:
    from experiment_engine import load_results, render_gate

    assert callable(render_gate)

    # Passing gate (exit 0) must emit 0 SARIF errors and 0 JUnit failures even when another candidate was gated out
    p_sarif_ok = _cli("gate", str(invoice_results_path), "--candidate", "split", "--format", "sarif")
    assert p_sarif_ok.returncode == 0
    assert _assert_valid_sarif(p_sarif_ok.stdout)["runs"][0]["results"] == []

    p_junit_ok = _cli("gate", str(invoice_results_path), "--candidate", "split", "--format", "junit")
    assert p_junit_ok.returncode == 0
    j_ok = ET.fromstring(p_junit_ok.stdout)
    assert j_ok.get("failures") == "0" and j_ok.get("errors") == "0"

    p_default_ok = _cli("gate", str(invoice_results_path), "--format", "sarif")
    assert p_default_ok.returncode == 0
    assert _assert_valid_sarif(p_default_ok.stdout)["runs"][0]["results"] == []

    p_default_junit = _cli("gate", str(invoice_results_path), "--format", "junit")
    assert p_default_junit.returncode == 0
    assert ET.fromstring(p_default_junit.stdout).get("failures") == "0"

    # Failing gate on nonexistent candidate must emit gate_policy reason in both SARIF & JUnit without unrelated buggy findings
    p_missing_sarif = _cli("gate", str(invoice_results_path), "--candidate", "nonexistent", "--format", "sarif")
    assert p_missing_sarif.returncode == 1
    doc_missing = _assert_valid_sarif(p_missing_sarif.stdout)
    res_missing = doc_missing["runs"][0]["results"]
    assert any(r["ruleId"] == "experiment.gate_policy" and "nonexistent" in r["message"]["text"] for r in res_missing)
    assert not any(r.get("properties", {}).get("candidate") == "buggy" for r in res_missing)

    p_missing_junit = _cli("gate", str(invoice_results_path), "--candidate", "nonexistent", "--format", "junit")
    assert p_missing_junit.returncode == 1
    j_missing = ET.fromstring(p_missing_junit.stdout)
    assert j_missing.get("failures") == "1"
    policy_tc = j_missing.find("./testsuite/testcase[@name='gate-policy']/failure")
    assert policy_tc is not None and "nonexistent" in (policy_tc.get("message") or "")

    # Failing --require-winner on a tie WITH a gated-out candidate must NOT suppress the policy reason
    tied = json.loads(invoice_results_path.read_text(encoding="utf-8"))
    tied["decision"]["status"] = "tie"
    tied["decision"]["winner"] = None
    tied["decision"]["tied"] = ["regex", "split"]
    tied_path = tmp_path / "tied.results.json"
    tied_path.write_text(json.dumps(tied), encoding="utf-8")

    p_tie_sarif = _cli("gate", str(tied_path), "--require-winner", "--format", "sarif")
    assert p_tie_sarif.returncode == 1
    doc_tie = _assert_valid_sarif(p_tie_sarif.stdout)
    assert any(
        r["ruleId"] == "experiment.gate_policy" and "expected a single winner" in r["message"]["text"]
        for r in doc_tie["runs"][0]["results"]
    )

    p_tie_junit = _cli("gate", str(tied_path), "--require-winner", "--format", "junit")
    assert p_tie_junit.returncode == 1
    j_tie = ET.fromstring(p_tie_junit.stdout)
    tie_fail = j_tie.find("./testsuite/testcase[@name='gate-policy']/failure")
    assert tie_fail is not None and "expected a single winner" in (tie_fail.get("message") or "")

    # Non-dict JSON files must raise ValueError in load_results and exit 2 cleanly in gate CLI
    for name, content in (("num.json", "123"), ("null.json", "null"), ("list.json", "[]")):
        bad_p = tmp_path / name
        bad_p.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            load_results(bad_p)
        res_bad = _cli("gate", str(bad_p))
        assert res_bad.returncode == 2
        assert "Traceback" not in res_bad.stderr and "error:" in res_bad.stderr
