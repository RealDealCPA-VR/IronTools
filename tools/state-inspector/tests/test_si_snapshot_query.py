from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from state_inspector import Inspector, QueryError, build_snapshot, diff_snapshots, load_snapshot, query_path, render_diff_text, save_snapshot, summarize, validate_snapshot
from state_inspector.collectors import CollectContext
from state_inspector.runner import FakeRunner
from state_inspector.snapshot import SnapshotError, collector_data

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "snapshots"
SAMPLES = Path(__file__).resolve().parent / "samples"


@pytest.fixture
def before():
    return load_snapshot(EXAMPLES / "before.json")


@pytest.fixture
def after():
    return load_snapshot(EXAMPLES / "after.json")


# ----------------------------------------------------------------------------- snapshot


def test_build_snapshot_with_fake_backends(tmp_path):
    ctx = CollectContext(root=tmp_path, platform="linux", use_psutil=False,
                         runner=FakeRunner({"ps": (SAMPLES / "ps_linux.txt").read_text(), "ss -ltnupH": (SAMPLES / "ss_linux.txt").read_text()}))
    doc = build_snapshot(["processes", "network", "databases", "git"], ctx=ctx)
    assert validate_snapshot(doc) == []
    assert list(doc["collectors"]) == ["processes", "network", "databases", "git"]
    assert doc["collectors"]["processes"]["ok"]
    # databases reused the network listeners (no second ss call)
    assert sum(1 for c in ctx.runner.calls if c[0] == "ss") == 1
    assert {s["engine"] for s in doc["collectors"]["databases"]["data"]["servers"]} == {"postgresql", "redis"}
    # git failed gracefully (no fake response) but did not break the snapshot
    assert doc["collectors"]["git"]["ok"] and doc["collectors"]["git"]["data"]["is_repo"] is False
    p = save_snapshot(doc, tmp_path / "out" / "snap.json")
    assert load_snapshot(p) == json.loads(p.read_text())


def test_build_snapshot_unknown_collector():
    with pytest.raises(SnapshotError):
        build_snapshot(["nope"])


def test_validate_and_load_errors(tmp_path):
    assert validate_snapshot([]) == ["snapshot must be a JSON object"]
    errs = validate_snapshot({"schema": "x", "version": 99, "created": "no", "collectors": {"a": {}}})
    assert len(errs) == 4
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    with pytest.raises(SnapshotError):
        load_snapshot(bad)
    with pytest.raises(SnapshotError):
        load_snapshot(tmp_path / "missing.json")


def test_summarize(before):
    s = summarize(before)
    assert s["processes"]["count"] == 4
    assert s["network"]["ports"] == [22, 5432, 8000]
    assert s["services"]["running"] == 3
    assert s["databases"]["servers"] == ["postgresql:5432"]
    assert s["git"]["branch"] == "main"
    assert s["runtimes"]["found"]["node"] == "20.11.1"


def test_collector_data_failed():
    doc = {"collectors": {"x": {"ok": False, "data": None, "error": "boom"}}}
    assert collector_data(doc, "x") is None and collector_data(doc, "y") is None


# ----------------------------------------------------------------------------- diff


def test_diff_examples(before, after):
    d = diff_snapshots(before, after)
    ch = d["changes"]
    assert {p["pid"] for p in ch["processes"]["added"]} == {5001, 5002, 5003}
    assert [p["pid"] for p in ch["processes"]["removed"]] == [4242]
    assert {n["port"] for n in ch["network"]["added"]} == {8001, 6379}
    assert [n["port"] for n in ch["network"]["removed"]] == [8000]
    assert ch["services"]["changed"] == [{"key": "redis-server", "field": "status", "before": "stopped", "after": "running"}]
    assert ch["dependencies.installed"]["changed"][0]["after"] == "5.1.0"
    assert len(ch["dependencies.issues"]["added"]) == 2
    git_fields = {c["field"] for c in ch["git"]["changed"]}
    assert {"branch", "dirty", "ahead", "changed_files"} <= git_fields
    tbl = ch["databases.tables"]["changed"]
    assert {t["change"] for t in tbl} == {"columns", "row_count"}
    assert d["summary"]["total_changes"] > 10
    text = render_diff_text(d)
    assert "+ started: celery (pid 5002)" in text and "- closed: tcp 0.0.0.0:8000 by python3" in text


def test_diff_identical(before):
    d = diff_snapshots(before, copy.deepcopy(before))
    assert d["changes"] == {} and render_diff_text(d) == "no differences"


def test_diff_collector_status(before):
    other = copy.deepcopy(before)
    other["collectors"]["network"] = {"ok": False, "data": None, "error": "denied"}
    del other["collectors"]["git"]
    d = diff_snapshots(before, other)
    st = {s["collector"]: s for s in d["collector_status"]}
    assert st["network"]["after"] == "failed" and st["git"]["after"] == "missing"
    assert "network" not in d["changes"]


# ----------------------------------------------------------------------------- path language


