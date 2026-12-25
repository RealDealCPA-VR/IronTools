"""IronTrace validator: envelope schema, payload schema, ordering and pairing rules."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .trace import FORMAT_VERSION, KNOWN_TYPES, REQUIRED_DATA, RUN_STATUSES


@dataclass
class Issue:
    level: str  # error | warning
    line: int | None
    code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"level": self.level, "line": self.line, "code": self.code, "message": self.message}

    def __str__(self) -> str:
        loc = f"line {self.line}" if self.line is not None else "file"
        return f"{self.level.upper():7} {loc:>9}  {self.code}: {self.message}"


@dataclass
class ValidationReport:
    path: str | None = None
    issues: list[Issue] = field(default_factory=list)
    n_events: int = 0

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, line: int | None, code: str, message: str) -> None:
        self.issues.append(Issue("error", line, code, message))

    def warn(self, line: int | None, code: str, message: str) -> None:
        self.issues.append(Issue("warning", line, code, message))

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "ok": self.ok,
            "events": self.n_events,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "issues": [i.to_dict() for i in self.issues],
        }

    def render(self) -> str:
        head = f"{self.path or '<trace>'}: {'valid' if self.ok else 'INVALID'} " \
               f"({self.n_events} events, {len(self.errors)} errors, {len(self.warnings)} warnings)"
        return "\n".join([head] + ["  " + str(i) for i in self.issues])


def _type_ok(value: Any, types: tuple[type, ...]) -> bool:
    if object in types:
        return True
    if bool in types:
        return isinstance(value, bool)
    if int in types and isinstance(value, bool):
        return False
    return isinstance(value, types)


def validate_events(objs: Iterable[tuple[int, Any]], report: ValidationReport | None = None,
                    *, strict_types: bool = False) -> ValidationReport:
    """Validate parsed JSON objects given as ``(line_number, obj)`` pairs in one streaming pass.

    ``strict_types`` turns unknown event types into errors (default: warnings, since the
    spec says consumers must ignore them).
    """
    rep = report or ValidationReport()

    run_id: str | None = None
    prev_seq: int | None = None
    prev_ts: float | None = None
    open_calls: dict[str, int] = {}
    seen_calls: set[str] = set()
    # LLM spans are written after the events nested inside them, so verify parent_id refs at EOF
    seen_spans: set[str] = set()
    parent_refs: list[tuple[int, str]] = []
    span_starts: dict[str, int] = {}
    run_end_positions: list[tuple[int, int]] = []
    n_start = n_end = 0
    n_events = 0

    for idx, (line, obj) in enumerate(objs):
        n_events += 1
        if not isinstance(obj, dict):
            rep.error(line, "not_object", "event is not a JSON object")
            continue
        # envelope ---------------------------------------------------------
        v = obj.get("v")
        if v is None:
            rep.error(line, "missing_field", "missing 'v'")
        elif not _type_ok(v, (int,)):
            rep.error(line, "bad_type", "'v' must be an integer")
        elif v != FORMAT_VERSION:
            rep.warn(line, "version", f"format version {v} (validator knows {FORMAT_VERSION})")
        for name, types in (("run_id", (str,)), ("seq", (int,)), ("ts", (int, float)), ("type", (str,)),
                            ("data", (dict,))):
            if name not in obj:
                rep.error(line, "missing_field", f"missing '{name}'")
            elif not _type_ok(obj[name], types):
                rep.error(line, "bad_type", f"'{name}' has wrong type ({type(obj[name]).__name__})")
        for name in ("span_id", "parent_id"):
            if name in obj and obj[name] is not None and not isinstance(obj[name], str):
                rep.error(line, "bad_type", f"'{name}' must be a string")

        sid = obj.get("span_id")
        if isinstance(sid, str):
            seen_spans.add(sid)

        rid = obj.get("run_id")
        if isinstance(rid, str):
            if run_id is None:
                run_id = rid
            elif rid != run_id:
                rep.error(line, "run_id_mismatch", f"run_id {rid!r} differs from {run_id!r}")

        seq = obj.get("seq")
        if _type_ok(seq, (int,)):
            if seq < 0:
                rep.error(line, "negative_seq", f"seq {seq} must be >= 0")
            elif prev_seq is None:
                if seq != 0:
                    rep.warn(line, "seq_start", f"first seq is {seq}, expected 0")
            elif seq <= prev_seq:
                rep.error(line, "seq_order", f"seq {seq} is not greater than previous {prev_seq}")
            elif seq != prev_seq + 1:
                rep.warn(line, "seq_gap", f"seq jumps from {prev_seq} to {seq}")
            if seq >= 0:
                prev_seq = seq if prev_seq is None or seq > prev_seq else prev_seq

        ts = obj.get("ts")
        if _type_ok(ts, (int, float)):
            if not math.isfinite(ts):
                rep.error(line, "bad_type", "'ts' must be a finite number")
            else:
                if prev_ts is not None and ts < prev_ts:
                    rep.warn(line, "ts_order", f"timestamp goes backwards ({ts} < {prev_ts})")
                prev_ts = ts

        etype = obj.get("type")
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        if not isinstance(etype, str):
            continue

        # placement ----------------------------------------------------------
        if etype == "run_start":
            n_start += 1
            if idx != 0:
                rep.error(line, "run_start_position", "run_start must be the first event")
        elif idx == 0:
            rep.error(line, "run_start_position", f"first event is {etype!r}, expected run_start")
        if etype == "run_end":
            n_end += 1
            run_end_positions.append((idx, line))

        # payload --------------------------------------------------------------
        if etype not in KNOWN_TYPES:
            (rep.error if strict_types else rep.warn)(line, "unknown_type", f"unknown event type {etype!r}")
        else:
            for fname, ftypes in REQUIRED_DATA.get(etype, {}).items():
                if fname not in data:
                    rep.error(line, "missing_data", f"{etype}.data missing '{fname}'")
                elif not _type_ok(data[fname], ftypes):
                    rep.error(line, "bad_data_type",
                              f"{etype}.data.{fname} has wrong type ({type(data[fname]).__name__})")

            if etype == "run_end" and isinstance(data.get("status"), str) and data["status"] not in RUN_STATUSES:
                rep.error(line, "bad_status", f"run_end status {data['status']!r} not in {RUN_STATUSES}")
            if etype == "llm_call":
                for k in ("tokens_in", "tokens_out"):
                    if _type_ok(data.get(k), (int,)) and data[k] < 0:
                        rep.error(line, "negative_tokens", f"{k} is negative")
                if isinstance(data.get("prompt"), list):
                    for m in data["prompt"]:
                        if not isinstance(m, dict) or "content" not in m:
                            rep.warn(line, "message_shape", "prompt messages should be objects with 'content'")
                            break
            if etype in ("tool_result", "llm_call") and _type_ok(data.get("latency_ms"), (int, float)):
                if not math.isfinite(data["latency_ms"]):
                    rep.error(line, "bad_data_type", f"{etype}.data.latency_ms must be a finite number")
                elif data["latency_ms"] < 0:
                    rep.error(line, "negative_latency", "latency_ms is negative")
            if etype == "tool_call" and isinstance(data.get("call_id"), str):
                cid = data["call_id"]
                if cid in seen_calls:
                    rep.error(line, "duplicate_call_id", f"call_id {cid!r} used twice")
                seen_calls.add(cid)
                open_calls[cid] = line
            if etype == "tool_result" and isinstance(data.get("call_id"), str):
                cid = data["call_id"]
                if cid not in open_calls:
                    rep.error(line, "orphan_result", f"tool_result for unknown or already-answered call_id {cid!r}")
                else:
                    del open_calls[cid]
                if data.get("ok") is False and not data.get("error"):
                    rep.warn(line, "missing_error", "failed tool_result has no 'error' message")

        # spans ------------------------------------------------------------------
        if isinstance(sid, str):
            if etype == "span_start":
                span_starts[sid] = line
            if etype == "span_end":
                span_starts.pop(sid, None)
        pid = obj.get("parent_id")
        if isinstance(pid, str):
            parent_refs.append((line, pid))

    rep.n_events = n_events
    if n_events == 0:
        rep.error(None, "empty", "trace contains no events")
        return rep

    for end_idx, end_line in run_end_positions:
        if end_idx != n_events - 1:
            rep.error(end_line, "run_end_position", "run_end must be the last event")
    for line, pid in parent_refs:
        if pid not in seen_spans:
            rep.warn(line, "unknown_parent", f"parent_id {pid!r} does not refer to any span in the run")

    if n_start == 0:
        rep.error(None, "missing_run_start", "no run_start event")
    elif n_start > 1:
        rep.error(None, "multiple_run_start", f"{n_start} run_start events")
    if n_end == 0:
        rep.error(None, "missing_run_end", "no run_end event (truncated or crashed run)")
    elif n_end > 1:
        rep.error(None, "multiple_run_end", f"{n_end} run_end events")
    for cid, line in open_calls.items():
        rep.warn(line, "unanswered_call", f"tool_call {cid!r} has no tool_result")
    for sid, line in span_starts.items():
        rep.warn(line, "unclosed_span", f"span {sid!r} has no span_end")
    return rep


def _iter_json_lines(lines: Iterable[str], rep: ValidationReport) -> Iterable[tuple[int, Any]]:
    first = True
    for i, line in enumerate(lines, start=1):
        if first:
            first = False
            if line.startswith("\ufeff"):
                line = line[1:]
        if not line.strip():
            continue
        try:
            yield (i, json.loads(line))
        except json.JSONDecodeError as exc:
            rep.error(i, "invalid_json", exc.msg)


def validate_text(text: str, path: str | None = None, *, strict_types: bool = False) -> ValidationReport:
    rep = ValidationReport(path=path)
    return validate_events(_iter_json_lines(text.lstrip("\ufeff").splitlines(), rep), rep, strict_types=strict_types)


def validate_file(path: str | Path, *, strict_types: bool = False) -> ValidationReport:
    """Validate an IronTrace JSONL file in a single streaming pass (UTF-8 BOM safe)."""
    p = Path(path)
    rep = ValidationReport(path=str(p))
    try:
        with p.open("r", encoding="utf-8-sig") as fh:
            return validate_events(_iter_json_lines(fh, rep), rep, strict_types=strict_types)
    except (OSError, UnicodeDecodeError) as exc:
        rep.error(None, "unreadable", str(exc))
        return rep
