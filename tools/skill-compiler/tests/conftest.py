from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pytest  # noqa: E402

EXAMPLES = ROOT / "examples"


@pytest.fixture
def examples_dir(request) -> Path:
    # Resolved from the requesting test file, not this module: when several tools are collected in one
    # pytest session, same-named fixtures from sibling tools' conftest.py files can shadow each other.
    return Path(request.path).resolve().parents[1] / "examples"


import json  # noqa: E402
from typing import Any  # noqa: E402


def make_trace(path: Path, run_id: str, inputs: dict[str, Any], steps: list[tuple], outcome: Any = None,
               status: str = "success", goal: str = "Do the task", end: bool = True) -> Path:
    """Write a synthetic IronTrace file. Steps: ("tool", name, args, output[, ok]) or ("llm", prompt, response)."""
    lines = []
    seq = 0

    def emit(type_: str, data: dict, **kw: Any) -> None:
        nonlocal seq
        lines.append(json.dumps({"v": 1, "run_id": run_id, "seq": seq, "ts": 1.0 + seq, "type": type_, **kw,
                                 "data": data}))
        seq += 1

    emit("run_start", {"goal": goal, "agent": "test", "inputs": inputs})
    for i, st in enumerate(steps):
        if st[0] == "llm":
            emit("llm_call", {"model": "m", "prompt": st[1], "response": st[2], "tokens_in": 1, "tokens_out": 1,
                              "latency_ms": 1})
        elif st[0] == "decision":
            emit("decision", {"thought": st[1]})
        else:
            ok = st[4] if len(st) > 4 else True
            emit("tool_call", {"tool": st[1], "args": st[2], "call_id": f"c{i}"})
            res = {"call_id": f"c{i}", "ok": ok, "output": st[3], "latency_ms": 1}
            if not ok:
                res["error"] = "RuntimeError: boom"
            emit("tool_result", res)
    if end:
        emit("run_end", {"status": status, "outcome": outcome})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def trace_factory(tmp_path: Path):
    def factory(name: str, *args: Any, **kwargs: Any) -> Path:
        return make_trace(tmp_path / "traces" / f"{name}.jsonl", name, *args, **kwargs)

    return factory
