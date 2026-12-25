from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from objective_verifier.engine import verify
from objective_verifier.report import explain_objective, render, render_junit, render_markdown
from objective_verifier.spec import load_objective

TOOL = Path(__file__).resolve().parents[1]
EXAMPLES = TOOL / "examples"
SPECS = EXAMPLES / "specs"


def cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "objective_verifier", *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=cwd or TOOL, env=env, timeout=120)


def test_markdown_and_junit_render() -> None:
    r = verify(SPECS / "release_gate.json")
    md = render_markdown(r)
    assert "**Verdict: 🟡 PARTIAL**" in md and "## Details for non-passing checks" in md and "## Check tree" in md
    assert "`report-big-enough`" in md
    xml = render_junit(r)
    root = ET.fromstring(xml.split("\n", 1)[1])
    assert root.tag == "testsuite" and root.get("tests") == str(len(r.checks) + 1)
    assert root.get("failures") == "3"  # 2 failed checks + verdict
    names = [tc.get("name") for tc in root.findall("testcase")]
    assert "verdict" in names and "pdf-exists" in names
    props = {p.get("name"): p.get("value") for p in root.find("properties")}
    assert props["verdict"] == "PARTIAL"
    data = json.loads(render(r, "json"))
    assert data["verdict"] == "PARTIAL" and len(data["checks"]) == 7


def test_explain_objective() -> None:
    text = explain_objective(load_objective(SPECS / "report_ready.json"))
    assert "17 check(s):" in text
    assert "CSV `out/report.csv` has row count >= 10" in text
    assert "ANY of (weight 2):" in text
    assert "[critical]" in text


def test_cli_verify_exit_codes_and_formats(tmp_path: Path) -> None:
    r = cli("verify", str(SPECS / "report_ready.json"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ACHIEVED" in r.stdout
    r = cli("verify", str(SPECS / "release_gate.json"), "--json")
    assert r.returncode == 2 and json.loads(r.stdout)["verdict"] == "PARTIAL"
    r = cli("verify", str(SPECS / "release_gate.json"), "--accept-partial")
    assert r.returncode == 0
    junit = tmp_path / "junit.xml"
    out = tmp_path / "report.md"
    r = cli("verify", str(SPECS / "release_gate.json"), "--out", str(out), "--junit", str(junit))
    assert r.returncode == 2 and "PARTIAL" in r.stdout
    assert out.read_text(encoding="utf-8").startswith("# Verification")
    ET.fromstring(junit.read_text(encoding="utf-8").split("\n", 1)[1])
    r = cli("verify", str(SPECS / "release_gate.json"), "--format", "junit")
    assert r.stdout.startswith("<?xml")


def test_cli_python_opt_in() -> None:
    r = cli("verify", str(SPECS / "with_python.json"))
    assert r.returncode == 3 and "INCONCLUSIVE" in r.stdout
    r = cli("verify", str(SPECS / "with_python.json"), "--allow-python")
    assert r.returncode == 0 and "ACHIEVED" in r.stdout


def test_cli_verify_text_and_root(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    r = cli("verify", "--text", "a.txt exists and a.txt contains 'hello'. b.txt does not exist", "--root", str(tmp_path), "--json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["verdict"] == "ACHIEVED"
    r = cli("verify", "--text", "a.txt has at least 5 lines", "--root", str(tmp_path))
    assert r.returncode == 1


def test_cli_compile_and_explain(tmp_path: Path) -> None:
    spec = tmp_path / "spec.json"
    r = cli("compile", "--file", str(EXAMPLES / "objectives" / "report.txt"), "--db", "data/app.db", "--out", str(spec))
    assert r.returncode == 0, r.stderr
    assert "Unparsed (not verified)" in r.stdout and "look professional" in r.stdout
    data = json.loads(spec.read_text(encoding="utf-8"))
    assert data["vars"]["db"] == "data/app.db" and data["checks"]["all"]
    r = cli("verify", str(spec), "--root", str(EXAMPLES / "workspace"))
    assert r.returncode == 0, r.stdout
    r = cli("compile", "port 80 is open. make it shiny", "--json", "--strict")
    assert r.returncode == 1 and json.loads(r.stdout)["unparsed"] == ["make it shiny"]
    r = cli("explain", str(SPECS / "report_ready.json"))
    assert r.returncode == 0 and "17 check(s)" in r.stdout
    r = cli("explain", "--text", "port 8080 is listening. be nice")
    assert "port 8080 on 127.0.0.1 is listening" in r.stdout and "be nice" in r.stdout


def test_cli_check_trace() -> None:
    root = str(EXAMPLES / "workspace")
    r = cli("check-trace", str(EXAMPLES / "traces" / "agent_overclaims.jsonl"), "--root", root)
    assert r.returncode == 1 and "CLAIMED SUCCESS BUT FAILED" in r.stdout and "false claim" in r.stdout
    r = cli("check-trace", str(EXAMPLES / "traces" / "agent_honest.jsonl"), "--root", root, "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["status"] == "consistent"
    r = cli("check-trace", str(EXAMPLES / "traces" / "agent_honest.jsonl"), "--spec", str(SPECS / "release_gate.json"), "--json")
    assert r.returncode == 1 and json.loads(r.stdout)["status"] == "overclaimed_partial"
    r = cli("check-trace", "--claim", "I created out/missing.csv", "--root", root)
    assert r.returncode == 1


def test_cli_usage_errors(tmp_path: Path) -> None:
    assert cli("verify").returncode == 4
    bad = tmp_path / "bad.json"
    bad.write_text('{"checks": [{"type": "nope"}]}', encoding="utf-8")
    r = cli("verify", str(bad))
    assert r.returncode == 4 and "unknown type" in r.stderr
    assert cli("verify", str(tmp_path / "missing.json")).returncode == 4
    assert cli("check-trace").returncode == 4
    r = cli("--version")
    assert r.returncode == 0 and "0.1.0" in r.stdout
