from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from exception_engine.parsers import parse_file
from exception_engine.report import render_report
from exception_engine.rules import RuleSet
from exception_engine.store import Store

TOOL = Path(__file__).resolve().parents[1]
EXAMPLES = TOOL / "examples"


def cli(*args: str, db: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8"}
    env.pop("EXCEPTION_ENGINE_DB", None)
    return subprocess.run([sys.executable, "-m", "exception_engine", "--db", str(db), *args], capture_output=True,
                          text=True, encoding="utf-8", cwd=cwd, env=env, timeout=120)


def test_report_rendering(tmp_path: Path) -> None:
    with Store(tmp_path / "r.db") as store:
        assert "No failures recorded" in render_report(store, now=0)
        for name in ("app.log", "partner_errors.json", "agent_run.jsonl"):
            store.add(parse_file(EXAMPLES / name))
        store.record_artifact("test", store.clusters()[0].fingerprint, "t.py",
                              {"reproducible": True, "strategy": "frame-literal-args"})
        md = render_report(store, rules=RuleSet.load(EXAMPLES / "rules" / "custom_rules.json"), top=5,
                           title="Billing incidents", now=1796400000)
    assert md.startswith("# Billing incidents")
    for section in ("## Summary", "## Top failure groups", "## Trends", "## Failure group details", "## Rules",
                    "## Regression tests", "## Remediation classes"):
        assert section in md
    assert "**22** failure occurrences" in md
    assert "`billing-money-parse`" in md
    assert "Uncovered groups" in md
    assert "1 groups have generated tests (1 real reproductions" in md
    assert "_…and 12 more groups._" in md


def test_cli_end_to_end(tmp_path: Path) -> None:
    db = tmp_path / "ee.db"
    r = cli("ingest", str(EXAMPLES / "app.log"), str(EXAMPLES / "partner_errors.json"), str(EXAMPLES / "agent_run.jsonl"),
            "--json", db=db, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data["total"]["added"] == 22 and data["clusters"] == 17

    r = cli("ingest", str(EXAMPLES / "app.log"), db=db, cwd=tmp_path)
    assert "0 new, 15 duplicate" in r.stdout

    r = cli("clusters", "--json", "--limit", "3", db=db, cwd=tmp_path)
    clusters = json.loads(r.stdout)
    assert len(clusters) == 3 and clusters[0]["count"] == 3
    fp = clusters[0]["fingerprint"]

    r = cli("clusters", db=db, cwd=tmp_path)
    assert "fingerprint" in r.stdout and fp in r.stdout

    r = cli("show", fp[:8], db=db, cwd=tmp_path)
    assert r.returncode == 0 and "could not convert string to float" in r.stdout and "at /srv/billing/invoicing.py:8" in r.stdout
    r = cli("show", fp[:8], "--json", db=db, cwd=tmp_path)
    assert json.loads(r.stdout)["fingerprint"] == fp
    r = cli("show", "nomatch", db=db, cwd=tmp_path)
    assert r.returncode == 2 and "no cluster matches" in r.stderr

    out_tests = tmp_path / "regressions"
    r = cli("gen-tests", "--out", str(out_tests), "--project-root", str(EXAMPLES / "demo_project"),
            "--tool-map", "parse_amount=invoicing:parse_amount", "--json", db=db, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    gen = json.loads(r.stdout)
    assert len(gen) == 17 and sum(g["reproducible"] for g in gen) == 3
    for g in gen:
        compile(Path(g["path"]).read_text(encoding="utf-8"), g["path"], "exec")

    rules = tmp_path / "rules.json"
    r = cli("gen-rules", "--out", str(rules), "--with-class-rules", db=db, cwd=tmp_path)
    assert r.returncode == 0 and "self-test 17/17 passed" in r.stdout
    assert len(json.loads(rules.read_text(encoding="utf-8"))["rules"]) == 30

    r = cli("match", "--rules", str(rules), "--json", db=db, cwd=tmp_path)
    res = json.loads(r.stdout)
    assert r.returncode == 0 and res["unmatched"] == [] and res["events"] == 17

    custom = str(EXAMPLES / "rules" / "custom_rules.json")
    r = cli("match", "--rules", custom, "--fail-on", "critical", db=db, cwd=tmp_path)
    assert r.returncode == 1 and "storage-exhausted" in r.stdout
    r = cli("match", "--rules", custom, "--fail-on", "critical", str(EXAMPLES / "partner_errors.json"), db=db, cwd=tmp_path)
    assert r.returncode == 0 and "upstream-5xx-partner" in r.stdout

    r = cli("test-rules", "--rules", custom, "--cases", str(EXAMPLES / "rules" / "cases.json"), db=db, cwd=tmp_path)
    assert r.returncode == 0 and "6/6 rule cases passed" in r.stdout

    disk_fp = next(c["fingerprint"] for c in json.loads(cli("clusters", "--json", db=db, cwd=tmp_path).stdout)
                   if c["remediation"] == "disk_full")
    rb = tmp_path / "rb.md"
    r = cli("remediate", disk_fp, "--out", str(rb), db=db, cwd=tmp_path)
    assert r.returncode == 0 and rb.read_text(encoding="utf-8").startswith("# Runbook: Disk full")
    r = cli("remediate", disk_fp, "--format", "json", "--execute", "--json", db=db, cwd=tmp_path)
    payload = json.loads(r.stdout)
    assert payload["dry_run"] is True and payload["runbook"]["id"] == "disk_full"
    assert {e["status"] for e in payload["execution"]} <= {"planned", "skipped"}
    r = cli("remediate", "--type", "ModuleNotFoundError", "--message", "No module named 'json'", "--execute",
            "--no-dry-run", db=db, cwd=tmp_path)
    assert r.returncode == 0 and "[ok] Check whether the module is importable" in r.stdout
    assert '"importable": true' in r.stdout

    report = tmp_path / "report.md"
    r = cli("report", "--out", str(report), "--rules", str(rules), db=db, cwd=tmp_path)
    assert r.returncode == 0
    text = report.read_text(encoding="utf-8")
    assert "17/17 failure groups covered" in text and "17 groups have generated tests (3 real reproductions" in text


def test_cli_errors(tmp_path: Path) -> None:
    db = tmp_path / "e.db"
    r = cli("ingest", str(tmp_path / "missing.log"), db=db, cwd=tmp_path)
    assert r.returncode == 2 and "no such file" in r.stderr
    r = cli("clusters", db=db, cwd=tmp_path)
    assert "no clusters" in r.stdout
    bad = tmp_path / "bad_rules.json"
    bad.write_text('{"rules": [{"id": "x", "when": {"bogus": 1}}]}', encoding="utf-8")
    r = cli("match", "--rules", str(bad), db=db, cwd=tmp_path)
    assert r.returncode == 2 and "unknown predicate" in r.stderr


def test_module_entry_point_version() -> None:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src")}
    r = subprocess.run([sys.executable, "-m", "exception_engine", "--version"], capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "0.1.0" in r.stdout


def test_cli_hardened_errors_and_remediate_class(tmp_path: Path) -> None:
    db = tmp_path / "h.db"
    # remediate without args must return exit 2 (usage error), not 1
    r = cli("remediate", db=db, cwd=tmp_path)
    assert r.returncode == 2 and "error:" in r.stderr

    # remediate --class works directly without fingerprint or --type
    r = cli("remediate", "--class", "disk_full", db=db, cwd=tmp_path)
    assert r.returncode == 0 and "# Runbook: Disk full" in r.stdout

    # remediate with unknown --class returns exit 2
    r = cli("remediate", "--class", "diskfull_typo", db=db, cwd=tmp_path)
    assert r.returncode == 2 and "unknown remediation class" in r.stderr

    # match --rules on a directory returns clean exit 2 (no traceback)
    r = cli("match", "--rules", str(tmp_path), db=db, cwd=tmp_path)
    assert r.returncode == 2 and "Traceback" not in r.stderr and "error:" in r.stderr

    # --db pointing to a directory or corrupt file returns clean exit 2 (no traceback)
    r = cli("clusters", db=tmp_path, cwd=tmp_path)
    assert r.returncode == 2 and "Traceback" not in r.stderr and "error:" in r.stderr

    bad_db = tmp_path / "corrupt.db"
    bad_db.write_text("not sqlite", encoding="utf-8")
    r = cli("clusters", db=bad_db, cwd=tmp_path)
    assert r.returncode == 2 and "Traceback" not in r.stderr and "error:" in r.stderr

    # Negative numeric flags return exit 2
    assert cli("clusters", "--limit", "-1", db=db, cwd=tmp_path).returncode == 2
    assert cli("report", "--top", "-1", db=db, cwd=tmp_path).returncode == 2

    # test-rules handles UTF-8 BOM cases file and rejects non-list cases
    custom = str(EXAMPLES / "rules" / "custom_rules.json")
    bom_cases = tmp_path / "cases_bom.json"
    bom_cases.write_bytes(b"\xef\xbb\xbf" + (EXAMPLES / "rules" / "cases.json").read_bytes())
    assert cli("test-rules", "--rules", custom, "--cases", str(bom_cases), db=db, cwd=tmp_path).returncode == 0
    bad_cases = tmp_path / "bad_cases.json"
    bad_cases.write_text('{"cases": "not-a-list"}', encoding="utf-8")
    assert cli("test-rules", "--rules", custom, "--cases", str(bad_cases), db=db, cwd=tmp_path).returncode == 2


def test_report_handles_null_test_fingerprint_and_negative_top(tmp_path: Path) -> None:
    import pytest

    with Store(tmp_path / "rpt.db") as store:
        store.add(parse_file(EXAMPLES / "app.log"))
        store.record_artifact("test", None, "t.py", {"reproducible": False, "strategy": "scaffold"})
        md = render_report(store, now=0)
        assert "1 groups have generated tests" in md
        with pytest.raises(ValueError):
            render_report(store, top=-1)
