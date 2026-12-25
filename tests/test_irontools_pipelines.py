"""Tests for native CI formatters (SARIF, JUnit, GitHub Summary) and flagship cross-tool pipelines."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from irontools.cli import main as cli_main
from irontools.formats import (
    SARIF_SCHEMA,
    SARIF_VERSION,
    CaseResult,
    Finding,
    render_sarif,
    to_github_summary,
    to_junit_xml,
    to_sarif,
)
from irontools.pipelines import (
    PipelineInputError,
    context_pack,
    optimize_traces,
    verify_run,
)
from irontools.registry import import_tool


# ---------------------------------------------------------------------------
# CI formatters tests
# ---------------------------------------------------------------------------

def test_sarif_formatter_schema_and_rule_dedup() -> None:
    findings = [
        Finding(
            rule_id="IRON001",
            rule_name="Missing file",
            rule_description="Expected file missing",
            level="error",
            message="out/report.pdf missing",
            uri="traces\\run.jsonl",
            line=5,
        ),
        Finding(
            rule_id="IRON001",
            level="warning",
            message="second occurrence",
            uri="traces/run.jsonl",
        ),
    ]
    doc = to_sarif(findings, tool_name="IronToolsTest", tool_version="0.1.0")
    assert doc["$schema"] == SARIF_SCHEMA
    assert doc["version"] == SARIF_VERSION
    run = doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "IronToolsTest"
    assert len(run["tool"]["driver"]["rules"]) == 1  # deduplicated
    assert len(run["results"]) == 2
    loc = run["results"][0]["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "traces/run.jsonl"
    assert loc["region"]["startLine"] == 5

    rendered = render_sarif(findings)
    assert json.loads(rendered)["version"] == "2.1.0"


def test_junit_xml_formatter_valid_xml_and_escaping() -> None:
    cases = [
        CaseResult(name="check_ok", classname="irontools.test", passed=True, duration_s=0.05),
        CaseResult(
            name="check_<fail>&\"quote\"",
            classname="irontools.test",
            passed=False,
            status="failed",
            message="expected <ok> & got 'bad'",
            details="detail line",
        ),
        CaseResult(name="check_err", classname="irontools.test", passed=False, status="error", message="boom"),
        CaseResult(name="check_skip", classname="irontools.test", passed=True, status="skipped", message="n/a"),
    ]
    xml_text = to_junit_xml("irontools-suite", cases)
    assert xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    root = ET.fromstring(xml_text)
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.attrib["tests"] == "4"
    assert suite.attrib["failures"] == "1"
    assert suite.attrib["errors"] == "1"
    assert suite.attrib["skipped"] == "1"


def test_github_summary_formatter() -> None:
    md = to_github_summary(
        "Verification Summary",
        status="FAIL",
        metrics={"Trace": "run.jsonl", "Pipe|Char": "ok"},
        findings=[Finding(rule_id="R1", level="error", message="bad | msg", uri="run.jsonl", line=2)],
        sections=[("Notes", "- checked workspace")],
    )
    assert "## Verification Summary" in md
    assert "**Status:** `FAIL`" in md
    assert "bad \\| msg" in md
    assert "### Notes" in md


# ---------------------------------------------------------------------------
# Pipeline 1: verify-run
# ---------------------------------------------------------------------------

def test_verify_run_detects_overclaim_and_all_formats(
    irontools_repo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = irontools_repo_root / "tools" / "objective-verifier" / "examples" / "traces" / "agent_overclaims.jsonl"
    ws = irontools_repo_root / "tools" / "objective-verifier" / "examples" / "workspace"
    out_dir = tmp_path / "verify_out"

    # Run with --out-dir and JSON
    rc = cli_main(["verify-run", str(trace), "--root", str(ws), "--out-dir", str(out_dir), "--format", "json"])
    assert rc == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["verdict"] == "FAIL"
    assert rep["crosscheck"]["discrepancy"] is True
    assert rep["exceptions"]["total_events"] == 1
    assert (out_dir / "timeline.html").is_file()
    assert (out_dir / "verify-report.json").is_file()
    assert (out_dir / "verify-summary.md").is_file()

    # SARIF format
    assert cli_main(["verify-run", str(trace), "--root", str(ws), "--format", "sarif"]) == 1
    sarif_doc = json.loads(capsys.readouterr().out)
    assert sarif_doc["version"] == "2.1.0"
    assert len(sarif_doc["runs"][0]["results"]) >= 1

    # JUnit XML format
    assert cli_main(["verify-run", str(trace), "--root", str(ws), "--format", "junit"]) == 1
    xml_root = ET.fromstring(capsys.readouterr().out)
    suite = xml_root.find("testsuite")
    assert suite is not None and int(suite.attrib["failures"]) >= 1

    # GitHub summary & text
    assert cli_main(["verify-run", str(trace), "--root", str(ws), "--format", "github-summary"]) == 1
    gh_md = capsys.readouterr().out
    assert "**Status:** `FAIL`" in gh_md

    assert cli_main(["verify-run", str(trace), "--root", str(ws), "--format", "text"]) == 1
    txt = capsys.readouterr().out
    txt.encode("cp1252")
    assert "[FAIL]" in txt


def test_verify_run_passes_clean_trace(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fr = import_tool("flight-recorder")
    ws = tmp_path / "ws"
    (ws / "out").mkdir(parents=True)
    (ws / "out" / "done.txt").write_text("all good\n", encoding="utf-8")

    trace = tmp_path / "clean.jsonl"
    with fr.Recorder(
        goal="Create out/done.txt",
        agent="clean-agent",
        inputs={"target": "out/done.txt"},
        path=trace,
        run_id="clean-run-1",
        deterministic=True,
        capture_env=False,
    ) as rec:
        rec.call_tool("write", lambda p: p, p="out/done.txt")
        rec.set_outcome({"file": "out/done.txt"}, summary="Done! I created out/done.txt.")

    rc = cli_main(["verify-run", str(trace), "--root", str(ws), "--format", "json"])
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["verdict"] == "PASS"
    assert rep["validation"]["ok"] is True
    assert rep["crosscheck"]["discrepancy"] is False
    assert rep["exceptions"]["total_events"] == 0


def test_verify_run_bad_input_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["verify-run", str(tmp_path / "missing.jsonl")])
    assert rc == 2
    assert "not found" in capsys.readouterr().err.lower()

    # Invalid trace JSONL -> exits 1 (failed check)
    bad_trace = tmp_path / "invalid.jsonl"
    bad_trace.write_text('{"v":1,"run_id":"x","seq":0,"ts":1.0,"type":"decision","data":{"thought":"hi"}}\n', encoding="utf-8")
    rc2 = cli_main(["verify-run", str(bad_trace)])
    assert rc2 == 1


# ---------------------------------------------------------------------------
# Pipeline 2: optimize-traces
# ---------------------------------------------------------------------------

def test_optimize_traces_with_prices_decisions_and_out_dir(
    irontools_repo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    traces_dir = irontools_repo_root / "tools" / "workflow-distiller" / "examples" / "traces" / "support" / "train"
    prices = irontools_repo_root / "tools" / "workflow-distiller" / "examples" / "prices.json"
    decisions = irontools_repo_root / "tools" / "decision-distiller" / "examples" / "expense_history.csv"
    out_dir = tmp_path / "opt_out"

    rc = cli_main(
        [
            "optimize-traces",
            str(traces_dir),
            "--prices",
            str(prices),
            "--decisions",
            str(decisions),
            "--label",
            "decision",
            "--out-dir",
            str(out_dir),
            "--format",
            "json",
        ]
    )
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["trace_count"] == 9
    assert rep["workflow_distiller"]["replaceable_sites"] == 10
    assert rep["workflow_distiller"]["saved_calls"] == 90
    assert rep["workflow_distiller"]["saved_cost_usd"] > 0
    assert rep["skill_compiler"]["compiled"] is True
    assert rep["decision_distiller"] is not None
    assert rep["decision_distiller"]["rows"] == 1200
    assert (out_dir / "distilled" / "distilled_workflow.py").is_file()
    assert (out_dir / "skill").is_dir()
    assert (out_dir / "decision_model.json").is_file()
    assert (out_dir / "decision_policy.py").is_file()
    assert (out_dir / "roi-report.json").is_file()
    assert (out_dir / "roi-report.md").is_file()

    # Markdown and text outputs
    assert cli_main(["optimize-traces", str(traces_dir), "--format", "md"]) == 0
    assert "# IronTools Trace Optimization ROI Report" in capsys.readouterr().out
    assert cli_main(["optimize-traces", str(traces_dir), "--format", "text"]) == 0
    capsys.readouterr().out.encode("cp1252")


def test_optimize_traces_bad_inputs(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(PipelineInputError):
        optimize_traces(empty_dir)

    trace = tmp_path / "one.jsonl"
    trace.write_text("{}\n", encoding="utf-8")
    csv = tmp_path / "d.csv"
    csv.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(PipelineInputError, match="--label"):
        optimize_traces(trace, decisions=csv)


# ---------------------------------------------------------------------------
# Pipeline 3: context-pack
# ---------------------------------------------------------------------------

def test_context_pack_python_repo_and_symbol(
    irontools_repo_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = irontools_repo_root / "tools" / "code-indexer" / "examples" / "inventory_py"

    rc = cli_main(
        [
            "context-pack",
            str(repo),
            "--query",
            "discount invoice price",
            "--symbol",
            "apply_discount",
            "--budget",
            "600",
            "--format",
            "json",
        ]
    )
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["index"]["files_indexed"] > 0
    assert rep["index"]["symbols_indexed"] > 0
    assert len(rep["index"]["matched_symbols"]) >= 1
    assert rep["context"]["tokens_used"] <= 600
    assert rep["context"]["chunks_selected"] >= 1
    assert "apply_discount" in rep["context"]["packed"]

    # Markdown output & text output
    assert cli_main(["context-pack", str(repo), "--query", "stock", "--budget", "500", "--format", "md"]) == 0
    md = capsys.readouterr().out
    assert "irontools context-pack" in md

    assert cli_main(["context-pack", str(repo), "--query", "stock", "--budget", "500", "--format", "text"]) == 0
    capsys.readouterr().out.encode("cp1252")


def test_context_pack_bad_inputs_and_config_budget(
    irontools_repo_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(PipelineInputError):
        context_pack(tmp_path / "missing_repo", query="test")
    with pytest.raises(PipelineInputError):
        context_pack(tmp_path, query="test", budget=0)

    # Verify --config budget override is respected by context-pack
    cfg = tmp_path / "irontools.toml"
    cfg.write_text("[context]\ndefault_budget = 450\n", encoding="utf-8", newline="\n")
    repo = irontools_repo_root / "tools" / "code-indexer" / "examples" / "inventory_py"
    rc = cli_main(["--config", str(cfg), "context-pack", str(repo), "--query", "price", "--format", "json"])
    assert rc == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["budget"] == 450
    assert rep["context"]["tokens_used"] <= 450
