"""IronTrace v1 data model: events, runs, JSON-safe conversion, loading and writing.

One IronTrace file is one run: newline-delimited JSON, ``run_start`` first and
``run_end`` last. See ``docs/IRONTRACE.md`` at the repository root.
"""
from __future__ import annotations

import base64
import dataclasses
import datetime as _dt
import enum
import json
import math
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, Iterable, Iterator

FORMAT_VERSION = 1

#: Event types defined by the IronTrace v1 spec.
CORE_TYPES = (
    "run_start",
    "decision",
    "llm_call",
    "tool_call",
    "tool_result",
    "state_change",
    "observation",
    "error",
    "run_end",
)
#: Extension event types emitted by the Flight Recorder (consumers may ignore them).
EXTENSION_TYPES = ("span_start", "span_end")
KNOWN_TYPES = CORE_TYPES + EXTENSION_TYPES

RUN_STATUSES = ("success", "failure", "aborted")

#: Required ``data`` fields (name -> allowed python types) per core event type.
REQUIRED_DATA: dict[str, dict[str, tuple[type, ...]]] = {
    "run_start": {"goal": (str,), "agent": (str,), "inputs": (dict,)},
    "decision": {"thought": (str,)},
    "llm_call": {
        "model": (str,),
        "prompt": (str, list),
        "response": (str,),
        "tokens_in": (int,),
        "tokens_out": (int,),
        "latency_ms": (int, float),
    },
    "tool_call": {"tool": (str,), "args": (dict,), "call_id": (str,)},
    "tool_result": {"call_id": (str,), "ok": (bool,), "output": (object,), "latency_ms": (int, float)},
    "state_change": {"key": (str,), "before": (object,), "after": (object,)},
    "observation": {"source": (str,), "content": (object,)},
    "error": {"kind": (str,), "message": (str,)},
    "run_end": {"status": (str,), "outcome": (object,)},
    "span_start": {"name": (str,)},
    "span_end": {"name": (str,)},
}


class TraceError(ValueError):
    """Raised when a file cannot be parsed as IronTrace."""


def to_jsonable(value: Any, *, _depth: int = 0) -> Any:
    """Convert an arbitrary Python value into something ``json.dumps`` accepts.

    Paths become strings, sets become sorted lists, bytes become base64 (or text when
    decodable), dataclasses become dicts, enums their value, non-finite floats strings,
    and unknown objects their ``repr``. Conversion is deterministic.
    """
    if _depth > 40:
        return repr(value)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return repr(value)
    if isinstance(value, dict):
        return {str(k): to_jsonable(v, _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v, _depth=_depth + 1) for v in value]
    if isinstance(value, (set, frozenset)):
        items = [to_jsonable(v, _depth=_depth + 1) for v in value]
        try:
            return sorted(items)  # type: ignore[type-var]
        except TypeError:
            return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(value, PurePath):
        return value.as_posix() if not isinstance(value, Path) else str(value).replace("\\", "/")
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return {"__bytes_b64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, enum.Enum):
        return to_jsonable(value.value, _depth=_depth + 1)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: to_jsonable(getattr(value, f.name), _depth=_depth + 1)
            for f in dataclasses.fields(value)
        }
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            return to_jsonable(value.to_dict(), _depth=_depth + 1)
        except Exception:  # pragma: no cover - defensive
            pass
    return repr(value)


