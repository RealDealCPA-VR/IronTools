"""Tests for SARIF 2.1.0, JUnit XML, GitHub Job Summary, and text formats in objective-verifier."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from objective_verifier.crosscheck import cross_check
from objective_verifier.engine import verify
from objective_verifier.report import (
    SARIF_SCHEMA,
    render,
    render_crosscheck_format,
    render_crosscheck_github_summary,
    render_crosscheck_junit,
    render_crosscheck_sarif,
    render_github_summary,
    render_junit,
    render_sarif,
    render_text,
)

TOOL = Path(__file__).resolve().parents[1]
EXAMPLES = TOOL / "examples"
SPECS = EXAMPLES / "specs"


def _cli(*args: str, cwd: Path | None = None, io_encoding: str = "utf-8") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": io_encoding}
    return subprocess.run(
        [sys.executable, "-m", "objective_verifier", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd or TOOL,
        env=env,
        timeout=120,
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
    assert driver["name"] == "irontools-objective-verifier"
    assert isinstance(driver["version"], str) and driver["version"]
    rules = driver["rules"]
    assert isinstance(rules, list)
    rule_ids = {r["id"] for r in rules}
    for rule in rules:
        assert rule["id"]
        assert rule["shortDescription"]["text"]
    for res in run["results"]:
        assert res["ruleId"] in rule_ids
        assert res["level"] in ("error", "warning", "note", "none")
        assert isinstance(res["message"]["text"], str) and res["message"]["text"]
        assert isinstance(res["locations"], list) and res["locations"]
        for loc in res["locations"]:
            uri = loc["physicalLocation"]["artifactLocation"]["uri"]
            assert uri and "\\" not in uri and not uri.startswith("/")
            if "region" in loc["physicalLocation"]:
                assert loc["physicalLocation"]["region"]["startLine"] >= 1
    return doc


def test_sarif_passing_failing_and_negated_verdict(tmp_path: Path) -> None:
    passed = verify(SPECS / "report_ready.json")
    doc_pass = _assert_valid_sarif(render_sarif(passed))
    assert doc_pass["runs"][0]["results"] == []

    partial = verify(SPECS / "release_gate.json")
    doc_fail = _assert_valid_sarif(render_sarif(partial))
    results = doc_fail["runs"][0]["results"]
    assert len(results) == 2
    uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in results}
    assert "out/report.pdf" in uris
    assert "out/report.csv" in uris

    # Negated check where leaf passes -> emits negated leaf with its artifact location
    (tmp_path / "present.txt").write_text("hi", encoding="utf-8")
    neg = verify({"objective": "file must not exist", "checks": {"not": {"type": "file_exists", "path": "present.txt"}}}, root=tmp_path)
    assert neg.verdict == "NOT_ACHIEVED"
    doc_neg = _assert_valid_sarif(render_sarif(neg))
    assert len(doc_neg["runs"][0]["results"]) == 1
    assert doc_neg["runs"][0]["results"][0]["ruleId"] == "objective.file_exists"
    assert doc_neg["runs"][0]["results"][0]["properties"]["negated"] is True
    assert doc_neg["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "present.txt"

    # Skipped-only INCONCLUSIVE spec falls back to objective.verdict warning
    inc = verify(SPECS / "with_python.json")
    assert inc.verdict == "INCONCLUSIVE"
    doc_inc = _assert_valid_sarif(render_sarif(inc))
    assert len(doc_inc["runs"][0]["results"]) == 1
    assert doc_inc["runs"][0]["results"][0]["ruleId"] == "objective.verdict"
    assert doc_inc["runs"][0]["results"][0]["level"] == "warning"


def test_sarif_and_crosscheck_honor_any_and_not_tree_logic(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("ok", encoding="utf-8")

    # Satisfied `any` branch -> ACHIEVED -> 0 SARIF findings
    any_ok = verify(
        {
            "objective": "either file exists",
            "checks": {"any": [{"type": "file_exists", "path": "missing.txt"}, {"type": "file_exists", "path": "a.txt"}]},
        },
        root=tmp_path,
    )
    assert any_ok.verdict == "ACHIEVED"
    assert _assert_valid_sarif(render_sarif(any_ok))["runs"][0]["results"] == []

    # Satisfied `not` branch -> ACHIEVED -> 0 SARIF findings
    not_ok = verify(
        {"objective": "missing file absent", "checks": {"not": {"type": "file_exists", "path": "missing.txt"}}},
        root=tmp_path,
    )
    assert not_ok.verdict == "ACHIEVED"
    assert _assert_valid_sarif(render_sarif(not_ok))["runs"][0]["results"] == []

    # Failing `all` combining a failed `not(...)` and a failed leaf -> BOTH emitted with artifact URIs
    both_fail = verify(
        {
            "objective": "not a and missing",
            "checks": {
                "all": [
                    {"not": {"id": "a-present", "type": "file_exists", "path": "a.txt"}},
                    {"id": "need-missing", "type": "file_exists", "path": "missing.txt"},
                ]
            },
        },
        root=tmp_path,
    )
    assert both_fail.verdict == "NOT_ACHIEVED"
    doc_both = _assert_valid_sarif(render_sarif(both_fail))
    res_both = doc_both["runs"][0]["results"]
    assert len(res_both) == 2
    ids_both = {r["properties"]["checkId"] for r in res_both}
    uris_both = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in res_both}
    assert ids_both == {"not(a-present)", "need-missing"}
    assert uris_both == {"a.txt", "missing.txt"}

    # Cross-check against a satisfied `any`/`not` objective -> consistent -> 0 SARIF findings and 0 JUnit failures
    xc_any = cross_check(
        claim_text="Done!",
        objective={"objective": "either", "checks": {"any": [{"type": "file_exists", "path": "missing.txt"}, {"type": "file_exists", "path": "a.txt"}]}},
        root=tmp_path,
    )
    assert xc_any.status == "consistent" and xc_any.discrepancy is False
    assert _assert_valid_sarif(render_crosscheck_sarif(xc_any))["runs"][0]["results"] == []
    assert ET.fromstring(render_crosscheck_junit(xc_any)).get("failures") == "0"

    xc_not = cross_check(
        claim_text="Done!",
        objective={"objective": "absent", "checks": {"not": {"type": "file_exists", "path": "missing.txt"}}},
        root=tmp_path,
    )
    assert xc_not.status == "consistent" and xc_not.discrepancy is False
    assert _assert_valid_sarif(render_crosscheck_sarif(xc_not))["runs"][0]["results"] == []
    assert ET.fromstring(render_crosscheck_junit(xc_not)).get("failures") == "0"


def test_junit_and_github_summary_special_chars(tmp_path: Path) -> None:
    (tmp_path / "bad.txt").write_bytes(b"<tag attr=\"x\">&\x00\x07\x1f</tag>")
    r = verify(
        {
            "objective": "Verify <xml> & \"quotes\" safety",
            "checks": [
                {"id": "c<1>&\"", "type": "file_contains", "path": "bad.txt", "text": "missing <val> & \"q\""},
            ],
        },
        root=tmp_path,
    )
    xml_str = render_junit(r)
    root = ET.fromstring(xml_str)
    assert root.tag == "testsuite"
    assert root.get("tests") == "2"
    assert root.get("failures") == "2"

    summary = render_github_summary(r)
    assert "## ❌ Objective Verification:" in summary
    assert "| Status | Check | Type | Expected | Observed | Evidence |" in summary
    assert "❌ `fail`" in summary
    assert "<details>" in summary

    text = render_text(r)
    assert "Verdict: NOT_ACHIEVED" in text
    assert "[FAIL ]" in text


def test_crosscheck_all_formats(tmp_path: Path) -> None:
    root_dir = EXAMPLES / "workspace"
    xc_bad = cross_check(
        trace=EXAMPLES / "traces" / "agent_overclaims.jsonl",
        root=root_dir,
    )
    assert xc_bad.discrepancy is True

    doc = _assert_valid_sarif(render_crosscheck_sarif(xc_bad, trace_uri="examples/traces/agent_overclaims.jsonl"))
    assert len(doc["runs"][0]["results"]) >= 1

    xml_str = render_crosscheck_junit(xc_bad)
    root = ET.fromstring(xml_str)
    assert root.tag == "testsuites"
    suite = root.find("testsuite")
    assert suite is not None
    assert int(suite.get("failures", "0")) >= 1

    gh = render_crosscheck_github_summary(xc_bad)
    assert "## ❌ Claim Cross-Check:" in gh
    assert "### Flags" in gh

    txt = render_crosscheck_format(xc_bad, "text")
    assert "discrepancy=True" in txt

    xc_ok = cross_check(trace=EXAMPLES / "traces" / "agent_honest.jsonl", root=root_dir)
    doc_ok = _assert_valid_sarif(render_crosscheck_sarif(xc_ok))
    assert doc_ok["runs"][0]["results"] == []
    root_ok = ET.fromstring(render_crosscheck_junit(xc_ok))
    assert root_ok.get("failures") == "0"


def test_cli_verify_and_check_trace_all_formats_and_cp1252(tmp_path: Path) -> None:
    for fmt in ("text", "json", "md", "sarif", "junit", "github-summary"):
        out_path = tmp_path / f"verify.{fmt}.out"
        r = _cli("verify", str(SPECS / "release_gate.json"), "--format", fmt, "--out", str(out_path))
        assert r.returncode == 2, f"format={fmt}: {r.stderr}"
        content = out_path.read_text(encoding="utf-8")
        if fmt == "json":
            assert json.loads(content)["verdict"] == "PARTIAL"
        elif fmt == "sarif":
            _assert_valid_sarif(content)
        elif fmt == "junit":
            ET.fromstring(content)
        elif fmt == "github-summary":
            assert "## 🟡 Objective Verification:" in content
        elif fmt == "text":
            assert "Verdict: PARTIAL" in content
        else:
            assert "# Verification:" in content

    # Verify check-trace supports all 6 formats on stdout and preserves exit code 1 on discrepancy
    root_arg = str(EXAMPLES / "workspace")
    trace_arg = str(EXAMPLES / "traces" / "agent_overclaims.jsonl")
    for fmt in ("text", "json", "md", "sarif", "junit", "github-summary"):
        r = _cli("check-trace", trace_arg, "--root", root_arg, "--format", fmt)
        assert r.returncode == 1, f"check-trace format={fmt}: {r.stderr}"
        if fmt == "json":
            assert json.loads(r.stdout)["discrepancy"] is True
        elif fmt == "sarif":
            _assert_valid_sarif(r.stdout)
        elif fmt == "junit":
            ET.fromstring(r.stdout)
        elif fmt == "github-summary":
            assert "## ❌ Claim Cross-Check:" in r.stdout

    # Backwards-compatible --json overrides default format
    r_json = _cli("verify", str(SPECS / "report_ready.json"), "--json")
    assert r_json.returncode == 0 and json.loads(r_json.stdout)["verdict"] == "ACHIEVED"

    # CP1252 console safety across verify and check-trace
    for cmd in (
        ("verify", str(SPECS / "release_gate.json"), "--format", "github-summary"),
        ("verify", str(SPECS / "release_gate.json"), "--format", "sarif"),
        ("verify", str(SPECS / "release_gate.json"), "--format", "junit"),
        ("check-trace", trace_arg, "--root", root_arg, "--format", "github-summary"),
    ):
        cp = _cli(*cmd, io_encoding="cp1252")
        assert cp.returncode in (1, 2)
        assert "UnicodeEncodeError" not in cp.stderr

    # Sanity check unknown format rejected by render()
    passed = verify(SPECS / "report_ready.json")
    try:
        render(passed, "bogus")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for bogus format")
