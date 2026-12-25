"""Tests for streaming JSONL readers, streaming validation, SQLite WAL, indexes & pagination."""
from __future__ import annotations

import inspect
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from flight_recorder import (
    FakeClock,
    Recorder,
    RunStore,
    TraceError,
    iter_events,
    iter_run_events,
    validate_file,
)

ROOT = Path(__file__).resolve().parents[1]


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "flight_recorder", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        env=env,
        timeout=120,
    )


def test_iter_events_streaming_bom_and_truncated_tail(tmp_path: Path) -> None:
    p = tmp_path / "stream.jsonl"
    with Recorder(goal="stream", agent="bot", path=p, clock=FakeClock(), deterministic=True, capture_env=False) as rec:
        rec.observe("step", 1)
        rec.observe("step", 2)

    raw = p.read_text(encoding="utf-8")
    # UTF-8 BOM + trailing crash-truncated line + trailing blank line
    bom_trunc = tmp_path / "bom_trunc.jsonl"
    bom_trunc.write_bytes(b"\xef\xbb\xbf" + (raw + '{"v":1,"run_id":"x","seq":99\n\n').encode("utf-8"))

    gen = iter_events(bom_trunc)
    assert inspect.isgenerator(gen)
    ev0 = next(gen)
    assert ev0.type == "run_start"
    rest = list(gen)
    assert len(rest) == 3 and rest[-1].type == "run_end"

    # Alias iter_run_events matches identically
    assert [e.seq for e in iter_run_events(bom_trunc)] == [0, 1, 2, 3]

    # Strict mode rejects crash-truncated tail
    with pytest.raises(TraceError, match="invalid JSON"):
        list(iter_events(bom_trunc, tolerant=False))

    # Malformed line in the middle ALWAYS raises even when tolerant=True
    mid_bad = tmp_path / "mid_bad.jsonl"
    lines = raw.splitlines()
    mid_bad.write_text(lines[0] + "\n{corrupt\n" + lines[1] + "\n", encoding="utf-8")
    with pytest.raises(TraceError, match="line 2: invalid JSON"):
        list(iter_events(mid_bad, tolerant=True))

    # Non-object JSON and invalid UTF-8 raise TraceError
    non_obj = tmp_path / "non_obj.jsonl"
    non_obj.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(TraceError, match="JSON object"):
        list(iter_events(non_obj))

    bad_utf8 = tmp_path / "bad_utf8.jsonl"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(TraceError, match="UTF-8"):
        list(iter_events(bad_utf8))


def test_streaming_large_trace_validate_and_index(tmp_path: Path) -> None:
    p = tmp_path / "large.jsonl"
    n_obs = 1500
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"v": 1, "run_id": "big-1", "seq": 0, "ts": 1000.0, "type": "run_start",
                             "data": {"goal": "big", "agent": "scale", "inputs": {}}}) + "\n")
        for i in range(1, n_obs + 1):
            fh.write(json.dumps({"v": 1, "run_id": "big-1", "seq": i, "ts": 1000.0 + i * 0.001, "type": "observation",
                                 "data": {"source": "loop", "content": i}}) + "\n")
        fh.write(json.dumps({"v": 1, "run_id": "big-1", "seq": n_obs + 1, "ts": 1005.0, "type": "run_end",
                             "data": {"status": "success", "outcome": n_obs}}) + "\n")

    assert sum(1 for _ in iter_events(p)) == n_obs + 2
    rep = validate_file(p)
    assert rep.ok and rep.errors == [] and rep.warnings == [] and rep.n_events == n_obs + 2

    store = RunStore(tmp_path / "store")
    rec = store.index_path(p)
    assert rec.run_id == "big-1" and rec.n_events == n_obs + 2 and rec.status == "success"


def test_sqlite_wal_indexes_pagination_and_windows_cleanup(tmp_path: Path) -> None:
    store_dir = tmp_path / "wal_store"
    store = RunStore(store_dir)

    # Verify WAL journal mode and composite indexes exist
    con = sqlite3.connect(str(store.db_path))
    try:
        mode = con.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        indexes = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert "runs_status_started" in indexes
        assert "runs_agent_started" in indexes
    finally:
        con.close()

    # Record 5 deterministic runs with ascending start times
    clock = FakeClock(start=1766600000.0, step=1.0)
    for i in range(5):
        with Recorder(
            goal=f"task {i}",
            agent="alpha" if i % 2 == 0 else "beta",
            run_id=f"run-{i:02d}",
            store=store,
            clock=clock,
            capture_env=False,
        ) as rec:
            if i == 3:
                rec.fail("failed")
            else:
                rec.set_outcome(i)

    # Backwards-compatible default offset=0
    all_runs = store.list_runs()
    assert [r.run_id for r in all_runs] == ["run-00", "run-01", "run-02", "run-03", "run-04"]
    assert [r.run_id for r in store.list_runs(limit=2, offset=0)] == ["run-00", "run-01"]
    assert [r.run_id for r in store.list_runs(limit=2, offset=2)] == ["run-02", "run-03"]
    assert [r.run_id for r in store.list_runs(limit=2, offset=4)] == ["run-04"]
    assert [r.run_id for r in store.list_runs(offset=3)] == ["run-03", "run-04"]
    assert [r.run_id for r in store.query(agent="alpha", limit=1, offset=1)] == ["run-02"]

    with pytest.raises(ValueError, match="offset"):
        store.list_runs(offset=-1)
    with pytest.raises(ValueError, match="limit"):
        store.list_runs(limit=-1)

    # CLI --offset support
    p = _cli("list", "--store", str(store_dir), "--limit", "2", "--offset", "2", "--json")
    assert p.returncode == 0, p.stderr
    assert [r["run_id"] for r in json.loads(p.stdout)] == ["run-02", "run-03"]
    assert _cli("list", "--store", str(store_dir), "--offset", "-1").returncode == 2

    # Ensure no open SQLite file handles block directory removal on Windows
    shutil.rmtree(store_dir)
    assert not store_dir.exists()