@dataclass
class Event:
    """One IronTrace line."""

    run_id: str
    seq: int
    ts: float
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    span_id: str | None = None
    parent_id: str | None = None
    v: int = FORMAT_VERSION
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"v": self.v, "run_id": self.run_id, "seq": self.seq, "ts": self.ts, "type": self.type}
        if self.span_id is not None:
            out["span_id"] = self.span_id
        if self.parent_id is not None:
            out["parent_id"] = self.parent_id
        out["data"] = self.data
        for k, v in self.extra.items():
            out.setdefault(k, v)
        return out

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, obj: dict[str, Any]) -> "Event":
        known = {"v", "run_id", "seq", "ts", "type", "span_id", "parent_id", "data"}
        data = obj.get("data")
        return cls(
            run_id=str(obj.get("run_id", "")),
            seq=int(obj.get("seq", 0)),
            ts=float(obj.get("ts", 0.0)),
            type=str(obj.get("type", "")),
            data=data if isinstance(data, dict) else {},
            span_id=obj.get("span_id"),
            parent_id=obj.get("parent_id"),
            v=int(obj.get("v", FORMAT_VERSION)),
            extra={k: v for k, v in obj.items() if k not in known},
        )

    # Convenience accessors -------------------------------------------------
    @property
    def tool(self) -> str | None:
        return self.data.get("tool") if self.type == "tool_call" else None

    @property
    def call_id(self) -> str | None:
        return self.data.get("call_id")


@dataclass
class Run:
    """A loaded IronTrace run."""

    events: list[Event]
    path: Path | None = None
    truncated: bool = False

    # --- identity -----------------------------------------------------------
    @property
    def run_id(self) -> str:
        return self.events[0].run_id if self.events else ""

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
        inp = self.start.data.get("inputs") if self.start else None
        return inp if isinstance(inp, dict) else {}

    @property
    def status(self) -> str:
        """``success``/``failure``/``aborted``, or ``incomplete`` when run_end is missing."""
        return str(self.end.data.get("status", "unknown")) if self.end else "incomplete"

    @property
    def outcome(self) -> Any:
        return self.end.data.get("outcome") if self.end else None

    @property
    def started(self) -> float:
        return self.events[0].ts if self.events else 0.0

    @property
    def ended(self) -> float:
        return self.events[-1].ts if self.events else 0.0

    @property
    def duration_ms(self) -> float:
        return round((self.ended - self.started) * 1000.0, 3)

    # --- selections ----------------------------------------------------------
    def of_type(self, *types: str) -> list[Event]:
        return [e for e in self.events if e.type in types]

    @property
    def tool_calls(self) -> list[Event]:
        return self.of_type("tool_call")

    @property
    def llm_calls(self) -> list[Event]:
        return self.of_type("llm_call")

    def results_by_call_id(self) -> dict[str, Event]:
        return {
            str(cid): e
            for e in self.of_type("tool_result")
            if (cid := e.data.get("call_id")) is not None
        }

    def tool_pairs(self) -> list[tuple[Event, Event | None]]:
        """Each ``tool_call`` with its matching ``tool_result`` (or None)."""
        results = self.results_by_call_id()
        return [
            (c, results.get(str(cid)) if (cid := c.data.get("call_id")) is not None else None)
            for c in self.tool_calls
        ]

    def __len__(self) -> int:
        return len(self.events)

    def __iter__(self) -> Iterator[Event]:
        return iter(self.events)

    def to_jsonl(self) -> str:
        return "".join(e.to_json() + "\n" for e in self.events)


def _iter_parsed_lines(
    lines: Iterable[str],
    *,
    tolerant: bool = True,
    state: dict[str, bool] | None = None,
) -> Iterator[Event]:
    """Stream-parse JSONL lines into :class:`Event` objects in O(1) memory.

    Uses a 1-item error lookahead so a malformed *final* non-empty line (a crash
    mid-write) is tolerated when ``tolerant`` is True, while malformed JSON earlier
    in the stream raises :class:`TraceError`.
    """
    pending_err: tuple[int, str] | None = None
    first_line = True
    for line_no, raw_line in enumerate(lines, start=1):
        if first_line:
            first_line = False
            if raw_line.startswith("\ufeff"):
                raw_line = raw_line[1:]
        stripped = raw_line.strip()
        if not stripped:
            continue
        if pending_err is not None:
            bad_no, bad_msg = pending_err
            raise TraceError(f"line {bad_no}: invalid JSON ({bad_msg})")
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            if tolerant:
                pending_err = (line_no, exc.msg)
                continue
            raise TraceError(f"line {line_no}: invalid JSON ({exc.msg})") from exc
        if not isinstance(obj, dict):
            raise TraceError(f"line {line_no}: expected a JSON object")
        try:
            yield Event.from_dict(obj)
        except (TypeError, ValueError) as exc:
            raise TraceError(f"line {line_no}: invalid event fields ({exc})") from exc
    if pending_err is not None and state is not None:
        state["truncated"] = True