def test_query_path_basics(before):
    assert query_path(before, 'processes[name="sshd"].pid') == [812]
    assert query_path(before, "processes[name~^post].user") == ["postgres"]
    assert query_path(before, "network[port>=5000].port") == [5432, 8000]
    assert query_path(before, "network[port<100][0].process") == ["sshd"]
    assert query_path(before, "network#count") == 3
    assert query_path(before, "network[-1].port") == [8000]
    assert query_path(before, "services[status!=running].name") == ["redis-server"]
    assert query_path(before, "git.branch") == ["main"]
    assert query_path(before, "git.last_commit.author#first") == "Dev"
    assert query_path(before, "collectors.git.data.branch") == ["main"]
    assert query_path(before, "databases.sqlite[*].tables[*].name") == ["orders"]
    assert query_path(before, "processes.user#unique") == ["root", "postgres", "dev"]
    assert query_path(before, "runtimes[found=false].name") == ["docker"]
    assert query_path(before, "runtimes[path].name#count") == 3
    assert query_path(before, "git[last_commit.subject~totals].branch") == ["main"]
    assert query_path(before, "environment.variables[masked=true].name") == ["DATABASE_URL", "SECRET_KEY"]
    assert query_path(before, 'processes[name="nope"]') == []
    assert query_path({"a": [1, 2]}, "a") == [1, 2]
    assert query_path(before, "processes[name='sshd']#first")["pid"] == 812


@pytest.mark.parametrize("expr", ["processes[name=", "processes.$bad", "processes[a b c]"])
def test_query_path_errors(before, expr):
    with pytest.raises(QueryError):
        query_path(before, expr)


# ----------------------------------------------------------------------------- Inspector


def test_inspector_questions_from_snapshot(before, after):
    insp = Inspector(snapshot=before, live=False)
    owner = insp.port_owner(5432)
    assert owner["in_use"] and owner["owners"][0]["process"] == "postgres"
    assert "postgresql/16" in owner["owners"][0]["cmdline"]
    assert insp.port_owner(9999) == {"port": 9999, "in_use": False, "owners": []}
    assert insp.service_status("SSH")["running"] is True
    assert insp.service_status("redis-server")["running"] is False
    st = insp.service_status("postgres")  # regex fallback
    assert st["found"] and not st["exact"] and st["running"]
    assert insp.service_status("nothing-like-this")["found"] is False
    assert [p["pid"] for p in insp.find_processes("runserver", field="cmdline")] == [4242]
    assert insp.find_processes("python", field="name")[0]["pid"] == 4242
    assert insp.process_alive(pid=812)["alive"] is True
    assert insp.process_alive(pid=99999)["alive"] is False
    assert insp.process_alive(name="^postgres$")["count"] == 1
    with pytest.raises(QueryError):
        insp.process_alive()
    pkg = insp.package_info("django")
    assert pkg["installed"] and pkg["version"] == "5.0.6" and pkg["satisfied"] is True
    pkg2 = Inspector(snapshot=after, live=False).package_info("Django")
    assert pkg2["satisfied"] is False and pkg2["issues"][0]["issue"] == "version_mismatch"
    missing = Inspector(snapshot=after, live=False).package_info("redis")
    assert missing["installed"] is False and missing["declared"]
    assert insp.runtime_version("node")["version"] == "20.11.1"
    assert insp.runtime_version("cobol")["found"] is False
    assert insp.env_var("SECRET_KEY")["masked"] is True
    assert insp.env_var("NOPE")["set"] is False
    assert insp.git_status()["branch"] == "main"
    assert insp.query("network[port=22].pid") == [812]
    assert len(insp.listening_ports("tcp")) == 3 and insp.listening_ports("udp") == []
    assert Inspector(snapshot=after, live=False).dependency_issues("error")[0]["name"] == "Django"


def test_inspector_sqlite_schema_live(tmp_path):
    import sqlite3

    db = tmp_path / "x.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (a INTEGER)")
    conn.commit()
    conn.close()
    info = Inspector(live=False).sqlite_schema(str(db))
    assert info["tables"][0]["name"] == "t"


def test_inspector_live_package_lookup(tmp_path):
    insp = Inspector(root=tmp_path)
    res = insp.package_info("pytest")
    assert res["installed"] and res["version"]
    assert Inspector(root=tmp_path).package_info("zz-not-installed-anywhere")["installed"] is False


def test_inspector_live_pid_alive():
    import os

    insp = Inspector()
    assert insp.process_alive(pid=os.getpid())["alive"] is True
    assert insp.process_alive(pid=2**22 + 12345)["alive"] is False


def test_inspector_failed_collector_records_error(tmp_path):
    ctx = CollectContext(root=tmp_path, platform="linux", use_psutil=False, runner=FakeRunner({}))
    insp = Inspector(ctx=ctx)
    assert insp.port_owner(80)["in_use"] is False
    assert "network" in insp.errors


