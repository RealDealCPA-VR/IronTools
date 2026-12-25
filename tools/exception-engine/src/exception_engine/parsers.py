"""Ingestion: turn tracebacks, log files, JSON error reports and IronTrace runs into ErrorEvents."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from .models import ErrorEvent, ExceptionInfo, Frame
from .normalize import annotate

FORMATS = ("auto", "text", "traceback", "log", "json", "irontrace")

TB_START = re.compile(r"^(?P<indent>[ \t]*)Traceback \(most recent call last\):\s*$")
FRAME_RE = re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+)(?:, in (?P<func>.+?))?\s*$')
CAUSE_MARK = "The above exception was the direct cause of the following exception:"
CONTEXT_MARK = "During handling of the above exception, another exception occurred:"
EXC_LINE = re.compile(r"^(?P<type>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)(?::[ \t]?(?P<msg>.*))?$")
CARET_LINE = re.compile(r"^\s*[\^~][\^~\s]*$")
REPEAT_LINE = re.compile(r"^\s*\[Previous line repeated \d+ more times?\]\s*$")

_TS = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
_LEVELS = r"TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|ERR|FATAL|CRITICAL|CRIT|SEVERE|PANIC|ALERT|EMERG"
ERROR_LEVELS = {"ERROR", "ERR", "FATAL", "CRITICAL", "CRIT", "SEVERE", "PANIC", "ALERT", "EMERG"}

LOG_PATTERNS = [
    # 2026-12-01 10:00:00,123 ERROR [billing.worker] message   /   [2026-...] [ERROR] logger: msg
    re.compile(
        rf"^\[?(?P<ts>{_TS})\]?\s*(?:[-|:]\s*)?\[?(?P<level>{_LEVELS})\]?\s*(?:[-|:]\s*)?"
        rf"(?:\[(?P<logger_br>[A-Za-z_][\w.\-/]*)\]\s*(?:[-|:]\s+)?|(?P<logger>[A-Za-z_][\w.\-/]*)\s*(?P<sep>[-|:])\s+)?(?P<msg>.*)$",
        re.IGNORECASE,
    ),
    # ERROR:root:message   (logging.basicConfig default)
    re.compile(rf"^(?P<level>{_LEVELS}):(?P<logger>[\w.\-]+):(?P<msg>.*)$"),
    # [ERROR] message   /   FATAL: message
    re.compile(rf"^\[(?P<level>{_LEVELS})\]\s*(?P<msg>.*)$"),
    re.compile(rf"^(?P<level>ERROR|FATAL|CRITICAL|PANIC):\s+(?P<msg>.*)$"),
]
LOGFMT_LEVEL = re.compile(rf"\blevel=\"?(?P<level>{_LEVELS})\"?(?=\s|$)", re.IGNORECASE)
LOGFMT_KV = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')
_EXC_NAME_RE = re.compile(r"^(?:[a-z_]\w*\.)*[A-Z]\w*(?:Error|Exception|Timeout|Exit|Failure|Fault|Interrupt)$")
INLINE_EXC = re.compile(
    r"\b(?P<type>(?:[a-z_]\w*\.)*[A-Z]\w*(?:Error|Exception|Timeout|Exit|Failure|Fault|Interrupt))\b(?::\s*(?P<msg>.*))?"
)
TOOL_ERR = re.compile(r"^(?P<type>(?:[a-z_]\w*\.)*[A-Z]\w*(?:Error|Exception|Timeout|Exit|Interrupt))\s*:?\s*(?P<msg>.*)$", re.S)
_FRAC_SEC_RE = re.compile(r"(\d{2}:\d{2}:\d{2})\.(\d+)")


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------
def parse_timestamp(value: Any) -> float | None:
    """Parse epoch seconds/millis or an ISO-8601-ish string. Naive times are taken as UTC."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if not math.isfinite(v):
            return None
        if abs(v) > 1e17:
            return v / 1e9
        if abs(v) > 1e14:
            return v / 1e6
        return v / 1000.0 if abs(v) > 1e11 else v
    s = str(value).strip()
    if not s:
        return None
    try:
        return parse_timestamp(float(s))
    except ValueError:
        pass
    s = s.replace(",", ".").replace(" ", "T", 1)
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    m = re.match(r"^(.*[+-]\d{2})(\d{2})$", s)
    if m and "T" in s and re.search(r"[+-]\d{4}$", s):
        s = f"{m.group(1)}:{m.group(2)}"
    # Python 3.10 datetime.fromisoformat only accepts 3 or 6 fractional-second digits.
    s = _FRAC_SEC_RE.sub(lambda fm: f"{fm.group(1)}.{fm.group(2)[:6].ljust(6, '0')}", s, count=1)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        ts = dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    return ts if math.isfinite(ts) else None


