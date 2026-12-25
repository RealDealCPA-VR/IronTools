from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pytest  # noqa: E402

EXAMPLES = ROOT / "examples"


def trace_lines(run_id: str, calls: Iterable[Any]) -> str:
    """Minimal IronTrace JSONL for ``calls``: (prompt, response) tuples or llm_call data dicts."""
    base_ts = 1767225600.0
    events: list[dict[str, Any]] = [{"v": 1, "run_id": run_id, "seq": 0, "ts": base_ts,
                                     "type": "run_start", "span_id": None, "parent_id": None,
                                     "data": {"goal": "t", "agent": "test", "inputs": {}}}]
    for c in calls:
        data = dict(c) if isinstance(c, dict) else {"prompt": c[0], "response": c[1]}
        data.setdefault("model", "m-small")
        data.setdefault("tokens_in", max(1, len(str(data["prompt"])) // 4))
        data.setdefault("tokens_out", max(1, len(str(data["response"])) // 4))
        data.setdefault("latency_ms", 300)
        seq = len(events)
        events.append({"v": 1, "run_id": run_id, "seq": seq, "ts": base_ts + seq,
                       "type": "llm_call", "span_id": f"s{seq}", "parent_id": None, "data": data})
    seq = len(events)
    events.append({"v": 1, "run_id": run_id, "seq": seq, "ts": base_ts + seq,
                   "type": "run_end", "span_id": None, "parent_id": None,
                   "data": {"status": "success", "outcome": None}})
    return "".join(json.dumps(e) + "\n" for e in events)


@pytest.fixture
def make_traces(tmp_path: Path):
    """Write one trace file per run: ``make_traces({"r1": [...], "r2": [...]}, sub="train")``."""

    def make(runs: dict[str, list[Any]], sub: str = "traces") -> Path:
        d = tmp_path / sub
        d.mkdir(parents=True, exist_ok=True)
        for run_id, calls in runs.items():
            (d / f"{run_id}.jsonl").write_text(trace_lines(run_id, calls), encoding="utf-8")
        return d

    return make


@pytest.fixture
def examples_dir(request) -> Path:
    # Resolved from the requesting test file, not this module: when several tools are collected in one
    # pytest session, same-named fixtures from sibling tools' conftest.py files can shadow each other.
    return Path(request.path).resolve().parents[1] / "examples"
