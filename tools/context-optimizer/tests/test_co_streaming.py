"""Tests for streaming and bounded JSONL IronTrace ingestion in context-optimizer."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from context_optimizer.chunking import chunk_source
from context_optimizer.model import TRACE
from context_optimizer.optimizer import ContextOptimizer
from context_optimizer.sources import iter_jsonl_file, load_file, load_sources, load_trace_events

TOOL = Path(__file__).resolve().parents[1]


def _write_trace(path: Path, events: list[dict[str, Any]], *, bom: bool = False, trailing_garbage: str = "") -> None:
    with path.open("wb") as fh:
        if bom:
            fh.write(b"\xef\xbb\xbf")
        for ev in events:
            fh.write((json.dumps(ev) + "\n").encode("utf-8"))
        if trailing_garbage:
            fh.write(trailing_garbage.encode("utf-8"))


def test_iter_jsonl_file_bom_truncated_tail_and_max_bytes(tmp_path: Path) -> None:
    p = tmp_path / "run.jsonl"
    events = [
        {"v": 1, "run_id": "r1", "seq": i, "ts": float(i), "type": "observation", "data": {"content": f"msg-{i}"}}
        for i in range(10)
    ]
    _write_trace(p, events, bom=True, trailing_garbage='{"v":1,"run_id":"r1","seq":10,"data":{"broken')

    got = list(iter_jsonl_file(p))
    assert len(got) == 10 and got[0]["seq"] == 0 and got[-1]["seq"] == 9

    bounded = list(iter_jsonl_file(p, max_bytes=350))
    assert 1 <= len(bounded) < 10
    assert list(iter_jsonl_file(p, max_bytes=0)) == []


def test_load_file_streams_large_trace_without_read_bytes_duplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Create an IronTrace file > 1.3 MB (larger than MAX_BYTES=1_000_000) with BOM + crash-truncated tail
    trace = tmp_path / "large_agent.jsonl"
    payload = "payload-" + ("a" * 500)
    with trace.open("wb") as fh:
        fh.write(b"\xef\xbb\xbf")
        fh.write((json.dumps({"v": 1, "run_id": "big", "seq": 0, "ts": 1.0, "type": "run_start",
                              "data": {"goal": "diagnose checkout failure", "agent": "bot"}}) + "\n").encode("utf-8"))
        for i in range(1, 2400):
            ev = {"v": 1, "run_id": "big", "seq": i, "ts": 1.0 + i, "type": "observation",
                  "data": {"source": "log", "content": payload}}
            fh.write((json.dumps(ev) + "\n").encode("utf-8"))
        fh.write((json.dumps({"v": 1, "run_id": "big", "seq": 2400, "ts": 2500.0, "type": "error",
                              "data": {"kind": "CheckoutTimeout", "message": "payment gateway timed out"}}) + "\n").encode("utf-8"))
        fh.write(b'{"v":1,"run_id":"big","seq":2401,"type":"run_end","trun')
    assert trace.stat().st_size > 1_200_000

    def _forbid_read_bytes(self: Path) -> bytes:
        raise AssertionError(f"load_file must stream IronTrace instead of calling read_bytes on {self}")

    monkeypatch.setattr(Path, "read_bytes", _forbid_read_bytes)

    src = load_file(trace, base=tmp_path)
    assert src is not None
    assert src.kind == TRACE
    assert src.text == ""  # raw JSONL is NOT duplicated in RAM
    assert isinstance(src.data, list) and len(src.data) == 2401
    assert src.data[0]["type"] == "run_start"
    assert src.data[-1]["type"] == "error"

    chunks = chunk_source(src)
    assert chunks
    opt = ContextOptimizer()
    sel = opt.optimize("why did CheckoutTimeout happen in payment gateway?", [src], budget=400)
    assert sel.chunks and any("CheckoutTimeout" in c.text for c in sel.chunks)


def test_load_trace_events_bounded_retention_preserves_start_errors_and_tail(tmp_path: Path) -> None:
    trace = tmp_path / "bounded.jsonl"
    events: list[dict[str, Any]] = [
        {"v": 1, "run_id": "b", "seq": 0, "ts": 0.0, "type": "run_start", "data": {"goal": "g"}},
    ]
    for i in range(1, 25):
        if i == 5:
            events.append({"v": 1, "run_id": "b", "seq": i, "ts": float(i), "type": "error",
                           "data": {"kind": "DiskFull", "message": "no space"}})
        elif i == 10:
            events.append({"v": 1, "run_id": "b", "seq": i, "ts": float(i), "type": "tool_result",
                           "data": {"call_id": "c1", "ok": False, "output": None, "error": "boom"}})
        else:
            events.append({"v": 1, "run_id": "b", "seq": i, "ts": float(i), "type": "observation",
                           "data": {"content": f"step {i}"}})
    events.append({"v": 1, "run_id": "b", "seq": 25, "ts": 25.0, "type": "run_end", "data": {"status": "failure"}})
    _write_trace(trace, events)

    kept = load_trace_events(trace, max_events=6)
    seqs = [e["seq"] for e in kept]
    assert len(kept) == 6
    assert seqs == sorted(seqs)
    assert 0 in seqs   # run_start preserved
    assert 5 in seqs   # error event preserved
    assert 10 in seqs  # failed tool_result preserved
    assert 25 in seqs  # run_end tail preserved


def test_binary_jsonl_rejected_and_cli_tokens_on_streamed_trace(tmp_path: Path) -> None:
    bin_jsonl = tmp_path / "binary.jsonl"
    bin_jsonl.write_bytes(b'{"run_id":"r","seq":0,"type":"run_start"}\x00\x01\x02')
    assert load_file(bin_jsonl) is None

    trace = tmp_path / "ok.jsonl"
    _write_trace(
        trace,
        [
            {"v": 1, "run_id": "r", "seq": 0, "ts": 1.0, "type": "run_start", "data": {"goal": "test tokens"}},
            {"v": 1, "run_id": "r", "seq": 1, "ts": 2.0, "type": "run_end", "data": {"status": "success"}},
        ],
        bom=True,
    )
    loaded = load_sources([trace], base=tmp_path)
    assert len(loaded) == 1 and loaded[0].kind == TRACE and loaded[0].text == ""

    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        [sys.executable, "-m", "context_optimizer", "tokens", str(trace), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    tok = json.loads(proc.stdout)
    assert tok["total"] > 0 and tok["files"][0]["tokens"] > 0