def _get(d: Any, dotted: str) -> Any:
    cur = d
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _first(d: dict[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        v = _get(d, k)
        if v not in (None, ""):
            return v
    return None


def split_exception_line(line: str) -> tuple[str, str]:
    m = EXC_LINE.match(line.strip())
    if not m:
        return "UnknownError", line.strip()
    return m.group("type"), (m.group("msg") or "").strip()


# --------------------------------------------------------------------------------------
# tracebacks
# --------------------------------------------------------------------------------------
def _is_log_line(line: str) -> bool:
    return _match_log(line) is not None


def _parse_one_traceback(lines: list[str], i: int) -> tuple[ExceptionInfo, int]:
    """Parse one ``Traceback (most recent call last):`` block starting at ``lines[i]``.

    Returns the exception and the index of the first line after its message.
    """
    m = TB_START.match(lines[i])
    indent = m.group("indent") if m else ""
    i += 1
    frames: list[Frame] = []
    n = len(lines)
    while i < n:
        line = lines[i]
        fm = FRAME_RE.match(line)
        if fm and line.startswith(indent + " "):
            func = fm.group("func") or "<module>"
            frame = Frame(filename=fm.group("file"), lineno=int(fm.group("line")), function=func.strip())
            i += 1
            # optional source line(s) + caret markers
            while i < n:
                nxt = lines[i]
                if FRAME_RE.match(nxt) or not nxt.startswith(indent + "  ") or not nxt.strip():
                    break
                if CARET_LINE.match(nxt) or REPEAT_LINE.match(nxt):
                    i += 1
                    continue
                if frame.line is None:
                    frame.line = nxt.strip()
                i += 1
            frames.append(frame)
            continue
        if line.startswith(indent + " ") and line.strip() and not FRAME_RE.match(line):
            # caret lines, "[Previous line repeated ...]", exception-group art
            i += 1
            continue
        break
    if i >= n or not lines[i].strip() or _is_log_line(lines[i]) or TB_START.match(lines[i]):
        return ExceptionInfo("UnknownError", "truncated traceback", frames), i
    exc_line = lines[i][len(indent):] if lines[i].startswith(indent) else lines[i]
    exc_type, msg = split_exception_line(exc_line)
    i += 1
    extra: list[str] = []
    while i < n and len(extra) < 40:
        line = lines[i]
        s = line.strip()
        if not s or TB_START.match(line) or s in (CAUSE_MARK, CONTEXT_MARK) or _is_log_line(line):
            break
        if indent and not line.startswith(indent):
            break
        extra.append(s)
        i += 1
    if extra:
        msg = "\n".join([msg, *extra]) if msg else "\n".join(extra)
    return ExceptionInfo(exc_type, msg, frames), i


def parse_traceback_block(lines: list[str], i: int) -> tuple[list[ExceptionInfo], int]:
    """Parse a (possibly chained) traceback. Returns exceptions oldest-first and the end index."""
    chain: list[ExceptionInfo] = []
    n = len(lines)
    while True:
        exc, i = _parse_one_traceback(lines, i)
        chain.append(exc)
        j = i
        while j < n and not lines[j].strip():
            j += 1
        if j < n and lines[j].strip() in (CAUSE_MARK, CONTEXT_MARK):
            relation = "cause" if lines[j].strip() == CAUSE_MARK else "context"
            k = j + 1
            while k < n and not lines[k].strip():
                k += 1
            if k < n and TB_START.match(lines[k]):
                exc.relation = relation
                i = k
                continue
        return chain, i


def parse_traceback_text(text: str) -> list[ExceptionInfo] | None:
    """Parse the first traceback in ``text``; returns the chain oldest-first or None."""
    lines = text.lstrip("\ufeff").splitlines()
    for idx, line in enumerate(lines):
        if TB_START.match(line):
            chain, _ = parse_traceback_block(lines, idx)
            return chain
    return None


def _event_from_chain(chain: list[ExceptionInfo], **kw: Any) -> ErrorEvent:
    return ErrorEvent(exception=chain[-1], chain=chain[:-1], **kw)


# --------------------------------------------------------------------------------------
# log / text files
# --------------------------------------------------------------------------------------
def _match_log(line: str) -> dict[str, Any] | None:
    for p in LOG_PATTERNS:
        m = p.match(line)
        if m:
            d = m.groupdict()
            logger = d.get("logger_br") or d.get("logger")
            msg = (d.get("msg") or "").strip()
            # Do not misclassify an inline exception type (e.g. "ERROR ValueError: bad") as a logger.
            if d.get("logger") and d.get("sep") == ":" and _EXC_NAME_RE.match(d["logger"]):
                msg = f"{d['logger']}: {msg}" if msg else d["logger"]
                logger = None
            return {
                "ts": d.get("ts"),
                "level": (d.get("level") or "").upper(),
                "logger": logger,
                "msg": msg,
            }
    lm = LOGFMT_LEVEL.search(line)
    if lm and "=" in line:
        kv = {k: (v[1:-1] if len(v) >= 2 and v[0] == '"' and v[-1] == '"' else v) for k, v in LOGFMT_KV.findall(line)}
        return {
            "ts": kv.get("ts") or kv.get("time"),
            "level": lm.group("level").upper(),
            "logger": kv.get("logger") or kv.get("component"),
            "msg": kv.get("msg") or kv.get("message") or line,
            "fields": kv,
        }
    return None


def _event_from_log(entry: dict[str, Any], source: str, location: str) -> ErrorEvent:
    msg = entry["msg"]
    m = INLINE_EXC.search(msg)
    if m:
        exc_type = m.group("type")
        emsg = (m.group("msg") or "").strip() or msg
    else:
        exc_type, emsg = "LogError", msg
    ctx: dict[str, Any] = {"level": entry["level"], "log_message": msg, "format": "log"}
    if entry.get("logger"):
        ctx["logger"] = entry["logger"]
    if entry.get("fields"):
        ctx["fields"] = entry["fields"]
    return ErrorEvent(
        exception=ExceptionInfo(exc_type, emsg),
        ts=parse_timestamp(entry.get("ts")),
        source=source,
        location=location,
        context=ctx,
        raw=msg,
    )


def parse_text(text: str, source: str = "text", filename: str = "<text>") -> list[ErrorEvent]:
    """Parse free text: log lines (ERROR/FATAL/CRITICAL) and embedded tracebacks."""
    lines = text.lstrip("\ufeff").splitlines()
    events: list[ErrorEvent] = []
    pending: tuple[dict[str, Any], int] | None = None  # last error log line not yet emitted
    last_ts: float | None = None
    i, n = 0, len(lines)

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            entry, lineno = pending
            ev = _event_from_log(entry, source, f"{filename}:{lineno}")
            if ev.ts is None:
                ev.ts = last_ts
            events.append(ev)
            pending = None

    while i < n:
        line = lines[i]
        if TB_START.match(line):
            start = i
            chain, i = parse_traceback_block(lines, i)
            ctx: dict[str, Any] = {"format": "traceback"}
            ts = last_ts
            if pending is not None:
                entry, _ = pending
                ctx.update({"level": entry["level"], "log_message": entry["msg"], "format": "log"})
                if entry.get("logger"):
                    ctx["logger"] = entry["logger"]
                ts = parse_timestamp(entry.get("ts")) or ts
                pending = None
            events.append(
                _event_from_chain(
                    chain,
                    ts=ts,
                    source=source,
                    location=f"{filename}:{start + 1}",
                    context=ctx,
                    raw="\n".join(lines[start:i])[:8000],
                )
            )
            continue
        entry = _match_log(line)
        if entry is not None:
            flush()
            t = parse_timestamp(entry.get("ts"))
            if t is not None:
                last_ts = t
            if entry["level"] in ERROR_LEVELS:
                pending = (entry, i + 1)
        elif line.strip() and pending is not None and not line.startswith((" ", "\t")):
            flush()
        i += 1
    flush()
    return events


# --------------------------------------------------------------------------------------
# JSON error reports
# --------------------------------------------------------------------------------------
_TYPE_KEYS = ["exc_type", "error_type", "exception_type", "errorType", "exception.type", "error.type",
              "exception.values.0.type", "type", "kind"]
_MSG_KEYS = ["message", "msg", "error_message", "errorMessage", "exception.value", "exception.message",
             "error.message", "exception.values.0.value", "value", "detail", "description"]
_TB_KEYS = ["traceback", "stack_trace", "stackTrace", "exc_info", "stack", "stacktrace", "error.stack",
            "exception.traceback"]
_FRAME_KEYS = ["frames", "stacktrace.frames", "exception.stacktrace.frames",
               "exception.values.0.stacktrace.frames", "stacktrace", "stack"]
_TS_KEYS = ["timestamp", "ts", "time", "@timestamp", "created", "datetime", "date"]
_SOURCE_KEYS = ["service", "source", "app", "application", "component", "logger"]
_CONSUMED = {"exc_type", "error_type", "exception_type", "errorType", "type", "kind", "message", "msg",
             "error_message", "errorMessage", "value", "traceback", "stack_trace", "stackTrace", "exc_info",
             "stack", "stacktrace", "frames", "timestamp", "ts", "time", "@timestamp", "created",
             "datetime", "context", "extra", "exception", "error", "repro"}


def _is_irontrace_event(obj: Any) -> bool:
    return isinstance(obj, dict) and "run_id" in obj and "seq" in obj and "type" in obj and "data" in obj


def event_from_report(obj: dict[str, Any], source: str | None = None, location: str = "") -> ErrorEvent | None:
    """Convert one JSON error report into an ErrorEvent (None if it is not an error)."""
    level = str(obj.get("level", obj.get("severity", obj.get("levelname", "")))).upper()
    raw_exc_type = _first(obj, _TYPE_KEYS)
    exc_type: str | None = raw_exc_type if isinstance(raw_exc_type, str) else None
    err = obj.get("error")
    if isinstance(err, str) and not exc_type:
        tm = TOOL_ERR.match(err.strip())
        if tm:
            exc_type = tm.group("type")
    message = _first(obj, _MSG_KEYS)
    if message is None and isinstance(err, str):
        message = err
    tb_raw = _first(obj, _TB_KEYS)
    tb_text: str | None = None
    if isinstance(tb_raw, str):
        tb_text = tb_raw
    elif isinstance(tb_raw, list) and tb_raw and all(isinstance(x, str) for x in tb_raw):
        tb_text = "".join(tb_raw) if any("\n" in x for x in tb_raw) else "\n".join(tb_raw)
    chain: list[ExceptionInfo] | None = None
    if isinstance(tb_text, str) and "Traceback" in tb_text:
        chain = parse_traceback_text(tb_text)
    frames_raw = _first(obj, _FRAME_KEYS)
    if level and level not in ERROR_LEVELS and not exc_type and not chain:
        return None
    if not exc_type and not chain and message is None:
        return None
    if chain:
        final = chain[-1]
        if exc_type and exc_type.lower() not in ("error", "exception"):
            final.exc_type = exc_type
        if message is not None and not final.message:
            final.message = str(message)
    else:
        if not exc_type:
            m = INLINE_EXC.search(str(message))
            exc_type = m.group("type") if m else "ReportedError"
        final = ExceptionInfo(exc_type, "" if message is None else str(message))
        chain = [final]
    if isinstance(frames_raw, list) and frames_raw and not final.frames:
        final.frames = [Frame.from_dict(f) for f in frames_raw if isinstance(f, dict)]
    ctx: dict[str, Any] = {"format": "json"}
    for key in ("context", "extra"):
        if isinstance(obj.get(key), dict):
            ctx.update(obj[key])
    for k, v in obj.items():
        if k not in _CONSUMED and k not in ctx:
            ctx[k] = v
    repro = obj.get("repro")
    if isinstance(repro, dict):
        ctx["repro"] = repro
    elif obj.get("function") and ("args" in obj or "kwargs" in obj):
        ctx["repro"] = {"callable": obj["function"], "args": obj.get("args", []), "kwargs": obj.get("kwargs", {})}
    src = source or _first(obj, _SOURCE_KEYS) or "json"
    return _event_from_chain(
        chain,
        ts=parse_timestamp(_first(obj, _TS_KEYS)),
        source=str(src),
        location=location,
        context=ctx,
        raw=json.dumps(obj, sort_keys=True, default=str)[:8000],
    )


def parse_json_reports(objs: Iterable[Any], source: str | None = None, filename: str = "<json>") -> list[ErrorEvent]:
    out: list[ErrorEvent] = []
    for idx, obj in enumerate(objs):
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("errors"), list) and not _first(obj, _TYPE_KEYS):
            out.extend(parse_json_reports(obj["errors"], source, filename))
            continue
        ev = event_from_report(obj, source, f"{filename}#{idx}")
        if ev is not None:
            out.append(ev)
    return out


# --------------------------------------------------------------------------------------
# IronTrace
# --------------------------------------------------------------------------------------
def parse_irontrace(events: Iterable[dict[str, Any]], source: str | None = None,
                    filename: str = "<trace>") -> list[ErrorEvent]:
    """Extract failures from IronTrace events: ``error`` events and failed ``tool_result``s."""
    src = source or "irontrace"
    calls: dict[tuple[str, str], dict[str, Any]] = {}
    run_meta: dict[str, dict[str, Any]] = {}
    out: list[ErrorEvent] = []
    by_call: dict[tuple[str, str], ErrorEvent] = {}
    by_span: dict[tuple[str, str], ErrorEvent] = {}
    errors: list[dict[str, Any]] = []
    run_end: dict[str, dict[str, Any]] = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        raw_data = ev.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        run_id = str(ev.get("run_id", "?"))
        if etype == "run_start":
            run_meta[run_id] = {"goal": data.get("goal"), "agent": data.get("agent")}
        elif etype == "tool_call":
            cid = data.get("call_id")
            if cid is not None:
                raw_args = data.get("args")
                calls[(run_id, str(cid))] = {
                    "tool": data.get("tool"),
                    "args": raw_args if raw_args is not None else {},
                    "span_id": ev.get("span_id"),
                }
        elif etype == "tool_result" and data.get("ok") is False:
            cid = data.get("call_id")
            call = calls.get((run_id, str(cid)), {}) if cid is not None else {}
            err_text = data.get("error") or (data.get("output") if isinstance(data.get("output"), str) else "")
            err_text = str(err_text or "tool call failed")
            tm = TOOL_ERR.match(err_text.strip())
            if tm:
                exc_type, msg = tm.group("type"), tm.group("msg").strip() or err_text
            else:
                exc_type, msg = "ToolError", err_text
            ctx = {"format": "irontrace", "run_id": run_id, "seq": ev.get("seq"), "tool": call.get("tool"),
                   "args": call.get("args", {}), "call_id": cid, "latency_ms": data.get("latency_ms"),
                   **{k: v for k, v in run_meta.get(run_id, {}).items() if v is not None}}
            if isinstance(data.get("output"), (dict, list)):
                ctx["output"] = data.get("output")
            chain = parse_traceback_text(err_text) if "Traceback" in err_text else None
            if chain:
                e = _event_from_chain(chain, ts=parse_timestamp(ev.get("ts")), source=src,
                                      location=f"{filename}:{ev.get('seq')}", context=ctx, raw=err_text[:8000])
            else:
                e = ErrorEvent(ExceptionInfo(exc_type, msg), ts=parse_timestamp(ev.get("ts")), source=src,
                               location=f"{filename}:{ev.get('seq')}", context=ctx, raw=err_text[:8000])
            out.append(e)
            if cid is not None:
                by_call[(run_id, str(cid))] = e
            span = ev.get("span_id") or call.get("span_id")
            if span:
                by_span[(run_id, str(span))] = e
        elif etype == "error":
            errors.append(ev)
        elif etype == "run_end":
            run_end[run_id] = ev

    for ev in errors:
        raw_data = ev.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        run_id = str(ev.get("run_id", "?"))
        ectx = data.get("context") if isinstance(data.get("context"), dict) else {}
        kind = str(data.get("kind") or "Error")
        message = str(data.get("message", ""))
        tb = data.get("traceback")
        chain = parse_traceback_text(tb) if isinstance(tb, str) else None
        # merge with an existing tool failure for the same call/span/message
        target = None
        if ectx.get("call_id") is not None:
            target = by_call.get((run_id, str(ectx["call_id"])))
        if target is None and ev.get("span_id"):
            target = by_span.get((run_id, str(ev["span_id"])))
        if target is None:
            for o in out:
                if o.context.get("run_id") == run_id and o.context.get("tool") and (
                    o.message == message or message.endswith(o.message) or o.message.endswith(message)
                ) and message:
                    target = o
                    break
        if target is not None:
            if chain and not target.frames:
                target.exception = chain[-1]
                target.chain = chain[:-1]
            target.context.setdefault("kind", kind)
            for k, v in ectx.items():
                target.context.setdefault(k, v)
            continue
        ctx = {"format": "irontrace", "run_id": run_id, "seq": ev.get("seq"), "kind": kind, **ectx,
               **{k: v for k, v in run_meta.get(run_id, {}).items() if v is not None}}
        call = calls.get((run_id, str(ectx["call_id"]))) if ectx.get("call_id") is not None else None
        if call:
            ctx.setdefault("tool", call.get("tool"))
            ctx.setdefault("args", call.get("args", {}))
        if chain:
            final = chain[-1]
            if not final.message:
                final.message = message
            e = _event_from_chain(chain, ts=parse_timestamp(ev.get("ts")), source=src,
                                  location=f"{filename}:{ev.get('seq')}", context=ctx, raw=str(tb)[:8000])
        else:
            tm = TOOL_ERR.match(message.strip())
            exc_type = kind if re.match(r"^[A-Za-z_][\w.]*$", kind) else "Error"
            if tm and kind.lower() in ("error", "exception", "tool_error", "toolerror"):
                exc_type, message = tm.group("type"), tm.group("msg").strip() or message
            e = ErrorEvent(ExceptionInfo(exc_type, message), ts=parse_timestamp(ev.get("ts")), source=src,
                           location=f"{filename}:{ev.get('seq')}", context=ctx, raw=json.dumps(data, default=str)[:8000])
        out.append(e)

    for run_id, ev in run_end.items():
        raw_data = ev.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        if data.get("status") == "failure" and not any(o.context.get("run_id") == run_id for o in out):
            summary = data.get("summary") or json.dumps(data.get("outcome"), default=str)
            out.append(ErrorEvent(
                ExceptionInfo("RunFailure", str(summary)),
                ts=parse_timestamp(ev.get("ts")), source=src, location=f"{filename}:{ev.get('seq')}",
                context={"format": "irontrace", "run_id": run_id, "outcome": data.get("outcome"),
                         **{k: v for k, v in run_meta.get(run_id, {}).items() if v is not None}},
            ))
    out.sort(key=lambda e: (e.ts if e.ts is not None else 0.0))
    return out


# --------------------------------------------------------------------------------------
# format detection / entry points
# --------------------------------------------------------------------------------------
def _try_jsonl(text: str, tolerant: bool = False) -> list[Any] | None:
    objs: list[Any] = []
    non_empty = 0
    bad_non_json = 0
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        non_empty += 1
        try:
            objs.append(json.loads(s))
        except json.JSONDecodeError:
            if not tolerant:
                return None
            if not s.startswith(("{", "[")):
                bad_non_json += 1
    if tolerant and (not objs or bad_non_json > 0 and len(objs) <= bad_non_json):
        return None
    return objs


def detect_format(text: str) -> str:
    s = text.lstrip("\ufeff").lstrip()
    if s.startswith("{") or s.startswith("["):
        try:
            obj = json.loads(s)
            if _is_irontrace_event(obj):
                return "irontrace"
            if isinstance(obj, list) and obj and all(_is_irontrace_event(o) for o in obj):
                return "irontrace"
            return "json"
        except json.JSONDecodeError:
            objs = _try_jsonl(s)
            if objs is None:
                # Tolerate a truncated/malformed line in JSONL (e.g. crashed agent trace).
                cand = _try_jsonl(s, tolerant=True)
                if cand and sum(isinstance(o, dict) for o in cand) >= 1:
                    objs = cand
            if objs is not None:
                if objs and sum(_is_irontrace_event(o) for o in objs) >= max(1, len(objs) // 2):
                    return "irontrace"
                return "json"
    return "text"


def parse_string(text: str, fmt: str = "auto", source: str | None = None, filename: str = "<text>",
                 annotate_events: bool = True) -> list[ErrorEvent]:
    """Parse a string in the given (or detected) format into annotated ErrorEvents."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}; expected one of {FORMATS}")
    text = text.lstrip("\ufeff")
    if fmt == "auto":
        fmt = detect_format(text)
    if fmt in ("text", "log", "traceback"):
        events = parse_text(text, source or Path(filename).name, filename)
    else:
        s = text.strip()
        if not s:
            objs: list[Any] = []
        else:
            try:
                obj = json.loads(s)
                objs = obj if isinstance(obj, list) else [obj]
            except json.JSONDecodeError:
                objs = _try_jsonl(s, tolerant=True) or []
        if fmt == "irontrace":
            events = parse_irontrace([o for o in objs if isinstance(o, dict)], source, filename)
        else:
            events = parse_json_reports(objs, source, filename)
    if annotate_events:
        for e in events:
            annotate(e)
    return events


def iter_jsonl_file(path: str | Path, *, tolerant: bool = True) -> Iterator[Any]:
    """Stream JSON objects line by line from a JSONL file (UTF-8 BOM and truncated-tail safe)."""
    p = Path(path)
    with p.open("r", encoding="utf-8-sig", errors="replace") as fh:
        for raw in fh:
            s = raw.strip()
            if not s:
                continue
            try:
                yield json.loads(s)
            except json.JSONDecodeError:
                if not tolerant:
                    raise


def _sniff_file_format(path: Path, max_lines: int = 64, max_chars: int = 65536) -> tuple[str, bool]:
    """Inspect only the head of ``path`` to detect format and whether line-by-line JSONL streaming applies."""
    sample_lines: list[str] = []
    chars = 0
    with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
        for raw in fh:
            s = raw.strip()
            if not s:
                continue
            sample_lines.append(s)
            chars += len(raw)
            if len(sample_lines) >= max_lines or chars >= max_chars:
                break
    if not sample_lines:
        return "text", False
    first = sample_lines[0]
    if not (first.startswith("{") or first.startswith("[")):
        return "text", False
    # Check whether the first line is a complete JSON object (JSONL) vs multi-line JSON document / array.
    try:
        first_obj = json.loads(first)
    except json.JSONDecodeError:
        return "maybe_json", False
    if isinstance(first_obj, list):
        if len(sample_lines) == 1:
            if first_obj and all(_is_irontrace_event(o) for o in first_obj):
                return "irontrace", False
            return "json", False
        # Multi-line file whose lines are JSON arrays is unusual; fall back to full parser.
        return "maybe_json", False
    if not isinstance(first_obj, dict):
        return "maybe_json", False
    sample_objs: list[Any] = [first_obj]
    bad_non_json = 0
    for s in sample_lines[1:]:
        try:
            sample_objs.append(json.loads(s))
        except json.JSONDecodeError:
            if not s.startswith(("{", "[")):
                bad_non_json += 1
    if bad_non_json > 0 and len(sample_objs) <= bad_non_json:
        return "text", False
    irontrace_hits = sum(1 for o in sample_objs if _is_irontrace_event(o))
    if irontrace_hits >= max(1, len(sample_objs) // 2):
        return "irontrace", True
    return "json", True


def _iter_json_reports(objs: Iterable[Any], source: str | None = None, filename: str = "<json>") -> Iterator[ErrorEvent]:
    for idx, obj in enumerate(objs):
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("errors"), list) and not _first(obj, _TYPE_KEYS):
            yield from _iter_json_reports(obj["errors"], source, filename)
            continue
        ev = event_from_report(obj, source, f"{filename}#{idx}")
        if ev is not None:
            yield ev


def iter_parse_file(path: str | Path, fmt: str = "auto", source: str | None = None,
                    annotate_events: bool = True) -> Iterator[ErrorEvent]:
    """Stream ErrorEvents from a file, using O(1)-per-line streaming for JSONL / IronTrace files."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}; expected one of {FORMATS}")
    p = Path(path)
    filename = str(p)
    effective_fmt = fmt
    is_jsonl = False
    if fmt in ("auto", "json", "irontrace"):
        sniffed, is_jsonl = _sniff_file_format(p)
        if fmt == "auto":
            if sniffed == "maybe_json":
                is_jsonl = False
            else:
                effective_fmt = sniffed
        elif not is_jsonl and sniffed in ("json", "irontrace"):
            # Explicit json/irontrace on single-document JSON; handle below.
            pass
    if is_jsonl and effective_fmt == "json":
        for ev in _iter_json_reports(iter_jsonl_file(p, tolerant=True), source, filename):
            if annotate_events:
                annotate(ev)
            yield ev
        return
    if is_jsonl and effective_fmt == "irontrace":
        dicts = (o for o in iter_jsonl_file(p, tolerant=True) if isinstance(o, dict))
        for ev in parse_irontrace(dicts, source, filename):
            if annotate_events:
                annotate(ev)
            yield ev
        return
    text = p.read_text(encoding="utf-8", errors="replace")
    yield from parse_string(text, fmt=fmt, source=source, filename=filename, annotate_events=annotate_events)


def parse_file(path: str | Path, fmt: str = "auto", source: str | None = None) -> list[ErrorEvent]:
    return list(iter_parse_file(path, fmt=fmt, source=source))


def iter_paths(paths: Iterable[str | Path]) -> Iterator[Path]:
    """Expand directories (recursively) into files with known extensions."""
    exts = {".log", ".txt", ".json", ".jsonl", ".ndjson", ".out", ".err", ".trace"}
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in exts:
                    yield child
        elif p.exists():
            yield p
        else:
            raise FileNotFoundError(f"no such file or directory: {p}")
