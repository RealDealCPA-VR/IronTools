"""Tests for CI/CD formats, SQLite WAL/indexes/pagination, and streaming JSONL in exception-engine."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from exception_engine.models import ErrorEvent, ExceptionInfo, Frame
from exception_engine.normalize import annotate
from exception_engine.parsers import iter_jsonl_file, iter_parse_file, parse_file
from exception_engine.report import (
    SARIF_SCHEMA,
    render_clusters,
    render_clusters_junit,
    render_clusters_sarif,
    render_report_format,
    render_rule_tests,
    render_rule_tests_junit,
    render_rule_tests_sarif,
)
from exception_engine.rules import RuleSet, run_cases
from exception_engine.store import Store

TOOL = Path(__file__).resolve().parents[1]
EXAMPLES = TOOL / "examples"


def _cli(*args: str, db: Path, cwd: Path, io_encoding: str = "utf-8") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": io_encoding}
    env.pop("EXCEPTION_ENGINE_DB", None)
    return subprocess.run(
        [sys.executable, "-m", "exception_engine", "--db", str(db), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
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
    assert driver["name"] == "irontools-exception-engine"
    rule_ids = {r["id"] for r in driver["rules"]}
    for res in run["results"]:
        assert res["ruleId"] in rule_ids
        assert res["level"] in ("error", "warning", "note", "none")
        assert res["message"]["text"]
        phys = res["locations"][0]["physicalLocation"]
        uri = phys["artifactLocation"]["uri"]
        assert uri and "\\" not in uri and not uri.startswith("/")
        if "region" in phys:
            assert phys["region"]["startLine"] >= 1
    return doc


def test_sqlite_wal_mode_indexes_and_windows_cleanup(tmp_path: Path) -> None:
    db = tmp_path / "wal_test.db"
    with Store(db) as store:
        mode = store.conn.execute("PRAGMA journal_mode;").fetchone()[0]
        sync = store.conn.execute("PRAGMA synchronous;").fetchone()[0]
        assert str(mode).lower() == "wal"
        assert int(sync) == 1  # NORMAL
        indexes = {
            row[0]
            for row in store.conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert {"idx_occ_fp", "idx_occ_fp_ts", "idx_occ_ts", "idx_clusters_remediation",
                "idx_clusters_type_sig", "idx_clusters_count"} <= indexes
        store.add(parse_file(EXAMPLES / "app.log"))
        assert store.stats()["occurrences"] == 15

    # Closing the store must release handles cleanly so file cleanup works on Windows
    db.unlink()
    assert not db.exists()


def test_store_pagination_offset_and_list_clusters(tmp_path: Path) -> None:
    with Store(tmp_path / "page.db") as store:
        store.add(parse_file(EXAMPLES / "app.log"))
        all_clusters = store.clusters(sort="count", examples=0)
        assert len(all_clusters) >= 6

        p1 = store.list_clusters(sort="count", limit=2, offset=0, examples=0)
        p2 = store.list_clusters(sort="count", limit=2, offset=2, examples=0)
        p3 = store.clusters(sort="count", limit=2, offset=4, examples=0)
        assert [c.fingerprint for c in p1 + p2 + p3] == [c.fingerprint for c in all_clusters[:6]]

        tail = store.list_clusters(sort="count", offset=3, examples=0)
        assert [c.fingerprint for c in tail] == [c.fingerprint for c in all_clusters[3:]]

        assert store.list_clusters(offset=999, examples=0) == []
        with pytest.raises(ValueError):
            store.list_clusters(offset=-1)

        # Occurrence offset pagination too
        all_occ = store.occurrences()
        page_occ = store.occurrences(limit=3, offset=2)
        assert len(page_occ) == 3
        assert [e.message for e in page_occ] == [e.message for e in all_occ[2:5]]
        with pytest.raises(ValueError):
            store.occurrences(offset=-1)


def test_streaming_jsonl_irontrace_and_json_logs_with_bom_and_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Build a large (>1.5 MB) IronTrace JSONL with UTF-8 BOM and crash-truncated trailing line
    trace_path = tmp_path / "huge_trace.jsonl"
    padding = "x" * 600
    with trace_path.open("wb") as fh:
        fh.write(b"\xef\xbb\xbf")
        fh.write((json.dumps({"v": 1, "run_id": "big", "seq": 0, "ts": 100.0, "type": "run_start",
                              "data": {"goal": "scale test", "agent": "bot", "inputs": {}}}) + "\n").encode("utf-8"))
        for i in range(1, 2500):
            ev = {"v": 1, "run_id": "big", "seq": i, "ts": 100.0 + i * 0.01, "type": "observation",
                  "data": {"source": "sensor", "content": padding}}
            fh.write((json.dumps(ev) + "\n").encode("utf-8"))
        fh.write((json.dumps({"v": 1, "run_id": "big", "seq": 2500, "ts": 200.0, "type": "tool_call",
                              "data": {"tool": "fetch", "args": {"id": 7}, "call_id": "c7"}}) + "\n").encode("utf-8"))
        fh.write((json.dumps({"v": 1, "run_id": "big", "seq": 2501, "ts": 201.0, "type": "tool_result",
                              "data": {"call_id": "c7", "ok": False, "output": None,
                                       "error": "TimeoutError: slow upstream", "latency_ms": 900}}) + "\n").encode("utf-8"))
        fh.write(b'{"v":1,"run_id":"big","seq":2502,"type":"error","data":{"kind":"Trunc')
    assert trace_path.stat().st_size > 1_500_000

    # Build a streaming JSONL error log with UTF-8 BOM + truncated trailing line
    jlog_path = tmp_path / "errors.jsonl"
    with jlog_path.open("wb") as fh:
        fh.write(b"\xef\xbb\xbf")
        fh.write((json.dumps({"level": "info", "message": "ignore me"}) + "\n").encode("utf-8"))
        fh.write((json.dumps({"level": "error", "type": "ValueError", "message": "bad amount 42"}) + "\n").encode("utf-8"))
        fh.write((json.dumps({"level": "error", "type": "KeyError", "message": "'sku'"}) + "\n").encode("utf-8"))
        fh.write(b'{"level":"error","type":"Broken')

    # Prove streaming path never calls Path.read_text() on JSONL files
    def _forbid_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        raise AssertionError(f"read_text should not be called when streaming {self}")

    monkeypatch.setattr(Path, "read_text", _forbid_read_text)

    trace_events = list(iter_parse_file(trace_path))
    assert len(trace_events) == 1
    assert trace_events[0].exc_type == "TimeoutError"
    assert trace_events[0].context["tool"] == "fetch"

    jlog_events = parse_file(jlog_path)
    assert [e.exc_type for e in jlog_events] == ["ValueError", "KeyError"]

    streamed_raw = list(iter_jsonl_file(jlog_path))
    assert len(streamed_raw) == 3


def test_ci_formats_clusters_report_and_test_rules_xml_escaping(tmp_path: Path) -> None:
    # Special XML chars + control chars + stack frame line numbers
    with Store(tmp_path / "ci.db") as store:
        ev = annotate(ErrorEvent(
            ExceptionInfo(
                "ValueError",
                "bad <xml> & \"quote\" \x00\x07\x1f",
                [Frame(r"C:\work\proj\billing\invoicing.py", 42, "parse_amount")],
            ),
            ts=1796400000.0,
            source="billing.log",
            location="billing/invoicing.py:42",
        ))
        store.add([ev])
        clusters = store.clusters(examples=1)
        trends = {c.fingerprint: store.trend(c.fingerprint) for c in clusters}

        doc = _assert_valid_sarif(render_clusters_sarif(clusters, trends))
        res = doc["runs"][0]["results"][0]
        phys = res["locations"][0]["physicalLocation"]
        assert phys["artifactLocation"]["uri"] == "work/proj/billing/invoicing.py"
        assert phys["region"]["startLine"] == 42

    # Synthetic frame filename (e.g. "<string>") must NOT attach region.startLine to fallback URI
    with Store(tmp_path / "synth.db") as synth_store:
        ev_synth = annotate(ErrorEvent(
            ExceptionInfo("SyntaxError", "bad syntax", [Frame("<string>", 5, "<module>")]),
            ts=1796400000.0,
            source="eval",
            location="<text>:1",
        ))
        synth_store.add([ev_synth])
        s_clusters = synth_store.clusters(examples=1)
        s_trends = {c.fingerprint: synth_store.trend(c.fingerprint) for c in s_clusters}
        s_doc = _assert_valid_sarif(render_clusters_sarif(s_clusters, s_trends))
        s_phys = s_doc["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
        assert s_phys["artifactLocation"]["uri"] == "exception-engine/clusters"
        assert "region" not in s_phys

    # Re-open ci.db check for JUnit & multi-format rendering
    with Store(tmp_path / "ci.db") as store:
        clusters = store.clusters(examples=1)
        trends = {c.fingerprint: store.trend(c.fingerprint) for c in clusters}

        root = ET.fromstring(render_clusters_junit(clusters, trends))
        assert root.tag == "testsuites"
        assert root.get("tests") == "1" and root.get("failures") == "1"

        for fmt in ("text", "json", "md", "sarif", "junit", "github-summary"):
            out_c = render_clusters(clusters, trends, fmt)
            assert out_c
            out_r = render_report_format(store, fmt, top=5, title="CI <Report> & \"Check\"")
            assert out_r
            if fmt == "sarif":
                _assert_valid_sarif(out_r)
            elif fmt == "junit":
                ET.fromstring(out_r)

    # Empty store JUnit XML emits 1 passing testcase (0 failures) and valid empty SARIF
    with Store() as empty_store:
        assert _assert_valid_sarif(render_report_format(empty_store, "sarif"))["runs"][0]["results"] == []
        empty_root = ET.fromstring(render_report_format(empty_store, "junit"))
        assert empty_root.get("tests") == "1" and empty_root.get("failures") == "0"

    # Rule test SARIF + JUnit with both passing and failing cases
    rules = RuleSet.load(EXAMPLES / "rules" / "custom_rules.json")
    cases = [
        {"name": "pass <ok>", "error": {"type": "OSError", "message": "No space left on device"}, "expect": ["storage-exhausted"]},
        {"name": "fail <bad>&\"\x00", "error": {"type": "KeyError", "message": "'x'"}, "expect": ["storage-exhausted"]},
    ]
    results = run_cases(rules, cases)
    doc_rt = _assert_valid_sarif(render_rule_tests_sarif(results, cases_uri="rules/cases.json"))
    assert len(doc_rt["runs"][0]["results"]) == 1
    assert doc_rt["runs"][0]["results"][0]["ruleId"] == "exception.rule_test_failed"

    rt_root = ET.fromstring(render_rule_tests_junit(results))
    assert rt_root.get("tests") == "2" and rt_root.get("failures") == "1"
    assert "## ❌ Exception Rule Tests" in render_rule_tests(results, "github-summary")


def test_cli_clusters_report_test_rules_all_formats_offset_and_cp1252(tmp_path: Path) -> None:
    db = tmp_path / "cli_ci.db"
    r = _cli("ingest", str(EXAMPLES / "app.log"), str(EXAMPLES / "agent_run.jsonl"), db=db, cwd=tmp_path)
    assert r.returncode == 0, r.stderr

    # Pagination via CLI --limit / --offset
    page_all = json.loads(_cli("clusters", "--json", db=db, cwd=tmp_path).stdout)
    page_off = json.loads(_cli("clusters", "--limit", "3", "--offset", "2", "--json", db=db, cwd=tmp_path).stdout)
    assert [c["fingerprint"] for c in page_off] == [c["fingerprint"] for c in page_all[2:5]]
    assert _cli("clusters", "--offset", "-1", db=db, cwd=tmp_path).returncode == 2

    # All 6 formats on clusters & report
    custom = str(EXAMPLES / "rules" / "custom_rules.json")
    for fmt in ("text", "json", "md", "sarif", "junit", "github-summary"):
        rc = _cli("clusters", "--format", fmt, db=db, cwd=tmp_path)
        assert rc.returncode == 0, f"clusters format={fmt}: {rc.stderr}"
        rr = _cli("report", "--rules", custom, "--format", fmt, db=db, cwd=tmp_path)
        assert rr.returncode == 0, f"report format={fmt}: {rr.stderr}"
        if fmt == "sarif":
            _assert_valid_sarif(rc.stdout)
            _assert_valid_sarif(rr.stdout)
        elif fmt == "junit":
            ET.fromstring(rc.stdout)
            ET.fromstring(rr.stdout)
        elif fmt == "json":
            assert isinstance(json.loads(rc.stdout), list)
            assert "stats" in json.loads(rr.stdout)
        elif fmt == "github-summary":
            assert "## " in rc.stdout and "## " in rr.stdout

    # test-rules all 6 formats on passing cases (exit 0) and failing cases (exit 1)
    cases_path = str(EXAMPLES / "rules" / "cases.json")
    for fmt in ("text", "json", "md", "sarif", "junit", "github-summary"):
        rt = _cli("test-rules", "--rules", custom, "--cases", cases_path, "--format", fmt, db=db, cwd=tmp_path)
        assert rt.returncode == 0, f"test-rules format={fmt}: {rt.stderr}"
        if fmt == "sarif":
            assert _assert_valid_sarif(rt.stdout)["runs"][0]["results"] == []
        elif fmt == "junit":
            assert ET.fromstring(rt.stdout).get("failures") == "0"

    fail_cases = tmp_path / "fail_cases.json"
    fail_cases.write_text(
        json.dumps([{"name": "broken", "error": {"type": "ValueError", "message": "nope"}, "expect": ["storage-exhausted"]}]),
        encoding="utf-8",
    )
    out_sarif = tmp_path / "rules.sarif"
    rt_fail = _cli("test-rules", "--rules", custom, "--cases", str(fail_cases), "--format", "sarif", "--out", str(out_sarif),
                   db=db, cwd=tmp_path)
    assert rt_fail.returncode == 1
    assert len(_assert_valid_sarif(out_sarif.read_text(encoding="utf-8"))["runs"][0]["results"]) == 1

    # CP1252 safety across clusters, report, and test-rules
    for cmd in (
        ("clusters", "--format", "github-summary"),
        ("report", "--rules", custom, "--format", "github-summary"),
        ("test-rules", "--rules", custom, "--cases", cases_path, "--format", "github-summary"),
    ):
        cp = _cli(*cmd, db=db, cwd=tmp_path, io_encoding="cp1252")
        assert cp.returncode == 0, cp.stderr
        assert "UnicodeEncodeError" not in cp.stderr