def test_snapshot_validation_booleans_bom_and_dotless_save(before, tmp_path):
    errs = validate_snapshot({"schema": "irontools.state-inspector/snapshot", "version": True, "created": False, "collectors": {}})
    assert any("version" in e for e in errs) and any("created" in e for e in errs)
    assert validate_snapshot({"schema": "irontools.state-inspector/snapshot", "version": 0, "created": 1.0, "collectors": {}})
    p = save_snapshot(before, tmp_path / "snap_no_ext")
    assert load_snapshot(p)["host"] == "devbox"
    bom_path = tmp_path / "bom.json"
    bom_path.write_text("\ufeff" + json.dumps(before), encoding="utf-8")
    assert load_snapshot(bom_path)["host"] == "devbox"


def test_diff_detects_git_stage_transition(before):
    s1 = copy.deepcopy(before)
    s2 = copy.deepcopy(before)
    s1["collectors"]["git"]["data"].update({"dirty": True, "unstaged": ["a.py"], "staged": []})
    s2["collectors"]["git"]["data"].update({"dirty": True, "unstaged": [], "staged": ["a.py"]})
    d = diff_snapshots(s1, s2)
    fields = {c["field"] for c in d["changes"]["git"]["changed"]}
    assert {"staged", "unstaged"} <= fields


def test_query_path_hardening(before):
    assert query_path(before, "network[port==5432].process") == ["postgres"]
    assert query_path(before, "processes[pid=true].pid") == []
    assert query_path(before, "runtimes[found>0].name") == []
    for bad in ("", "   ", "#count", 'processes[name~"[unclosed"]', 'processes[name="nope"][a b c]'):
        with pytest.raises(QueryError):
            query_path(before, bad)


def test_inspector_edge_cases(before):
    insp = Inspector(snapshot=before, live=False)
    with pytest.raises(QueryError):
        insp.find_processes("[bad")
    # Linux snapshot keeps case-sensitive env var lookup even on Windows
    assert insp.env_var("secret_key")["set"] is False
    # package_info filters issues by ecosystem
    snap = copy.deepcopy(before)
    snap["collectors"]["dependencies"]["data"]["issues"] = [
        {"name": "foo", "ecosystem": "python", "issue": "missing", "severity": "error"},
        {"name": "foo", "ecosystem": "npm", "issue": "missing", "severity": "error"},
    ]
    pkg = Inspector(snapshot=snap, live=False).package_info("foo", ecosystem="npm")
    assert [i["ecosystem"] for i in pkg["issues"]] == ["npm"]


def test_pid_exists_no_psutil():
    import os
    import sys

    from state_inspector.query import pid_exists

    assert pid_exists(os.getpid(), use_psutil=False) is True
    assert pid_exists(2**40, use_psutil=False) is False
    if sys.platform == "win32":
        # PID 4 (Windows System) returns ERROR_ACCESS_DENIED without elevation -> still alive
        assert pid_exists(4, use_psutil=False) is True


def test_pid_exists_posix_overflow_psutil_and_bool_guards(monkeypatch):
    import sys
    import types

    import state_inspector.query as query_mod
    from state_inspector.query import pid_exists

    kill_calls: list[tuple[int, int]] = []

    def fake_kill(pid: int, sig: int) -> None:
        kill_calls.append((pid, sig))
        if pid > 0x7FFFFFFF:
            raise OverflowError("signed integer is greater than maximum")
        if pid == 999999:
            raise ProcessLookupError()
        if pid == 1:
            raise PermissionError()

    monkeypatch.setattr(query_mod, "os", types.SimpleNamespace(name="posix", kill=fake_kill))

    # Bool and non-positive PIDs short-circuit without calling psutil or os.kill
    psutil_calls: list[int] = []

    def fake_psutil_pid_exists(pid: int) -> bool:
        psutil_calls.append(pid)
        if pid > 0x7FFFFFFF:
            raise OverflowError("signed integer is greater than maximum")
        return pid == 42

    monkeypatch.setitem(sys.modules, "psutil", types.SimpleNamespace(pid_exists=fake_psutil_pid_exists))

    assert pid_exists(True, use_psutil=True) is False
    assert pid_exists(True, use_psutil=False) is False
    assert pid_exists(False, use_psutil=False) is False
    assert pid_exists(0, use_psutil=False) is False
    assert pid_exists(-7, use_psutil=False) is False
    assert psutil_calls == [] and kill_calls == []

    # psutil path catches OverflowError cleanly without falling through to os.kill
    assert pid_exists(42, use_psutil=True) is True
    assert pid_exists(2**40, use_psutil=True) is False
    assert psutil_calls == [42, 2**40]
    assert kill_calls == []

    # POSIX os.kill path catches OverflowError and ProcessLookupError, treats PermissionError/0 as alive
    assert pid_exists(2**40, use_psutil=False) is False
    assert pid_exists(999999, use_psutil=False) is False
    assert pid_exists(1, use_psutil=False) is True
    assert pid_exists(1234, use_psutil=False) is True
    assert kill_calls == [(2**40, 0), (999999, 0), (1, 0), (1234, 0)]

    # Missing psutil falls back cleanly to POSIX path
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert pid_exists(2**40, use_psutil=True) is False
    assert kill_calls[-1] == (2**40, 0)
