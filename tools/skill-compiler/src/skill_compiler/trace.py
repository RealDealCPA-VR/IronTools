"""Minimal, stand-alone IronTrace reader (the Skill Compiler does not import other tools)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class TraceError(ValueError):
    """Raised when a file is not a readable IronTrace run."""


@dataclass
class Event:
    seq: int
    ts: float
    type: str
    data: dict[str, Any]
    span_id: str | None = None
    parent_id: str | None = None


@dataclass
class Run:
    run_id: str
    events: list[Event]
    path: str | None = None
    truncated: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def start(self) -> Event | None:
        return self.events[0] if self.events and self.events[0].type == "run_start" else None

    @property
    def end(self) -> Event | None:
        return self.events[-1] if self.events and self.events[-1].type == "run_end" else None

    @property
    def goal(self) -> str:
        return str(self.start.data.get("goal", "")) if self.start else ""

    @property
    def agent(self) -> str:
        return str(self.start.data.get("agent", "")) if self.start else ""

    @property
    def inputs(self) -> dict[str, Any]:
        v = self.start.data.get("inputs") if self.start else None
        return v if isinstance(v, dict) else {}

    @property
    def status(self) -> str:
        return str(self.end.data.get("status", "unknown")) if self.end else "incomplete"

    @property
    def outcome(self) -> Any:
        return self.end.data.get("outcome") if self.end else None

    @property
    def label(self) -> str:
        return Path(self.path).stem if self.path else self.run_id


def parse_run(text: str, path: str | None = None) -> Run:
    events: list[Event] = []
    run_id = ""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = [ln for ln in text.splitlines() if ln.strip()]
    truncated = False
    for i, line in enumerate(lines):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            if i == len(lines) - 1:
                truncated = True
                break
            raise TraceError(f"{path or '<trace>'}: line {i + 1}: invalid JSON ({exc.msg})") from exc
        if not isinstance(obj, dict) or "type" not in obj:
            raise TraceError(f"{path or '<trace>'}: line {i + 1}: not an IronTrace event")
        run_id = run_id or str(obj.get("run_id", ""))
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        raw_seq = obj.get("seq", i)
        raw_ts = obj.get("ts", 0.0)
        try:
            seq = int(raw_seq)
            ts = float(raw_ts)
        except (TypeError, ValueError) as exc:
            raise TraceError(f"{path or '<trace>'}: line {i + 1}: invalid seq/ts ({exc})") from exc
        events.append(Event(seq, ts, str(obj["type"]), data, obj.get("span_id"), obj.get("parent_id")))
    if not events:
        raise TraceError(f"{path or '<trace>'}: no events")
    if events[-1].type != "run_end":
        truncated = True
    return Run(run_id=run_id, events=events, path=path, truncated=truncated)


def load_run(path: str | Path) -> Run:
    p = Path(path)
    return parse_run(p.read_text(encoding="utf-8-sig"), str(p))


def expand_paths(paths: list[str | Path]) -> list[Path]:
    """Expand directories into their ``*.jsonl`` files (sorted); keep files as given."""
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out.extend(sorted(p.glob("*.jsonl")))
        else:
            out.append(p)
    return out
