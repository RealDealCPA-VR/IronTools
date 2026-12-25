"""Live smoke test against the real host. Asserts structure only, never specific host state."""

from __future__ import annotations

import json

from state_inspector import COLLECTORS, Inspector, build_snapshot, catalog, summarize, validate_snapshot


def test_live_snapshot_structure(tmp_path):
    doc = build_snapshot(root=tmp_path, runtimes=["python", "git"])
    assert validate_snapshot(doc) == []
    assert set(doc["collectors"]) == set(COLLECTORS)
    json.dumps(doc)  # fully serialisable
    for name, res in doc["collectors"].items():
        assert set(res) >= {"ok", "data", "error", "warnings", "backend", "duration_ms"}, name
        assert isinstance(res["ok"], bool)
        if not res["ok"]:
            assert isinstance(res["error"], str) and res["error"]
    sysinfo = doc["collectors"]["system"]
    assert sysinfo["ok"] and sysinfo["data"]["cpu_count"] >= 1
    env = doc["collectors"]["environment"]
    assert env["ok"] and isinstance(env["data"]["variables"], list)
    if doc["collectors"]["processes"]["ok"]:
        procs = doc["collectors"]["processes"]["data"]
        assert procs and all(isinstance(p["pid"], int) and p["name"] for p in procs)
    if doc["collectors"]["network"]["ok"]:
        for lst in doc["collectors"]["network"]["data"]:
            assert 0 <= lst["port"] <= 65535 and lst["protocol"] in ("tcp", "tcp6", "udp", "udp6")
    summarize(doc)


def test_live_inspector_structure():
    insp = Inspector()
    res = insp.port_owner(1)
    assert set(res) == {"port", "in_use", "owners"}
    st = insp.service_status("zz-no-such-service-zz")
    assert st["found"] is False
    assert catalog()