def iter_events(path: str | Path, *, tolerant: bool = True) -> Iterator[Event]:
    """Stream :class:`Event` objects from an IronTrace JSONL file in O(1) memory.

    Safely strips a leading UTF-8 BOM. When ``tolerant`` is True, a crash-truncated
    malformed final line is ignored; malformed JSON earlier in the file raises
    :class:`TraceError`.
    """
    p = Path(path)
    try:
        fh = p.open("r", encoding="utf-8-sig")
    except FileNotFoundError:
        raise
    with fh:
        try:
            yield from _iter_parsed_lines(fh, tolerant=tolerant)
        except UnicodeDecodeError as exc:
            raise TraceError(f"{p}: not valid UTF-8 ({exc.reason})") from exc


def iter_run_events(path: str | Path, *, tolerant: bool = True) -> Iterator[Event]:
    """Alias for :func:`iter_events` — stream events from an IronTrace file."""
    return iter_events(path, tolerant=tolerant)


def parse_lines(lines: Iterable[str], *, tolerant: bool = True) -> tuple[list[Event], bool]:
    """Parse JSONL lines into events.

    With ``tolerant`` a malformed *final* line (a crash mid-write) is dropped and the
    run is flagged truncated; malformed lines elsewhere always raise ``TraceError``.
    """
    state: dict[str, bool] = {"truncated": False}
    events = list(_iter_parsed_lines(lines, tolerant=tolerant, state=state))
    truncated = state["truncated"]
    if events and events[-1].type != "run_end":
        truncated = True
    return events, truncated


def load_run(path: str | Path, *, tolerant: bool = True) -> Run:
    """Load an IronTrace file into a :class:`Run` using streaming line-by-line I/O."""
    p = Path(path)
    try:
        fh = p.open("r", encoding="utf-8-sig")
    except FileNotFoundError:
        raise
    with fh:
        try:
            events, truncated = parse_lines(fh, tolerant=tolerant)
        except UnicodeDecodeError as exc:
            raise TraceError(f"{p}: not valid UTF-8 ({exc.reason})") from exc
    if not events:
        raise TraceError(f"{p}: no events")
    return Run(events=events, path=p, truncated=truncated)


def loads_run(text: str, *, tolerant: bool = True) -> Run:
    events, truncated = parse_lines(text.lstrip("\ufeff").splitlines(), tolerant=tolerant)
    if not events:
        raise TraceError("no events")
    return Run(events=events, truncated=truncated)


def dump_run(run: Run | Iterable[Event], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    events = run.events if isinstance(run, Run) else list(run)
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        for e in events:
            fh.write(e.to_json() + "\n")
    return p


def estimate_tokens(value: Any) -> int:
    """Cheap deterministic token estimate (~4 characters per token)."""
    if value is None:
        return 0
    if not isinstance(value, str):
        value = json.dumps(to_jsonable(value), ensure_ascii=False)
    return max(1, math.ceil(len(value) / 4)) if value else 0


def short(value: Any, width: int = 60) -> str:
    """Compact one-line preview of a value for terminal output."""
    if isinstance(value, str):
        text = repr(value)
    else:
        text = json.dumps(to_jsonable(value), ensure_ascii=False, separators=(",", ":"))
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    if len(text) > width:
        if width <= 3:
            return text[: max(0, width)]
        text = text[: width - 3] + "..."
    return text
