"""Core data model: frames, exceptions, error events and clusters."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any


def _first_str(d: dict[str, Any], keys: tuple[str, ...], default: str) -> str:
    for k in keys:
        v = d.get(k)
        if v is not None and v != "":
            return str(v)
    return default


@dataclass
class Frame:
    """One stack frame (innermost frames come last, as in Python tracebacks)."""

    filename: str
    lineno: int | None = None
    function: str = "<module>"
    line: str | None = None
    module: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"filename": self.filename, "lineno": self.lineno, "function": self.function}
        if self.line is not None:
            d["line"] = self.line
        if self.module is not None:
            d["module"] = self.module
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Frame":
        lineno = d.get("lineno", d.get("line_number", d.get("lineNumber")))
        if isinstance(lineno, bool):
            lineno = None
        if lineno is None and isinstance(d.get("line"), int) and not isinstance(d.get("line"), bool):
            lineno = d["line"]  # some reporters use "line" for the line number
        try:
            lineno = int(lineno) if lineno is not None and not isinstance(lineno, bool) else None
        except (TypeError, ValueError):
            lineno = None
        line = d.get("line", d.get("code", d.get("context_line")))
        mod = d.get("module")
        return cls(
            filename=_first_str(d, ("filename", "file", "abs_path", "path"), "<unknown>"),
            lineno=lineno,
            function=_first_str(d, ("function", "func", "name"), "<module>"),
            line=str(line).strip() if isinstance(line, str) else None,
            module=str(mod) if mod is not None else None,
        )


@dataclass
class ExceptionInfo:
    """A single exception: type, message and the frames that led to it."""

    exc_type: str
    message: str = ""
    frames: list[Frame] = field(default_factory=list)
    relation: str | None = None  # how this exception relates to the NEXT one: "cause" | "context"

    @property
    def short_type(self) -> str:
        return self.exc_type.rsplit(".", 1)[-1]

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "exc_type": self.exc_type,
            "message": self.message,
            "frames": [f.to_dict() for f in self.frames],
        }
        if self.relation:
            d["relation"] = self.relation
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ExceptionInfo":
        raw_frames = d.get("frames")
        frames = [Frame.from_dict(f) for f in raw_frames if isinstance(f, dict)] if isinstance(raw_frames, list) else []
        msg = d.get("message")
        rel = d.get("relation")
        return cls(
            exc_type=_first_str(d, ("exc_type", "type"), "Exception"),
            message="" if msg is None else str(msg),
            frames=frames,
            relation=str(rel) if rel is not None else None,
        )


@dataclass
class ErrorEvent:
    """One observed failure occurrence.

    ``exception`` is the final (outermost raised) exception; ``chain`` holds the earlier
    exceptions of a chained traceback, oldest first (``chain[0]`` is the root cause).
    """

    exception: ExceptionInfo
    chain: list[ExceptionInfo] = field(default_factory=list)
    ts: float | None = None
    source: str = "unknown"
    location: str = ""  # file:line (or run_id:seq) where the event was read from
    context: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    # filled by normalize.annotate()
    fingerprint: str = ""
    template: str = ""
    stack_signature: str = ""

    # convenience accessors -------------------------------------------------------------
    @property
    def exc_type(self) -> str:
        return self.exception.exc_type

    @property
    def message(self) -> str:
        return self.exception.message

    @property
    def frames(self) -> list[Frame]:
        return self.exception.frames

    @property
    def root_cause(self) -> ExceptionInfo | None:
        return self.chain[0] if self.chain else None

    def all_frames(self) -> list[Frame]:
        out: list[Frame] = []
        for exc in [*self.chain, self.exception]:
            out.extend(exc.frames)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "exc_type": self.exc_type,
            "message": self.message,
            "frames": [f.to_dict() for f in self.frames],
            "chain": [c.to_dict() for c in self.chain],
            "ts": self.ts,
            "source": self.source,
            "location": self.location,
            "context": self.context,
            "raw": self.raw,
            "fingerprint": self.fingerprint,
            "template": self.template,
            "stack_signature": self.stack_signature,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ErrorEvent":
        """Build from an ErrorEvent dict (as produced by ``to_dict``) or a loose dict."""
        raw_frames = d.get("frames")
        frames = [Frame.from_dict(f) for f in raw_frames if isinstance(f, dict)] if isinstance(raw_frames, list) else []
        raw_chain = d.get("chain")
        chain = [ExceptionInfo.from_dict(c) for c in raw_chain if isinstance(c, dict)] if isinstance(raw_chain, list) else []
        msg = d.get("message")
        exc = ExceptionInfo(
            exc_type=_first_str(d, ("exc_type", "type"), "Exception"),
            message="" if msg is None else str(msg),
            frames=frames,
        )
        ts = d.get("ts")
        ts_val: float | None = None
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            f = float(ts)
            if math.isfinite(f):
                ts_val = f
        raw_ctx = d.get("context")
        ctx = dict(raw_ctx) if isinstance(raw_ctx, dict) else {}
        return cls(
            exception=exc,
            chain=chain,
            ts=ts_val,
            source=_first_str(d, ("source",), "unknown"),
            location="" if d.get("location") is None else str(d.get("location")),
            context=ctx,
            raw="" if d.get("raw") is None else str(d.get("raw")),
            fingerprint="" if d.get("fingerprint") is None else str(d.get("fingerprint")),
            template="" if d.get("template") is None else str(d.get("template")),
            stack_signature="" if d.get("stack_signature") is None else str(d.get("stack_signature")),
        )


@dataclass
class Cluster:
    """A failure group: all occurrences sharing one fingerprint."""

    fingerprint: str
    exc_type: str
    template: str
    stack_signature: str
    count: int = 0
    first_seen: float | None = None
    last_seen: float | None = None
    sources: list[str] = field(default_factory=list)
    remediation: str | None = None
    examples: list[ErrorEvent] = field(default_factory=list)

    @property
    def short_type(self) -> str:
        return self.exc_type.rsplit(".", 1)[-1]

    def to_dict(self, with_examples: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {
            "fingerprint": self.fingerprint,
            "exc_type": self.exc_type,
            "template": self.template,
            "stack_signature": self.stack_signature,
            "count": self.count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "sources": self.sources,
            "remediation": self.remediation,
        }
        if with_examples:
            d["examples"] = [e.to_dict() for e in self.examples]
        return d


SEVERITIES = ["info", "low", "medium", "high", "critical"]


def severity_rank(sev: str | None) -> int:
    try:
        return SEVERITIES.index((sev or "info").lower())
    except ValueError:
        return 0
