"""Zero-code trace importers converting external LLM & agent logs into IronTrace v1.

Supported formats:
  * ``otel``        — OpenTelemetry GenAI JSON (OTLP ``resourceSpans`` or flat span lists)
  * ``openai``      — OpenAI Chat Completions & Responses API transcripts / logs
  * ``anthropic``   — Anthropic Messages API logs (``text``, ``thinking``, ``tool_use``, ``tool_result``)
  * ``gemini``      — Gemini ``generateContent`` logs (``candidates``/``contents``, ``functionCall``/``functionResponse``)
  * ``claude-code`` — Claude Code & Codex JSONL session transcripts
  * ``langgraph``   — LangGraph / LangSmith run trees and step exports
  * ``auto``        — automatic format detection across all six formats

Every imported run is redacted by default (pass ``redactor=Redactor.disabled()`` to turn
redaction off) and is constructed to pass :func:`flight_recorder.validate.validate_file`
with zero errors and zero warnings.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from .redact import Redactor
from .trace import FORMAT_VERSION, RUN_STATUSES, Event, Run, TraceError, dump_run, estimate_tokens, to_jsonable

IMPORT_FORMATS: tuple[str, ...] = (
    "auto",
    "otel",
    "openai",
    "anthropic",
    "gemini",
    "claude-code",
    "langgraph",
)

_DEFAULT_EPOCH = 1766600000.0


class TraceImportError(TraceError):
    """Raised when an external log cannot be detected or imported into IronTrace."""


# --------------------------------------------------------------------------- helpers


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _nonneg_int(value: Any, default: int) -> int:
    if _is_int(value) and value >= 0:
        return int(value)
    if isinstance(value, str):
        try:
            iv = int(value.strip())
            if iv >= 0:
                return iv
        except ValueError:
            pass
    return max(0, int(default))


def _nonneg_float(value: Any, default: float = 0.0) -> float:
    if _is_num(value):
        return max(0.0, round(float(value), 3))
    if isinstance(value, str):
        try:
            fv = float(value.strip())
            if math.isfinite(fv):
                return max(0.0, round(fv, 3))
        except ValueError:
            pass
    return max(0.0, round(float(default), 3))


_ISO_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|z|[+-]\d{2}:?\d{2}|[+-]\d{2})?$"
)


def _normalize_iso_ts(s: str) -> str:
    """Normalize ISO-8601 strings for strict Python 3.10 ``datetime.fromisoformat`` compatibility."""
    m = _ISO_RE.match(s)
    if not m:
        return s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    date_part, time_part, frac, tz = m.groups()
    frac_part = "." + frac[:6].ljust(6, "0") if frac else ""
    if not tz:
        tz_part = ""
    elif tz in ("Z", "z"):
        tz_part = "+00:00"
    elif len(tz) == 3:
        tz_part = f"{tz}:00"
    elif len(tz) == 5:
        tz_part = f"{tz[:3]}:{tz[3:]}"
    else:
        tz_part = tz
    return f"{date_part}T{time_part}{frac_part}{tz_part}"


def _parse_ts(value: Any) -> float | None:
    """Parse epoch (s/ms/us/ns, int/float/numeric str) or ISO-8601 timestamp into epoch seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if not math.isfinite(v):
            return None
        return _scale_epoch(v)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            v = float(s)
            if math.isfinite(v):
                return _scale_epoch(v)
        except ValueError:
            pass
        try:
            dt = _dt.datetime.fromisoformat(_normalize_iso_ts(s))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_dt.timezone.utc)
            return round(dt.timestamp(), 6)
        except ValueError:
            return None
    return None


def _scale_epoch(v: float) -> float:
    av = abs(v)
    if av >= 1e15:
        return round(v / 1e9, 6)
    if av >= 1e12:
        return round(v / 1e6, 6)
    if av >= 1e10:
        return round(v / 1e3, 6)
    return round(v, 6)


def _parse_args_dict(raw: Any) -> dict[str, Any]:
    """Coerce tool arguments (dict, JSON string, or arbitrary value) into a dict."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}
        try:
            parsed = json.loads(s)
            if isinstance(parsed, dict):
                return parsed
            return {"value": parsed}
        except json.JSONDecodeError:
            return {"raw": raw}
    return {"value": raw}


def _text_of(value: Any) -> str:
    """Flatten string, content block list, or arbitrary value to text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
                elif isinstance(item.get("thinking"), str):
                    continue
                elif item.get("type") in ("tool_use", "function_call"):
                    continue
                elif "output_text" in item and isinstance(item["output_text"], str):
                    parts.append(item["output_text"])
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict):
        for k in ("text", "content", "output_text", "message", "result"):
            if isinstance(value.get(k), str):
                return value[k]
        return json.dumps(to_jsonable(value), ensure_ascii=False)
    return str(value)


def _normalize_prompt(prompt: Any) -> str | list[dict[str, Any]]:
    """Ensure ``llm_call.data.prompt`` is a ``str`` or a list of dicts with ``content``."""
    if prompt is None:
        return ""
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        out: list[dict[str, Any]] = []
        for item in prompt:
            if isinstance(item, dict):
                msg = dict(item)
                if "content" not in msg or msg["content"] is None:
                    msg["content"] = _text_of(msg.get("parts") or msg.get("text") or "")
                elif not isinstance(msg["content"], str):
                    msg["content"] = _text_of(msg["content"])
                msg.setdefault("role", "user")
                out.append(msg)
            elif isinstance(item, str):
                out.append({"role": "user", "content": item})
            else:
                out.append({"role": "user", "content": _text_of(item)})
        return out if out else ""
    if isinstance(prompt, dict):
        if "messages" in prompt and isinstance(prompt["messages"], list):
            return _normalize_prompt(prompt["messages"])
        return json.dumps(to_jsonable(prompt), ensure_ascii=False)
    return str(prompt)


def _short_goal(text: str, fallback: str) -> str:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return fallback
    return cleaned[:200] if len(cleaned) <= 200 else cleaned[:197] + "..."


def _default_run_id(prefix: str, seed_obj: Any) -> str:
    blob = json.dumps(to_jsonable(seed_obj), sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha1(blob.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}-{digest}"


def _parse_input_text(text: str) -> Any:
    """Parse JSON or JSONL text (UTF-8 BOM safe); raises TraceImportError on empty/invalid input."""
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned:
        raise TraceImportError("input is empty")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # Try JSONL
    rows: list[Any] = []
    for line_no, raw_line in enumerate(cleaned.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise TraceImportError(f"invalid JSON on line {line_no}: {exc.msg}") from exc
    if not rows:
        raise TraceImportError("input contains no JSON records")
    return rows


# --------------------------------------------------------------------------- IronTrace builder


class _ImportBuilder:
    """Constructs a strictly valid, redacted IronTrace v1 :class:`Run`."""

    def __init__(
        self,
        *,
        run_id: str,
        redactor: Redactor | None = None,
        base_ts: float | None = None,
    ) -> None:
        self.run_id = str(run_id)
        self.redactor = redactor if redactor is not None else Redactor()
        self.events: list[Event] = []
        self._seq = 0
        self._base_ts = base_ts if (base_ts is not None and math.isfinite(base_ts)) else _DEFAULT_EPOCH
        self._last_ts: float | None = None
        self._call_seq = 0
        self._span_seq = 0
        self._seen_calls: set[str] = set()
        self._call_aliases: dict[str, list[str]] = {}
        self._answered_calls: set[str] = set()
        self._open_calls: dict[str, str] = {}  # actual_call_id -> tool_name
        self._open_by_tool: dict[str, list[str]] = {}
        self._emitted_spans: set[str] = set()
        self._open_spans: list[tuple[str, str, str | None]] = []  # (span_id, name, parent_id)
        self._has_error = False
        self._started = False
        self._ended = False

    def _next_ts(self, ts: float | None = None) -> float:
        if ts is not None and math.isfinite(ts):
            t = round(float(ts), 6)
            if self._last_ts is not None and t < self._last_ts:
                t = self._last_ts
            self._last_ts = t
            return t
        if self._last_ts is None:
            self._last_ts = round(self._base_ts, 6)
        else:
            self._last_ts = round(self._last_ts + 0.001, 6)
        return self._last_ts

    def _emit(
        self,
        etype: str,
        data: dict[str, Any],
        *,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> Event:
        if span_id is not None:
            span_id = str(span_id)
            self._emitted_spans.add(span_id)
        if parent_id is not None:
            pid = str(parent_id)
            parent_id = pid if pid in self._emitted_spans else None
        cleaned = self.redactor.redact(to_jsonable(data))
        ev = Event(
            run_id=self.run_id,
            seq=self._seq,
            ts=self._next_ts(ts),
            type=etype,
            data=cleaned,
            span_id=span_id,
            parent_id=parent_id,
            v=FORMAT_VERSION,
        )
        self._seq += 1
        self.events.append(ev)
        return ev

    def start(
        self,
        *,
        goal: str,
        agent: str,
        inputs: dict[str, Any] | None = None,
        env: dict[str, Any] | None = None,
        ts: float | None = None,
    ) -> None:
        if self._started:
            return
        self._started = True
        data: dict[str, Any] = {
            "goal": str(goal or ""),
            "agent": str(agent or "imported"),
            "inputs": dict(inputs or {}),
        }
        if env:
            data["env"] = dict(env)
        self._emit("run_start", data, ts=ts)

    def new_span_id(self, preferred: str | None = None) -> str:
        if preferred:
            cand = str(preferred)
            if cand not in self._emitted_spans:
                return cand
        self._span_seq += 1
        return f"s{self._span_seq}"

    def span_start(
        self,
        name: str,
        *,
        attrs: dict[str, Any] | None = None,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> str:
        sid = self.new_span_id(span_id)
        data: dict[str, Any] = {"name": str(name or "span")}
        if attrs:
            data["attrs"] = dict(attrs)
        self._emit("span_start", data, span_id=sid, parent_id=parent_id, ts=ts)
        self._open_spans.append((sid, data["name"], parent_id))
        return sid

    def span_end(
        self,
        span_id: str,
        name: str,
        *,
        ok: bool = True,
        duration_ms: float = 0.0,
        error: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        self._open_spans = [item for item in self._open_spans if item[0] != span_id]
        data: dict[str, Any] = {
            "name": str(name or "span"),
            "ok": bool(ok),
            "duration_ms": _nonneg_float(duration_ms),
        }
        if error:
            data["error"] = str(error)
        self._emit("span_end", data, span_id=span_id, parent_id=parent_id, ts=ts)

    def llm_call(
        self,
        *,
        model: str,
        prompt: Any,
        response: str,
        tokens_in: Any = None,
        tokens_out: Any = None,
        latency_ms: Any = 0.0,
        temperature: Any = None,
        call_site: str | None = None,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        norm_prompt = _normalize_prompt(prompt)
        resp_str = str(response or "")
        tin = _nonneg_int(tokens_in, estimate_tokens(norm_prompt))
        tout = _nonneg_int(tokens_out, estimate_tokens(resp_str))
        data: dict[str, Any] = {
            "model": str(model or "unknown"),
            "prompt": norm_prompt,
            "response": resp_str,
            "tokens_in": tin,
            "tokens_out": tout,
            "latency_ms": _nonneg_float(latency_ms),
        }
        if _is_num(temperature):
            data["temperature"] = float(temperature)
        if call_site:
            data["call_site"] = str(call_site)
        self._emit("llm_call", data, span_id=span_id, parent_id=parent_id, ts=ts)

    def tool_call(
        self,
        *,
        tool: str,
        args: Any,
        call_id: str | None = None,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> str:
        raw_id = str(call_id).strip() if call_id is not None and str(call_id).strip() else ""
        if not raw_id:
            self._call_seq += 1
            actual = f"c{self._call_seq}"
        else:
            actual = raw_id
            if actual in self._seen_calls:
                n = 2
                while f"{raw_id}_{n}" in self._seen_calls:
                    n += 1
                actual = f"{raw_id}_{n}"
            self._call_aliases.setdefault(raw_id, []).append(actual)
        self._seen_calls.add(actual)
        tname = str(tool or "tool")
        self._open_calls[actual] = tname
        self._open_by_tool.setdefault(tname, []).append(actual)
        self._emit(
            "tool_call",
            {"tool": tname, "args": _parse_args_dict(args), "call_id": actual},
            span_id=span_id,
            parent_id=parent_id,
            ts=ts,
        )
        return actual

    def tool_result(
        self,
        *,
        call_id: str | None = None,
        tool: str | None = None,
        ok: bool = True,
        output: Any = None,
        error: str | None = None,
        latency_ms: Any = 0.0,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        actual: str | None = None
        if call_id is not None and str(call_id).strip():
            cid_s = str(call_id).strip()
            if cid_s in self._open_calls:
                actual = cid_s
            else:
                for cand in self._call_aliases.get(cid_s, ()):
                    if cand in self._open_calls:
                        actual = cand
                        break
        if actual is None and tool:
            queue = self._open_by_tool.get(str(tool))
            if queue:
                actual = queue[0]
        if actual is None:
            # Source log had an orphan tool result: synthesize matching tool_call so IronTrace stays valid.
            actual = self.tool_call(
                tool=tool or "unknown_tool",
                args={},
                call_id=call_id,
                span_id=span_id,
                parent_id=parent_id,
                ts=ts,
            )
        tname = self._open_calls.pop(actual, tool or "")
        if tname and tname in self._open_by_tool:
            self._open_by_tool[tname] = [c for c in self._open_by_tool[tname] if c != actual]
        self._answered_calls.add(actual)
        if call_id is not None and str(call_id).strip():
            self._answered_calls.add(str(call_id).strip())

        ok_bool = bool(ok)
        data: dict[str, Any] = {
            "call_id": actual,
            "ok": ok_bool,
            "output": None if (not ok_bool and output is None) else output,
            "latency_ms": _nonneg_float(latency_ms),
        }
        if not ok_bool:
            data["error"] = str(error or "tool call failed")
        elif error:
            data["error"] = str(error)
        self._emit("tool_result", data, span_id=span_id, parent_id=parent_id, ts=ts)

    def is_answered(self, call_id: str | None) -> bool:
        """Return True if *call_id* was already answered and has no currently open call."""
        if call_id is None:
            return False
        cid_s = str(call_id).strip()
        if not cid_s or cid_s in self._open_calls:
            return False
        for cand in self._call_aliases.get(cid_s, ()):
            if cand in self._open_calls:
                return False
        return cid_s in self._answered_calls

    def decision(
        self,
        thought: str,
        *,
        options: list[str] | None = None,
        chosen: str | None = None,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        data: dict[str, Any] = {"thought": str(thought or "")}
        if options is not None:
            data["options"] = [str(o) for o in options]
        if chosen is not None:
            data["chosen"] = str(chosen)
        self._emit("decision", data, span_id=span_id, parent_id=parent_id, ts=ts)

    def state_change(
        self,
        key: str,
        before: Any,
        after: Any,
        *,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        self._emit(
            "state_change",
            {"key": str(key), "before": before, "after": after},
            span_id=span_id,
            parent_id=parent_id,
            ts=ts,
        )

    def observation(
        self,
        source: str,
        content: Any,
        *,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        self._emit(
            "observation",
            {"source": str(source), "content": content},
            span_id=span_id,
            parent_id=parent_id,
            ts=ts,
        )

    def error(
        self,
        kind: str,
        message: str,
        *,
        traceback: str | None = None,
        context: dict[str, Any] | None = None,
        span_id: str | None = None,
        parent_id: str | None = None,
        ts: float | None = None,
    ) -> None:
        self._has_error = True
        data: dict[str, Any] = {"kind": str(kind or "Error"), "message": str(message or "unknown error")}
        if traceback:
            data["traceback"] = str(traceback)
        if context:
            data["context"] = dict(context)
        self._emit("error", data, span_id=span_id, parent_id=parent_id, ts=ts)

    def finish(
        self,
        *,
        status: str | None = None,
        outcome: Any = None,
        summary: str | None = None,
        ts: float | None = None,
    ) -> Run:
        if self._ended:
            return Run(events=list(self.events), truncated=False)
        if not self._started:
            self.start(goal="", agent="imported", inputs={})
        # Close any unanswered tool calls so validate_file has 0 warnings
        for cid in list(self._open_calls):
            self.tool_result(
                call_id=cid,
                ok=False,
                output=None,
                error="no tool result recorded in source log",
                latency_ms=0.0,
            )
        # Close any unclosed spans in reverse order
        for sid, name, pid in reversed(list(self._open_spans)):
            self.span_end(sid, name, ok=not self._has_error, duration_ms=0.0, parent_id=pid)
        final_status = status if status in RUN_STATUSES else ("failure" if self._has_error else "success")
        data: dict[str, Any] = {"status": final_status, "outcome": outcome}
        if summary:
            data["summary"] = str(summary)
        self._emit("run_end", data, ts=ts)
        self._ended = True
        return Run(events=list(self.events), truncated=False)


# --------------------------------------------------------------------------- 1. OpenTelemetry GenAI


def _otel_attr_value(val: Any) -> Any:
    if not isinstance(val, dict):
        return val
    if "stringValue" in val:
        return val["stringValue"]
    if "intValue" in val:
        try:
            return int(val["intValue"])
        except (TypeError, ValueError):
            return val["intValue"]
    if "doubleValue" in val:
        try:
            return float(val["doubleValue"])
        except (TypeError, ValueError):
            return val["doubleValue"]
    if "boolValue" in val:
        return bool(val["boolValue"])
    if "arrayValue" in val and isinstance(val["arrayValue"], dict):
        return [_otel_attr_value(v) for v in val["arrayValue"].get("values", [])]
    if "kvlistValue" in val and isinstance(val["kvlistValue"], dict):
        return {
            str(item.get("key", "")): _otel_attr_value(item.get("value"))
            for item in val["kvlistValue"].get("values", [])
            if isinstance(item, dict)
        }
    return val


def _otel_attrs(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return {str(k): _otel_attr_value(v) for k, v in raw.items()}
    if isinstance(raw, list):
        out: dict[str, Any] = {}
        for item in raw:
            if isinstance(item, dict) and "key" in item:
                out[str(item["key"])] = _otel_attr_value(item.get("value"))
        return out
    return {}


def _extract_otel_spans(data: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    resource_attrs: dict[str, Any] = {}
    spans: list[dict[str, Any]] = []
    if isinstance(data, dict):
        rspans = data.get("resourceSpans") or data.get("resource_spans")
        if isinstance(rspans, list):
            for rs in rspans:
                if not isinstance(rs, dict):
                    continue
                res = rs.get("resource") or {}
                if isinstance(res, dict):
                    resource_attrs.update(_otel_attrs(res.get("attributes")))
                sspans = (
                    rs.get("scopeSpans")
                    or rs.get("scope_spans")
                    or rs.get("instrumentationLibrarySpans")
                    or []
                )
                for ss in sspans:
                    if isinstance(ss, dict) and isinstance(ss.get("spans"), list):
                        for sp in ss["spans"]:
                            if isinstance(sp, dict):
                                spans.append(sp)
            return spans, resource_attrs
        if isinstance(data.get("spans"), list):
            if isinstance(data.get("resource"), dict):
                resource_attrs.update(_otel_attrs(data["resource"].get("attributes")))
            return [sp for sp in data["spans"] if isinstance(sp, dict)], resource_attrs
    if isinstance(data, list):
        return [sp for sp in data if isinstance(sp, dict)], resource_attrs
    return [], resource_attrs


def _otel_is_error(span: dict[str, Any]) -> tuple[bool, str]:
    status = span.get("status")
    if isinstance(status, dict):
        code = status.get("code")
        msg = str(status.get("message") or "")
        if code in (2, "2", "ERROR", "STATUS_CODE_ERROR"):
            return True, msg or "span error"
    return False, ""


def import_otel(
    data: Any,
    *,
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> Run:
    """Import an OpenTelemetry GenAI JSON export (OTLP ``resourceSpans`` or flat spans)."""
    spans, res_attrs = _extract_otel_spans(data)
    if not spans:
        raise TraceImportError("OTel input contains no spans")

    parsed_spans: list[dict[str, Any]] = []
    for idx, sp in enumerate(spans):
        attrs = _otel_attrs(sp.get("attributes"))
        st = _parse_ts(
            sp.get("startTimeUnixNano")
            or sp.get("start_time_unix_nano")
            or sp.get("startTime")
            or sp.get("start_time")
        )
        et = _parse_ts(
            sp.get("endTimeUnixNano")
            or sp.get("end_time_unix_nano")
            or sp.get("endTime")
            or sp.get("end_time")
        )
        dur_ms = (et - st) * 1000.0 if (st is not None and et is not None and et >= st) else 0.0
        parsed_spans.append({
            "idx": idx,
            "raw": sp,
            "name": str(sp.get("name") or f"span_{idx}"),
            "trace_id": str(sp.get("traceId") or sp.get("trace_id") or ""),
            "span_id": str(sp.get("spanId") or sp.get("span_id") or f"otel_s{idx + 1}"),
            "parent_id": str(sp.get("parentSpanId") or sp.get("parent_span_id") or "") or None,
            "start": st,
            "end": et,
            "duration_ms": _nonneg_float(dur_ms),
            "attrs": attrs,
            "events": sp.get("events") if isinstance(sp.get("events"), list) else [],
        })

    parsed_spans.sort(key=lambda s: (s["start"] if s["start"] is not None else float("inf"), s["idx"]))
    first_ts = next((s["start"] for s in parsed_spans if s["start"] is not None), None)
    trace_id = next((s["trace_id"] for s in parsed_spans if s["trace_id"]), None)
    rid = run_id or (f"otel-{trace_id}" if trace_id else _default_run_id("otel", data))

    agent_name = (
        agent
        or str(res_attrs.get("service.name") or "")
        or next((str(s["attrs"].get("gen_ai.agent.name")) for s in parsed_spans if s["attrs"].get("gen_ai.agent.name")), "")
        or "otel-agent"
    )
    inferred_goal = goal
    if not inferred_goal:
        for s in parsed_spans:
            for k in ("gen_ai.agent.goal", "gen_ai.prompt", "input.value"):
                if s["attrs"].get(k):
                    inferred_goal = _short_goal(_text_of(s["attrs"][k]), s["name"])
                    break
            if inferred_goal:
                break
    inferred_goal = inferred_goal or parsed_spans[0]["name"]

    b = _ImportBuilder(run_id=rid, redactor=redactor, base_ts=first_ts)
    env_info: dict[str, Any] = {"imported_from": "otel"}
    if res_attrs:
        env_info["resource"] = res_attrs
    b.start(goal=inferred_goal, agent=agent_name, inputs={}, env=env_info, ts=first_ts)

    # Index children for tree traversal; fall back to flat chronological order for cycles/orphans
    by_id = {s["span_id"]: s for s in parsed_spans}
    children: dict[str, list[dict[str, Any]]] = {}
    roots: list[dict[str, Any]] = []
    for s in parsed_spans:
        pid = s["parent_id"]
        if pid and pid in by_id and pid != s["span_id"]:
            children.setdefault(pid, []).append(s)
        else:
            roots.append(s)

    visited: set[str] = set()
    last_response: Any = None
    any_error = False

    def emit_span(sp: dict[str, Any], parent_sid: str | None) -> None:
        nonlocal last_response, any_error
        sid = sp["span_id"]
        if sid in visited:
            return
        visited.add(sid)
        attrs = sp["attrs"]
        op = str(attrs.get("gen_ai.operation.name") or attrs.get("openinference.span.kind") or "").lower()
        is_err, err_msg = _otel_is_error(sp["raw"])
        if is_err:
            any_error = True

        # Extract span-event prompt/completion/exception messages
        prompt_msgs: list[dict[str, Any]] = []
        completion_parts: list[str] = []
        exc_events: list[dict[str, Any]] = []
        for ev in sp["events"]:
            if not isinstance(ev, dict):
                continue
            ename = str(ev.get("name") or "")
            eattrs = _otel_attrs(ev.get("attributes"))
            if ename == "exception":
                exc_events.append(eattrs)
            elif ename in ("gen_ai.user.message", "gen_ai.system.message", "gen_ai.content.prompt"):
                role = "system" if "system" in ename else "user"
                content = eattrs.get("content") or eattrs.get("gen_ai.prompt") or _text_of(eattrs)
                prompt_msgs.append({"role": role, "content": _text_of(content)})
            elif ename in ("gen_ai.choice", "gen_ai.assistant.message", "gen_ai.content.completion"):
                c = eattrs.get("content") or eattrs.get("message") or eattrs.get("gen_ai.completion")
                if c is not None:
                    completion_parts.append(_text_of(c))

        is_tool = (
            op in ("execute_tool", "tool")
            or "gen_ai.tool.name" in attrs
            or "tool.name" in attrs
        )
        is_llm = (not is_tool) and (
            op in ("chat", "text_completion", "generate_content", "llm", "completion")
            or any(k in attrs for k in ("gen_ai.request.model", "gen_ai.response.model", "gen_ai.usage.input_tokens", "gen_ai.prompt", "llm.model_name"))
        )

        if is_tool:
            tname = str(attrs.get("gen_ai.tool.name") or attrs.get("tool.name") or sp["name"])
            targs = (
                attrs.get("gen_ai.tool.call.arguments")
                if "gen_ai.tool.call.arguments" in attrs
                else attrs.get("gen_ai.tool.arguments", attrs.get("tool.arguments", attrs.get("input.value", {})))
            )
            cid = str(attrs.get("gen_ai.tool.call.id") or attrs.get("tool.call_id") or "") or None
            actual_cid = b.tool_call(tool=tname, args=targs, call_id=cid, span_id=sid, parent_id=parent_sid, ts=sp["start"])
            for child in children.get(sid, []):
                emit_span(child, sid)
            out_val = attrs.get("gen_ai.tool.call.result", attrs.get("tool.output", attrs.get("output.value")))
            if isinstance(out_val, str):
                try:
                    out_val = json.loads(out_val)
                except json.JSONDecodeError:
                    pass
            b.tool_result(
                call_id=actual_cid,
                ok=not is_err and not exc_events,
                output=None if (is_err or exc_events) else out_val,
                error=(
                    str((exc_events[0].get("exception.message") if exc_events else None) or err_msg or "tool error")
                    if (is_err or exc_events)
                    else None
                ),
                latency_ms=sp["duration_ms"],
                span_id=sid,
                parent_id=parent_sid,
                ts=sp["end"],
            )
            for ex in exc_events:
                b.error(
                    str(ex.get("exception.type") or "ToolError"),
                    str(ex.get("exception.message") or err_msg or "exception"),
                    traceback=ex.get("exception.stacktrace"),
                    context={"tool": tname, "call_id": actual_cid},
                    span_id=sid,
                    parent_id=parent_sid,
                    ts=sp["end"],
                )
            if is_err and not exc_events:
                b.error("SpanError", err_msg, context={"tool": tname, "call_id": actual_cid}, span_id=sid, parent_id=parent_sid, ts=sp["end"])
            return

        if is_llm:
            model = str(
                attrs.get("gen_ai.response.model")
                or attrs.get("gen_ai.request.model")
                or attrs.get("llm.model_name")
                or attrs.get("gen_ai.system")
                or sp["name"]
            )
            raw_prompt = (
                attrs.get("gen_ai.input.messages")
                or attrs.get("gen_ai.prompt")
                or attrs.get("llm.prompts")
                or attrs.get("input.value")
                or (prompt_msgs if prompt_msgs else sp["name"])
            )
            if isinstance(raw_prompt, str) and raw_prompt.lstrip().startswith("["):
                try:
                    raw_prompt = json.loads(raw_prompt)
                except json.JSONDecodeError:
                    pass
            raw_resp = (
                attrs.get("gen_ai.output.messages")
                or attrs.get("gen_ai.completion")
                or attrs.get("llm.completions")
                or attrs.get("output.value")
                or ("\n".join(completion_parts) if completion_parts else "")
            )
            resp_text = _text_of(raw_resp)
            last_response = resp_text or last_response
            tin = attrs.get("gen_ai.usage.input_tokens", attrs.get("gen_ai.usage.prompt_tokens", attrs.get("llm.token_count.prompt")))
            tout = attrs.get("gen_ai.usage.output_tokens", attrs.get("gen_ai.usage.completion_tokens", attrs.get("llm.token_count.completion")))
            temp = attrs.get("gen_ai.request.temperature")
            for child in children.get(sid, []):
                emit_span(child, parent_sid)
            b.llm_call(
                model=model,
                prompt=raw_prompt,
                response=resp_text,
                tokens_in=tin,
                tokens_out=tout,
                latency_ms=sp["duration_ms"],
                temperature=temp,
                call_site=op or "otel.llm",
                span_id=sid,
                parent_id=parent_sid,
                ts=sp["end"] or sp["start"],
            )
            for ex in exc_events:
                b.error(
                    str(ex.get("exception.type") or "LLMError"),
                    str(ex.get("exception.message") or err_msg or "exception"),
                    traceback=ex.get("exception.stacktrace"),
                    context={"model": model},
                    span_id=sid,
                    parent_id=parent_sid,
                    ts=sp["end"],
                )
            if is_err and not exc_events:
                b.error("SpanError", err_msg, context={"model": model}, span_id=sid, parent_id=parent_sid, ts=sp["end"])
            return

        # Generic enclosing span
        actual_sid = b.span_start(sp["name"], attrs=attrs or None, span_id=sid, parent_id=parent_sid, ts=sp["start"])
        for child in children.get(sid, []):
            emit_span(child, actual_sid)
        for ex in exc_events:
            b.error(
                str(ex.get("exception.type") or "SpanError"),
                str(ex.get("exception.message") or err_msg or "exception"),
                traceback=ex.get("exception.stacktrace"),
                span_id=actual_sid,
                parent_id=parent_sid,
                ts=sp["end"],
            )
        if is_err and not exc_events:
            b.error("SpanError", err_msg, span_id=actual_sid, parent_id=parent_sid, ts=sp["end"])
        b.span_end(
            actual_sid,
            sp["name"],
            ok=not is_err and not exc_events,
            duration_ms=sp["duration_ms"],
            error=err_msg if is_err else None,
            parent_id=parent_sid,
            ts=sp["end"],
        )

    for root in roots:
        emit_span(root, None)
    for sp in parsed_spans:
        if sp["span_id"] not in visited:
            emit_span(sp, None)

    return b.finish(status="failure" if any_error else None, outcome=last_response)


# --------------------------------------------------------------------------- 2. OpenAI


def _openai_msg_norm(msg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"role": str(msg.get("role") or "user")}
    content = msg.get("content")
    out["content"] = _text_of(content)
    if msg.get("name"):
        out["name"] = str(msg["name"])
    if msg.get("tool_call_id"):
        out["tool_call_id"] = str(msg["tool_call_id"])
    return out


def _openai_tool_calls_from_msg(msg: dict[str, Any]) -> list[tuple[str | None, str, Any]]:
    out: list[tuple[str | None, str, Any]] = []
    tcs = msg.get("tool_calls")
    if isinstance(tcs, list):
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
            name = fn.get("name") or tc.get("name") or "tool"
            args = fn.get("arguments") if "arguments" in fn else fn.get("args", {})
            out.append((tc.get("id") or tc.get("call_id"), str(name), args))
    fc = msg.get("function_call")
    if isinstance(fc, dict) and fc.get("name"):
        out.append((fc.get("id"), str(fc["name"]), fc.get("arguments", {})))
    return out


def import_openai(
    data: Any,
    *,
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> Run:
    """Import OpenAI Chat Completions or Responses API transcripts/logs."""
    if not data:
        raise TraceImportError("OpenAI input is empty")

    # Normalize into a sequence of entries
    records: list[dict[str, Any]] = []
    if isinstance(data, dict):
        if isinstance(data.get("turns"), list):
            records = [r for r in data["turns"] if isinstance(r, dict)]
        elif isinstance(data.get("calls"), list):
            records = [r for r in data["calls"] if isinstance(r, dict)]
        else:
            records = [data]
    elif isinstance(data, list):
        records = [r for r in data if isinstance(r, dict)]
    else:
        raise TraceImportError("OpenAI input must be a JSON object or list")
    if not records:
        raise TraceImportError("OpenAI input contains no records")

    # Check if this is a bare message list [{"role": ...}, ...]
    is_bare_messages = all("role" in r and "choices" not in r and "output" not in r for r in records)
    if is_bare_messages:
        records = [{"messages": records}]

    rid = run_id or (
        str(data.get("id")) if isinstance(data, dict) and data.get("id") else _default_run_id("openai", data)
    )
    first_ts = _parse_ts(records[0].get("created") or records[0].get("created_at") or records[0].get("timestamp"))
    b = _ImportBuilder(run_id=rid, redactor=redactor, base_ts=first_ts)

    # Determine goal & inputs
    first_user = ""
    for rec in records:
        msgs = rec.get("messages") or (rec.get("request") or {}).get("messages") or []
        if isinstance(msgs, list):
            for m in msgs:
                if isinstance(m, dict) and m.get("role") == "user":
                    first_user = _text_of(m.get("content"))
                    break
        if not first_user and "input" in rec:
            first_user = _text_of(rec["input"])
        if first_user:
            break

    default_model = (
        str(data.get("model")) if isinstance(data, dict) and data.get("model") else str(records[0].get("model") or "openai")
    )
    b.start(
        goal=goal or _short_goal(first_user, "OpenAI session"),
        agent=agent or "openai",
        inputs={"prompt": first_user} if first_user else {},
        env={"imported_from": "openai", "model": default_model},
        ts=first_ts,
    )

    last_outcome: Any = None
    history: list[dict[str, Any]] = []
    prev_req_msgs: list[Any] = []
    prev_req_input: list[Any] = []

    def emit_chat_messages(messages: list[dict[str, Any]], model: str, usage: dict[str, Any] | None, latency_ms: Any, ts: float | None) -> None:
        nonlocal last_outcome
        assistant_indices = [i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "assistant"]
        last_a = assistant_indices[-1] if assistant_indices else -1
        for i, m in enumerate(messages):
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "user")
            mts = _parse_ts(m.get("timestamp") or m.get("created")) or ts
            if role in ("system", "developer", "user"):
                history.append(_openai_msg_norm(m))
            elif role == "assistant":
                resp_text = _text_of(m.get("content"))
                if resp_text:
                    last_outcome = resp_text
                m_usage = m.get("usage") if isinstance(m.get("usage"), dict) else (usage if i == last_a else None)
                m_model = str(m.get("model") or model)
                m_lat = m.get("latency_ms", latency_ms if i == last_a else 0.0)
                b.llm_call(
                    model=m_model,
                    prompt=list(history) if history else resp_text,
                    response=resp_text,
                    tokens_in=(m_usage or {}).get("prompt_tokens", (m_usage or {}).get("input_tokens")),
                    tokens_out=(m_usage or {}).get("completion_tokens", (m_usage or {}).get("output_tokens")),
                    latency_ms=m_lat,
                    call_site="openai.chat.completions",
                    ts=mts,
                )
                history.append(_openai_msg_norm(m))
                for cid, tname, targs in _openai_tool_calls_from_msg(m):
                    b.tool_call(tool=tname, args=targs, call_id=cid, ts=mts)
            elif role in ("tool", "function"):
                cid = m.get("tool_call_id") or m.get("call_id")
                tname = m.get("name")
                raw_content = m.get("content")
                parsed_out: Any = raw_content
                if isinstance(raw_content, str):
                    try:
                        parsed_out = json.loads(raw_content)
                    except json.JSONDecodeError:
                        parsed_out = raw_content
                is_err = bool(m.get("is_error")) or (m.get("ok") is False)
                err_txt = str(m.get("error") or (_text_of(raw_content) if is_err else "")) or None
                b.tool_result(
                    call_id=cid,
                    tool=tname,
                    ok=not is_err,
                    output=None if is_err else parsed_out,
                    error=err_txt,
                    latency_ms=m.get("latency_ms", 0.0),
                    ts=mts,
                )
                history.append(_openai_msg_norm(m))

    for rec in records:
        ts = _parse_ts(rec.get("created") or rec.get("created_at") or rec.get("timestamp"))
        req = rec.get("request") if isinstance(rec.get("request"), dict) else None
        resp = rec.get("response") if isinstance(rec.get("response"), dict) else rec
        model = str(resp.get("model") or (req or {}).get("model") or default_model)
        latency_ms = rec.get("latency_ms", resp.get("latency_ms", 0.0))

        # Error record
        if isinstance(resp.get("error"), dict) and "choices" not in resp and "output" not in resp and "messages" not in resp:
            err = resp["error"]
            b.error(str(err.get("type") or err.get("code") or "OpenAIError"), str(err.get("message") or err), ts=ts)
            continue

        # Responses API object
        if resp.get("object") == "response" or (isinstance(resp.get("output"), list) and "choices" not in resp):
            inp = resp.get("input") if "input" in resp else (req.get("input") if req else None)
            if isinstance(inp, list):
                cumulative_in = bool(prev_req_input and len(inp) >= len(prev_req_input) and inp[:len(prev_req_input)] == prev_req_input)
                start_in = len(prev_req_input) if cumulative_in else 0
                for item in inp[start_in:]:
                    if isinstance(item, dict) and item.get("type") == "function_call_output":
                        cid = item.get("call_id")
                        if not b.is_answered(cid):
                            out_raw = item.get("output")
                            is_err = bool(item.get("is_error")) or (item.get("ok") is False)
                            b.tool_result(
                                call_id=cid,
                                ok=not is_err,
                                output=None if is_err else out_raw,
                                error=str(item.get("error") or out_raw) if is_err else None,
                                ts=ts,
                            )
                if cumulative_in:
                    history = []
                    for item in inp:
                        if isinstance(item, dict) and "role" in item:
                            history.append(_openai_msg_norm(item))
                        elif isinstance(item, str):
                            history.append({"role": "user", "content": item})
                else:
                    for item in inp:
                        if isinstance(item, dict) and "role" in item:
                            history.append(_openai_msg_norm(item))
                        elif isinstance(item, str):
                            history.append({"role": "user", "content": item})
                prev_req_input = list(inp)
            elif isinstance(inp, str):
                history.append({"role": "user", "content": inp})

            texts: list[str] = []
            fcalls: list[tuple[str | None, str, Any]] = []
            for item in resp.get("output") or []:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "message":
                    t = _text_of(item.get("content"))
                    if t:
                        texts.append(t)
                elif itype == "function_call":
                    fcalls.append((item.get("call_id") or item.get("id"), str(item.get("name") or "tool"), item.get("arguments", {})))
                elif itype == "reasoning":
                    summary = _text_of(item.get("summary") or item.get("content"))
                    if summary:
                        b.decision(summary, ts=ts)
            resp_text = "\n".join(texts) if texts else str(resp.get("output_text") or "")
            if resp_text:
                last_outcome = resp_text
            usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
            b.llm_call(
                model=model,
                prompt=list(history) if history else _normalize_prompt(inp),
                response=resp_text,
                tokens_in=usage.get("input_tokens", usage.get("prompt_tokens")),
                tokens_out=usage.get("output_tokens", usage.get("completion_tokens")),
                latency_ms=latency_ms,
                temperature=(req or resp).get("temperature"),
                call_site="openai.responses",
                ts=ts,
            )
            for cid, tname, targs in fcalls:
                b.tool_call(tool=tname, args=targs, call_id=cid, ts=ts)
            continue

        # Chat Completions with messages + optional choices
        if isinstance(rec.get("messages"), list):
            emit_chat_messages(
                rec["messages"],
                model=model,
                usage=resp.get("usage") if isinstance(resp.get("usage"), dict) else None,
                latency_ms=latency_ms,
                ts=ts,
            )
        elif req and isinstance(req.get("messages"), list):
            req_msgs = req["messages"]
            cumulative = bool(
                prev_req_msgs and len(req_msgs) >= len(prev_req_msgs) and req_msgs[:len(prev_req_msgs)] == prev_req_msgs
            )
            start_idx = len(prev_req_msgs) if cumulative else 0
            for m in req_msgs[start_idx:]:
                if isinstance(m, dict) and m.get("role") in ("tool", "function"):
                    cid = m.get("tool_call_id") or m.get("call_id")
                    if b.is_answered(cid):
                        continue
                    raw_content = m.get("content")
                    parsed_out: Any = raw_content
                    if isinstance(raw_content, str):
                        try:
                            parsed_out = json.loads(raw_content)
                        except json.JSONDecodeError:
                            parsed_out = raw_content
                    is_err = bool(m.get("is_error")) or (m.get("ok") is False)
                    err_txt = str(m.get("error") or (_text_of(raw_content) if is_err else "")) or None
                    b.tool_result(
                        call_id=cid,
                        tool=m.get("name"),
                        ok=not is_err,
                        output=None if is_err else parsed_out,
                        error=err_txt,
                        latency_ms=m.get("latency_ms", 0.0),
                        ts=ts,
                    )
            history = [_openai_msg_norm(m) for m in req_msgs if isinstance(m, dict)]
            prev_req_msgs = list(req_msgs)

        if isinstance(resp.get("choices"), list) and resp["choices"]:
            choice = resp["choices"][0]
            if isinstance(choice, dict):
                msg = choice.get("message") if isinstance(choice.get("message"), dict) else {}
                resp_text = _text_of(msg.get("content")) if msg else str(choice.get("text") or "")
                if resp_text:
                    last_outcome = resp_text
                usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
                b.llm_call(
                    model=model,
                    prompt=list(history) if history else "",
                    response=resp_text,
                    tokens_in=usage.get("prompt_tokens", usage.get("input_tokens")),
                    tokens_out=usage.get("completion_tokens", usage.get("output_tokens")),
                    latency_ms=latency_ms,
                    temperature=(req or resp).get("temperature"),
                    call_site="openai.chat.completions",
                    ts=ts,
                )
                if msg:
                    history.append(_openai_msg_norm(msg))
                    for cid, tname, targs in _openai_tool_calls_from_msg(msg):
                        b.tool_call(tool=tname, args=targs, call_id=cid, ts=ts)

    return b.finish(outcome=last_outcome)


# --------------------------------------------------------------------------- 3. Anthropic


def _anthropic_blocks_split(content: Any) -> tuple[str, list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (text, thinking_list, tool_use_blocks, tool_result_blocks)."""
    if isinstance(content, str):
        return content, [], [], []
    if not isinstance(content, list):
        return _text_of(content), [], [], []
    texts: list[str] = []
    thoughts: list[str] = []
    uses: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    for blk in content:
        if isinstance(blk, str):
            texts.append(blk)
            continue
        if not isinstance(blk, dict):
            continue
        btype = blk.get("type")
        if btype == "text":
            texts.append(str(blk.get("text") or ""))
        elif btype == "thinking":
            t = str(blk.get("thinking") or blk.get("text") or "")
            if t:
                thoughts.append(t)
        elif btype == "tool_use":
            uses.append(blk)
        elif btype == "tool_result":
            results.append(blk)
    return "\n".join(t for t in texts if t), thoughts, uses, results


def import_anthropic(
    data: Any,
    *,
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> Run:
    """Import Anthropic Messages API transcripts or request/response logs."""
    if not data:
        raise TraceImportError("Anthropic input is empty")

    records: list[dict[str, Any]] = []
    if isinstance(data, dict):
        if isinstance(data.get("turns"), list):
            records = [r for r in data["turns"] if isinstance(r, dict)]
        else:
            records = [data]
    elif isinstance(data, list):
        records = [r for r in data if isinstance(r, dict)]
    else:
        raise TraceImportError("Anthropic input must be a JSON object or list")
    if not records:
        raise TraceImportError("Anthropic input contains no records")

    rid = run_id or (
        str(data.get("id")) if isinstance(data, dict) and data.get("id") else _default_run_id("anthropic", data)
    )
    first_ts = _parse_ts(records[0].get("timestamp") or records[0].get("created_at"))
    default_model = str((data.get("model") if isinstance(data, dict) else None) or records[0].get("model") or "claude")

    first_user = ""
    for rec in records:
        msgs = rec.get("messages") or (rec.get("request") or {}).get("messages") or []
        if isinstance(msgs, list):
            for m in msgs:
                if isinstance(m, dict) and m.get("role") == "user":
                    t, _, _, _ = _anthropic_blocks_split(m.get("content"))
                    if t:
                        first_user = t
                        break
        if first_user:
            break

    b = _ImportBuilder(run_id=rid, redactor=redactor, base_ts=first_ts)
    b.start(
        goal=goal or _short_goal(first_user, "Anthropic Messages session"),
        agent=agent or "anthropic",
        inputs={"prompt": first_user} if first_user else {},
        env={"imported_from": "anthropic", "model": default_model},
        ts=first_ts,
    )

    history: list[dict[str, Any]] = []
    last_outcome: Any = None
    prev_req_msgs: list[Any] = []

    def _emit_anthropic_tool_results(tresults: list[dict[str, Any]], ts: float | None, *, skip_answered: bool = False) -> None:
        for tr in tresults:
            cid = tr.get("tool_use_id") or tr.get("id")
            if skip_answered and b.is_answered(cid):
                continue
            is_err = bool(tr.get("is_error"))
            raw_c = tr.get("content")
            txt_c = _text_of(raw_c)
            out_val: Any = txt_c if isinstance(raw_c, list) else raw_c
            if isinstance(out_val, str):
                try:
                    out_val = json.loads(out_val)
                except json.JSONDecodeError:
                    pass
            b.tool_result(
                call_id=cid,
                ok=not is_err,
                output=None if is_err else out_val,
                error=(txt_c or "tool_result error") if is_err else None,
                latency_ms=tr.get("latency_ms", 0.0),
                ts=ts,
            )

    def _norm_anthropic_msg(m: dict[str, Any]) -> dict[str, Any]:
        role = str(m.get("role") or "user")
        text, _, _, tresults = _anthropic_blocks_split(m.get("content"))
        if text:
            return {"role": role, "content": text}
        if tresults:
            return {"role": role, "content": _text_of([tr.get("content") for tr in tresults])}
        return {"role": role, "content": ""}

    def process_user_message(m: dict[str, Any], ts: float | None) -> None:
        text, _, _, tresults = _anthropic_blocks_split(m.get("content"))
        _emit_anthropic_tool_results(tresults, ts)
        if text:
            history.append({"role": "user", "content": text})
        elif tresults:
            history.append({"role": "user", "content": _text_of([tr.get("content") for tr in tresults])})

    def process_assistant(content: Any, model: str, usage: dict[str, Any] | None, latency_ms: Any, ts: float | None) -> None:
        nonlocal last_outcome
        text, thoughts, tuses, _ = _anthropic_blocks_split(content)
        for th in thoughts:
            b.decision(th, ts=ts)
        if text:
            last_outcome = text
        u = usage or {}
        b.llm_call(
            model=model,
            prompt=list(history) if history else "",
            response=text,
            tokens_in=u.get("input_tokens"),
            tokens_out=u.get("output_tokens"),
            latency_ms=latency_ms,
            call_site="anthropic.messages",
            ts=ts,
        )
        history.append({"role": "assistant", "content": text})
        for tu in tuses:
            b.tool_call(
                tool=str(tu.get("name") or "tool"),
                args=tu.get("input", {}),
                call_id=tu.get("id"),
                ts=ts,
            )

    for rec in records:
        ts = _parse_ts(rec.get("timestamp") or rec.get("created_at"))
        req = rec.get("request") if isinstance(rec.get("request"), dict) else None
        resp = rec.get("response") if isinstance(rec.get("response"), dict) else rec
        model = str(resp.get("model") or (req or {}).get("model") or default_model)
        latency_ms = rec.get("latency_ms", resp.get("latency_ms", 0.0))

        if resp.get("type") == "error" or (isinstance(resp.get("error"), dict) and "content" not in resp and "messages" not in resp):
            err = resp.get("error") if isinstance(resp.get("error"), dict) else {}
            b.error(str(err.get("type") or "AnthropicError"), str(err.get("message") or resp), ts=ts)
            continue

        sys_prompt = (req or rec).get("system")

        if isinstance(rec.get("messages"), list):
            if sys_prompt and not any(h.get("role") == "system" for h in history):
                history.append({"role": "system", "content": _text_of(sys_prompt)})
            msgs = rec["messages"]
            assistant_indices = [i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "assistant"]
            last_a = assistant_indices[-1] if assistant_indices else -1
            for i, m in enumerate(msgs):
                if not isinstance(m, dict):
                    continue
                role = str(m.get("role") or "user")
                mts = _parse_ts(m.get("timestamp")) or ts
                if role == "user":
                    process_user_message(m, mts)
                elif role == "assistant":
                    m_usage = m.get("usage") if isinstance(m.get("usage"), dict) else (
                        resp.get("usage") if (i == last_a and "content" not in resp) else None
                    )
                    process_assistant(
                        m.get("content"),
                        model=str(m.get("model") or model),
                        usage=m_usage,
                        latency_ms=m.get("latency_ms", latency_ms if i == last_a else 0.0),
                        ts=mts,
                    )
        elif req is not None and isinstance(req.get("messages"), list):
            # Multi-turn request/response log: emit only new tool_results from req, never re-emit prior assistant turns
            req_msgs = req["messages"]
            cumulative = bool(
                prev_req_msgs and len(req_msgs) >= len(prev_req_msgs) and req_msgs[:len(prev_req_msgs)] == prev_req_msgs
            )
            start_idx = len(prev_req_msgs) if cumulative else 0
            for m in req_msgs[start_idx:]:
                if isinstance(m, dict) and str(m.get("role") or "user") == "user":
                    mts = _parse_ts(m.get("timestamp")) or ts
                    _, _, _, tresults = _anthropic_blocks_split(m.get("content"))
                    _emit_anthropic_tool_results(tresults, mts, skip_answered=True)
            history = []
            if sys_prompt:
                history.append({"role": "system", "content": _text_of(sys_prompt)})
            for m in req_msgs:
                if isinstance(m, dict):
                    history.append(_norm_anthropic_msg(m))
            prev_req_msgs = list(req_msgs)
        elif sys_prompt and not any(h.get("role") == "system" for h in history):
            history.append({"role": "system", "content": _text_of(sys_prompt)})

        if "content" in resp and (resp.get("role") == "assistant" or resp.get("type") == "message" or req is not None):
            process_assistant(
                resp.get("content"),
                model=model,
                usage=resp.get("usage") if isinstance(resp.get("usage"), dict) else None,
                latency_ms=latency_ms,
                ts=ts,
            )

    return b.finish(outcome=last_outcome)


# --------------------------------------------------------------------------- 4. Gemini


def _gemini_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, dict) and isinstance(content.get("parts"), list):
        return [p for p in content["parts"] if isinstance(p, dict)]
    if isinstance(content, list):
        return [p for p in content if isinstance(p, dict)]
    return []


def import_gemini(
    data: Any,
    *,
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> Run:
    """Import Gemini ``generateContent`` logs (``candidates``/``contents``, ``functionCall``/``functionResponse``)."""
    if not data:
        raise TraceImportError("Gemini input is empty")

    records: list[dict[str, Any]] = []
    if isinstance(data, dict):
        if isinstance(data.get("turns"), list):
            records = [r for r in data["turns"] if isinstance(r, dict)]
        else:
            records = [data]
    elif isinstance(data, list):
        records = [r for r in data if isinstance(r, dict)]
    else:
        raise TraceImportError("Gemini input must be a JSON object or list")
    if not records:
        raise TraceImportError("Gemini input contains no records")

    rid = run_id or _default_run_id("gemini", data)
    first_ts = _parse_ts(records[0].get("timestamp") or records[0].get("createTime"))
    default_model = str(
        (data.get("modelVersion") or data.get("model_version") or data.get("model"))
        if isinstance(data, dict)
        else ""
    ) or str(records[0].get("modelVersion") or records[0].get("model_version") or records[0].get("model") or "gemini")

    first_user = ""
    for rec in records:
        contents = rec.get("contents") or (rec.get("request") or {}).get("contents") or []
        if isinstance(contents, list):
            for c in contents:
                if isinstance(c, dict) and c.get("role", "user") == "user":
                    texts = [str(p["text"]) for p in _gemini_parts(c) if isinstance(p.get("text"), str)]
                    if texts:
                        first_user = "\n".join(texts)
                        break
        if first_user:
            break

    b = _ImportBuilder(run_id=rid, redactor=redactor, base_ts=first_ts)
    b.start(
        goal=goal or _short_goal(first_user, "Gemini generateContent session"),
        agent=agent or "gemini",
        inputs={"prompt": first_user} if first_user else {},
        env={"imported_from": "gemini", "model": default_model},
        ts=first_ts,
    )

    history: list[dict[str, Any]] = []
    last_outcome: Any = None
    prev_req_contents: list[Any] = []

    def _norm_gemini_entry(entry: dict[str, Any]) -> dict[str, Any]:
        role = str(entry.get("role") or "user").lower()
        norm_role = "assistant" if role in ("model", "assistant") else role
        parts = _gemini_parts(entry)
        texts: list[str] = []
        for p in parts:
            if isinstance(p.get("text"), str):
                texts.append(p["text"])
            else:
                fr = p.get("functionResponse") or p.get("function_response")
                if isinstance(fr, dict):
                    texts.append(json.dumps(to_jsonable(fr.get("response")), ensure_ascii=False))
        return {"role": norm_role, "content": "\n".join(texts)}

    def _emit_gemini_function_responses(entry: dict[str, Any], ts: float | None, *, skip_answered: bool = False) -> None:
        for p in _gemini_parts(entry):
            fr = p.get("functionResponse") or p.get("function_response")
            if isinstance(fr, dict):
                fid = fr.get("id")
                if skip_answered and fid is not None and b.is_answered(fid):
                    continue
                tname = str(fr.get("name") or "tool")
                resp_obj = fr.get("response")
                err_val = resp_obj.get("error") if isinstance(resp_obj, dict) else None
                is_err = bool(err_val)
                b.tool_result(
                    call_id=fid,
                    tool=tname,
                    ok=not is_err,
                    output=None if is_err else resp_obj,
                    error=str(err_val) if is_err else None,
                    ts=ts,
                )

    def process_model_parts(
        parts: list[dict[str, Any]],
        model: str,
        usage: dict[str, Any] | None,
        latency_ms: Any,
        ts: float | None,
    ) -> None:
        nonlocal last_outcome
        texts: list[str] = []
        fcalls: list[dict[str, Any]] = []
        for p in parts:
            if p.get("thought") and isinstance(p.get("text"), str):
                b.decision(p["text"], ts=ts)
            elif isinstance(p.get("text"), str):
                texts.append(p["text"])
            fc = p.get("functionCall") or p.get("function_call")
            if isinstance(fc, dict):
                fcalls.append(fc)
        resp_text = "\n".join(texts)
        if resp_text:
            last_outcome = resp_text
        u = usage or {}
        tin = u.get("promptTokenCount", u.get("prompt_token_count"))
        tout = u.get("candidatesTokenCount", u.get("candidates_token_count"))
        b.llm_call(
            model=model,
            prompt=list(history) if history else "",
            response=resp_text,
            tokens_in=tin,
            tokens_out=tout,
            latency_ms=latency_ms,
            call_site="gemini.generateContent",
            ts=ts,
        )
        history.append({"role": "assistant", "content": resp_text})
        for fc in fcalls:
            b.tool_call(
                tool=str(fc.get("name") or "tool"),
                args=fc.get("args", {}),
                call_id=fc.get("id"),
                ts=ts,
            )

    def process_content_entry(entry: dict[str, Any], model: str, usage: dict[str, Any] | None, latency_ms: Any, ts: float | None) -> None:
        role = str(entry.get("role") or "user").lower()
        parts = _gemini_parts(entry)
        if role in ("model", "assistant"):
            process_model_parts(parts, model, usage, latency_ms, ts)
            return
        texts = [str(p["text"]) for p in parts if isinstance(p.get("text"), str)]
        _emit_gemini_function_responses(entry, ts)
        if texts:
            history.append({"role": "user", "content": "\n".join(texts)})

    for rec in records:
        ts = _parse_ts(rec.get("timestamp") or rec.get("createTime"))
        req = rec.get("request") if isinstance(rec.get("request"), dict) else None
        resp = rec.get("response") if isinstance(rec.get("response"), dict) else rec
        model = str(
            resp.get("modelVersion")
            or resp.get("model_version")
            or resp.get("model")
            or (req or {}).get("model")
            or default_model
        )
        latency_ms = rec.get("latency_ms", resp.get("latency_ms", 0.0))

        if isinstance(resp.get("error"), dict) and "candidates" not in resp and "contents" not in resp:
            err = resp["error"]
            b.error(str(err.get("status") or err.get("code") or "GeminiError"), str(err.get("message") or err), ts=ts)
            continue

        sys_inst = (req or rec).get("systemInstruction") or (req or rec).get("system_instruction")
        usage = resp.get("usageMetadata") or resp.get("usage_metadata")

        if isinstance(rec.get("contents"), list):
            if sys_inst and not any(h.get("role") == "system" for h in history):
                stext = "\n".join(str(p["text"]) for p in _gemini_parts(sys_inst) if isinstance(p.get("text"), str))
                if stext:
                    history.append({"role": "system", "content": stext})
            contents = rec["contents"]
            model_indices = [i for i, c in enumerate(contents) if isinstance(c, dict) and str(c.get("role", "")).lower() in ("model", "assistant")]
            last_m = model_indices[-1] if model_indices else -1
            for i, c in enumerate(contents):
                if isinstance(c, dict):
                    c_usage = c.get("usageMetadata") or c.get("usage_metadata") or (
                        usage if (i == last_m and "candidates" not in resp) else None
                    )
                    process_content_entry(
                        c,
                        model=model,
                        usage=c_usage if isinstance(c_usage, dict) else None,
                        latency_ms=c.get("latency_ms", latency_ms if i == last_m else 0.0),
                        ts=ts,
                    )
        elif req is not None and isinstance(req.get("contents"), list):
            # Multi-turn request/response log: emit only new functionResponses, never re-emit historical model turns
            req_contents = req["contents"]
            cumulative = bool(
                prev_req_contents
                and len(req_contents) >= len(prev_req_contents)
                and req_contents[:len(prev_req_contents)] == prev_req_contents
            )
            start_idx = len(prev_req_contents) if cumulative else 0
            for c in req_contents[start_idx:]:
                if isinstance(c, dict) and str(c.get("role") or "user").lower() not in ("model", "assistant"):
                    _emit_gemini_function_responses(c, ts, skip_answered=True)
            history = []
            if sys_inst:
                stext = "\n".join(str(p["text"]) for p in _gemini_parts(sys_inst) if isinstance(p.get("text"), str))
                if stext:
                    history.append({"role": "system", "content": stext})
            for c in req_contents:
                if isinstance(c, dict):
                    history.append(_norm_gemini_entry(c))
            prev_req_contents = list(req_contents)
        elif sys_inst and not any(h.get("role") == "system" for h in history):
            stext = "\n".join(str(p["text"]) for p in _gemini_parts(sys_inst) if isinstance(p.get("text"), str))
            if stext:
                history.append({"role": "system", "content": stext})

        cands = resp.get("candidates")
        if isinstance(cands, list) and cands:
            cand = cands[0]
            if isinstance(cand, dict):
                parts = _gemini_parts(cand.get("content") or {})
                process_model_parts(
                    parts,
                    model=model,
                    usage=usage if isinstance(usage, dict) else None,
                    latency_ms=latency_ms,
                    ts=ts,
                )

    return b.finish(outcome=last_outcome)


# --------------------------------------------------------------------------- 5. Claude Code / Codex JSONL


def import_claude_code(
    data: Any,
    *,
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> Run:
    """Import Claude Code or Codex JSONL session transcripts."""
    if isinstance(data, dict):
        if isinstance(data.get("events"), list):
            rows = [r for r in data["events"] if isinstance(r, dict)]
        elif isinstance(data.get("messages"), list):
            rows = [r for r in data["messages"] if isinstance(r, dict)]
        else:
            rows = [data]
    elif isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)]
    else:
        raise TraceImportError("Claude Code / Codex input must be a JSONL list or object")
    if not rows:
        raise TraceImportError("Claude Code / Codex input contains no events")

    session_id = next(
        (
            str(r.get("sessionId") or r.get("session_id") or (r.get("payload") or {}).get("id") or r.get("thread_id") or "")
            for r in rows
            if r.get("sessionId") or r.get("session_id") or (isinstance(r.get("payload"), dict) and r["payload"].get("id")) or r.get("thread_id")
        ),
        "",
    )
    rid = run_id or (f"session-{session_id}" if session_id else _default_run_id("claude-code", rows))
    first_ts = next((t for r in rows if (t := _parse_ts(r.get("timestamp") or r.get("ts"))) is not None), None)

    is_codex = any(
        str(r.get("type") or "").startswith(("thread.", "turn.", "item.")) or r.get("type") in ("session_meta", "response_item")
        for r in rows
    )
    agent_name = agent or ("codex" if is_codex else "claude-code")

    first_user = ""
    for r in rows:
        rtype = str(r.get("type") or "")
        if rtype == "user":
            msg = r.get("message") if isinstance(r.get("message"), dict) else r
            t, _, _, _ = _anthropic_blocks_split(msg.get("content"))
            if t:
                first_user = t
                break
        elif rtype == "response_item" and isinstance(r.get("payload"), dict):
            pl = r["payload"]
            if pl.get("role") == "user":
                t = _text_of(pl.get("content"))
                if t:
                    first_user = t
                    break

    b = _ImportBuilder(run_id=rid, redactor=redactor, base_ts=first_ts)
    b.start(
        goal=goal or _short_goal(first_user, f"{agent_name} session"),
        agent=agent_name,
        inputs={"prompt": first_user} if first_user else {},
        env={"imported_from": "claude-code", "session_id": session_id or rid},
        ts=first_ts,
    )

    history: list[dict[str, Any]] = []
    last_outcome: Any = None
    explicit_status: str | None = None
    last_usage: dict[str, Any] = {}

    for r in rows:
        rtype = str(r.get("type") or "")
        ts = _parse_ts(r.get("timestamp") or r.get("ts"))

        if rtype == "user":
            msg = r.get("message") if isinstance(r.get("message"), dict) else r
            text, _, _, tresults = _anthropic_blocks_split(msg.get("content"))
            for tr in tresults:
                is_err = bool(tr.get("is_error"))
                raw_c = tr.get("content")
                txt_c = _text_of(raw_c)
                b.tool_result(
                    call_id=tr.get("tool_use_id") or tr.get("id"),
                    ok=not is_err,
                    output=None if is_err else raw_c,
                    error=(txt_c or "tool_result error") if is_err else None,
                    latency_ms=tr.get("latency_ms", r.get("durationMs", 0.0)),
                    ts=ts,
                )
            if text:
                history.append({"role": "user", "content": text})
            elif tresults:
                history.append({"role": "user", "content": _text_of([tr.get("content") for tr in tresults])})

        elif rtype == "assistant":
            msg = r.get("message") if isinstance(r.get("message"), dict) else r
            text, thoughts, tuses, _ = _anthropic_blocks_split(msg.get("content"))
            for th in thoughts:
                b.decision(th, ts=ts)
            if text:
                last_outcome = text
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else (r.get("usage") if isinstance(r.get("usage"), dict) else {})
            model = str(msg.get("model") or r.get("model") or "claude")
            b.llm_call(
                model=model,
                prompt=list(history) if history else "",
                response=text,
                tokens_in=usage.get("input_tokens"),
                tokens_out=usage.get("output_tokens"),
                latency_ms=r.get("durationMs", r.get("latency_ms", 0.0)),
                call_site="claude-code.assistant",
                ts=ts,
            )
            history.append({"role": "assistant", "content": text})
            for tu in tuses:
                b.tool_call(
                    tool=str(tu.get("name") or "tool"),
                    args=tu.get("input", {}),
                    call_id=tu.get("id"),
                    ts=ts,
                )

        elif rtype == "tool_use":
            b.tool_call(
                tool=str(r.get("name") or r.get("tool") or "tool"),
                args=r.get("input", r.get("args", {})),
                call_id=r.get("id") or r.get("call_id"),
                ts=ts,
            )

        elif rtype == "tool_result":
            is_err = bool(r.get("is_error")) or (r.get("ok") is False)
            raw_out = r.get("content", r.get("output"))
            b.tool_result(
                call_id=r.get("tool_use_id") or r.get("call_id") or r.get("id"),
                tool=r.get("tool") or r.get("name"),
                ok=not is_err,
                output=None if is_err else raw_out,
                error=str(r.get("error") or _text_of(raw_out) or "tool error") if is_err else None,
                latency_ms=r.get("latency_ms", r.get("durationMs", 0.0)),
                ts=ts,
            )

        elif rtype == "error":
            err = r.get("error")
            if isinstance(err, dict):
                b.error(str(err.get("type") or "SessionError"), str(err.get("message") or err), ts=ts)
            else:
                b.error(str(r.get("kind") or "SessionError"), str(err or r.get("message") or "error"), ts=ts)

        elif rtype == "result":
            if r.get("is_error") or r.get("subtype") == "error":
                explicit_status = "failure"
                b.error("ResultError", str(r.get("result") or r.get("error") or "session failed"), ts=ts)
            else:
                if r.get("result") is not None:
                    last_outcome = r.get("result")

        elif rtype == "summary":
            if r.get("summary"):
                b.observation("summary", str(r["summary"]), ts=ts)

        elif rtype == "system":
            if r.get("content") or r.get("message"):
                b.observation("system", _text_of(r.get("content") or r.get("message")), ts=ts)

        # Codex event types
        elif rtype == "item.completed" and isinstance(r.get("item"), dict):
            item = r["item"]
            itype = str(item.get("type") or "")
            if itype == "reasoning":
                b.decision(_text_of(item.get("text") or item.get("summary")), ts=ts)
            elif itype == "agent_message":
                txt = _text_of(item.get("text") or item.get("content"))
                if txt:
                    last_outcome = txt
                b.llm_call(
                    model=str(item.get("model") or "codex"),
                    prompt=list(history) if history else "",
                    response=txt,
                    tokens_in=last_usage.get("input_tokens"),
                    tokens_out=last_usage.get("output_tokens"),
                    latency_ms=item.get("latency_ms", 0.0),
                    call_site="codex.agent_message",
                    ts=ts,
                )
                history.append({"role": "assistant", "content": txt})
            elif itype == "command_execution":
                cid = b.tool_call(tool="shell", args={"command": item.get("command", "")}, call_id=item.get("id"), ts=ts)
                exit_code = item.get("exit_code", 0)
                ok = (exit_code == 0) and item.get("status") != "failed"
                out_text = item.get("aggregated_output", item.get("output"))
                b.tool_result(
                    call_id=cid,
                    ok=ok,
                    output=None if not ok else out_text,
                    error=(str(out_text) or f"exit code {exit_code}") if not ok else None,
                    latency_ms=item.get("duration_ms", 0.0),
                    ts=ts,
                )
            elif itype in ("mcp_tool_call", "function_call"):
                cid = b.tool_call(
                    tool=str(item.get("tool") or item.get("name") or "tool"),
                    args=item.get("arguments", item.get("args", {})),
                    call_id=item.get("id") or item.get("call_id"),
                    ts=ts,
                )
                if "result" in item or "output" in item or "error" in item:
                    err = item.get("error")
                    ok = not bool(err) and item.get("status") != "failed"
                    b.tool_result(
                        call_id=cid,
                        ok=ok,
                        output=None if not ok else item.get("result", item.get("output")),
                        error=str(err or "tool failed") if not ok else None,
                        ts=ts,
                    )

        elif rtype == "response_item" and isinstance(r.get("payload"), dict):
            pl = r["payload"]
            ptype = pl.get("type")
            if ptype == "message":
                role = str(pl.get("role") or "user")
                txt = _text_of(pl.get("content"))
                if role == "assistant":
                    if txt:
                        last_outcome = txt
                    b.llm_call(
                        model=str(pl.get("model") or "codex"),
                        prompt=list(history) if history else "",
                        response=txt,
                        call_site="codex.response_item",
                        ts=ts,
                    )
                history.append({"role": role, "content": txt})
            elif ptype == "function_call":
                b.tool_call(
                    tool=str(pl.get("name") or "tool"),
                    args=pl.get("arguments", {}),
                    call_id=pl.get("call_id") or pl.get("id"),
                    ts=ts,
                )
            elif ptype == "function_call_output":
                is_err = (
                    bool(pl.get("is_error"))
                    or (pl.get("ok") is False)
                    or (str(pl.get("status") or "").lower() in ("failed", "error"))
                )
                raw_out = pl.get("output")
                err_msg = (
                    str(pl.get("error") or (_text_of(raw_out) if is_err else "") or "function call failed")
                    if is_err
                    else None
                )
                b.tool_result(
                    call_id=pl.get("call_id"),
                    ok=not is_err,
                    output=None if is_err else raw_out,
                    error=err_msg,
                    ts=ts,
                )

        elif rtype == "turn.completed" and isinstance(r.get("usage"), dict):
            last_usage = dict(r["usage"])

        elif rtype == "turn.failed":
            explicit_status = "failure"
            err = r.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or "turn failed")
            b.error("TurnFailed", str(msg), ts=ts)

    return b.finish(status=explicit_status, outcome=last_outcome)


# --------------------------------------------------------------------------- 6. LangGraph / LangSmith


def _lg_extract_llm_response(outputs: Any) -> str:
    if isinstance(outputs, str):
        return outputs
    if isinstance(outputs, dict):
        gens = outputs.get("generations")
        if isinstance(gens, list) and gens:
            first = gens[0]
            if isinstance(first, list) and first:
                first = first[0]
            if isinstance(first, dict):
                if isinstance(first.get("text"), str):
                    return first["text"]
                msg = first.get("message")
                if isinstance(msg, dict):
                    return _text_of(msg.get("content"))
        for k in ("content", "text", "output", "response"):
            if k in outputs:
                return _text_of(outputs[k])
    return _text_of(outputs)


def _lg_extract_tokens(node: dict[str, Any]) -> tuple[Any, Any]:
    usage = node.get("usage") if isinstance(node.get("usage"), dict) else {}
    outputs = node.get("outputs") if isinstance(node.get("outputs"), dict) else {}
    llm_out = outputs.get("llm_output") if isinstance(outputs.get("llm_output"), dict) else {}
    tusage = llm_out.get("token_usage") if isinstance(llm_out.get("token_usage"), dict) else {}
    extra = node.get("extra") if isinstance(node.get("extra"), dict) else {}
    for src in (usage, tusage, outputs, extra):
        tin = src.get("prompt_tokens", src.get("input_tokens", src.get("tokens_in")))
        tout = src.get("completion_tokens", src.get("output_tokens", src.get("tokens_out")))
        if tin is not None or tout is not None:
            return tin, tout
    return None, None


def import_langgraph(
    data: Any,
    *,
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> Run:
    """Import LangGraph / LangSmith run trees or step export JSON."""
    if not data:
        raise TraceImportError("LangGraph input is empty")

    # Normalize flat list of LangSmith runs with parent_run_id into a root tree
    root_obj: dict[str, Any]
    if isinstance(data, list):
        run_dicts = [r for r in data if isinstance(r, dict)]
        if not run_dicts:
            raise TraceImportError("LangGraph input list contains no objects")
        if all("run_type" in r for r in run_dicts):
            by_id = {str(r.get("id", i)): dict(r) for i, r in enumerate(run_dicts)}
            for r in by_id.values():
                r.setdefault("child_runs", [])
            roots: list[dict[str, Any]] = []
            for r in by_id.values():
                pid = str(r.get("parent_run_id") or "")
                if pid and pid in by_id:
                    by_id[pid]["child_runs"].append(r)
                else:
                    roots.append(r)
            root_obj = roots[0] if len(roots) == 1 else {"name": "langgraph", "run_type": "graph", "child_runs": roots}
        else:
            root_obj = {"name": "langgraph", "steps": run_dicts}
    elif isinstance(data, dict):
        root_obj = data
    else:
        raise TraceImportError("LangGraph input must be a JSON object or list")

    rid = run_id or str(root_obj.get("id") or root_obj.get("thread_id") or root_obj.get("run_id") or _default_run_id("langgraph", root_obj))
    start_ts = _parse_ts(root_obj.get("start_time") or root_obj.get("started_at") or root_obj.get("timestamp"))
    agent_name = agent or str(root_obj.get("name") or root_obj.get("graph") or "langgraph")
    inputs = root_obj.get("inputs") if isinstance(root_obj.get("inputs"), dict) else (
        {"input": root_obj["input"]} if "input" in root_obj else {}
    )
    inferred_goal = goal
    if not inferred_goal:
        for k in ("goal", "query", "input", "prompt", "question"):
            if inputs.get(k):
                inferred_goal = _short_goal(_text_of(inputs[k]), agent_name)
                break
    inferred_goal = inferred_goal or agent_name

    b = _ImportBuilder(run_id=rid, redactor=redactor, base_ts=start_ts)
    b.start(
        goal=inferred_goal,
        agent=agent_name,
        inputs=inputs,
        env={"imported_from": "langgraph"},
        ts=start_ts,
    )

    last_outcome: Any = root_obj.get("outputs", root_obj.get("output"))
    any_error = False

    def walk_run_node(node: dict[str, Any], parent_sid: str | None) -> None:
        nonlocal last_outcome, any_error
        rtype = str(node.get("run_type") or node.get("type") or "chain").lower()
        name = str(node.get("name") or node.get("node") or rtype)
        st = _parse_ts(node.get("start_time") or node.get("started_at") or node.get("timestamp"))
        et = _parse_ts(node.get("end_time") or node.get("ended_at"))
        dur_ms = node.get("latency_ms")
        if dur_ms is None and st is not None and et is not None and et >= st:
            dur_ms = (et - st) * 1000.0
        err = node.get("error")
        if err:
            any_error = True
        kids = node.get("child_runs") or node.get("children") or []
        kids = [k for k in kids if isinstance(k, dict)] if isinstance(kids, list) else []
        kids.sort(key=lambda c: _parse_ts(c.get("start_time") or c.get("started_at")) or float("inf"))

        if rtype in ("llm", "chat_model"):
            extra = node.get("extra") if isinstance(node.get("extra"), dict) else {}
            inv = extra.get("invocation_params") if isinstance(extra.get("invocation_params"), dict) else {}
            meta = extra.get("metadata") if isinstance(extra.get("metadata"), dict) else {}
            model = str(node.get("model") or inv.get("model") or inv.get("model_name") or meta.get("ls_model_name") or name)
            raw_in = node.get("inputs", node.get("input", ""))
            prompt: Any = raw_in
            if isinstance(raw_in, dict):
                if isinstance(raw_in.get("messages"), list):
                    msgs = raw_in["messages"]
                    if msgs and isinstance(msgs[0], list):
                        msgs = msgs[0]
                    prompt = msgs
                elif isinstance(raw_in.get("prompts"), list) and raw_in["prompts"]:
                    prompt = raw_in["prompts"][0]
            resp_text = _lg_extract_llm_response(node.get("outputs", node.get("output", "")))
            if resp_text:
                last_outcome = resp_text
            tin, tout = _lg_extract_tokens(node)
            b.llm_call(
                model=model,
                prompt=prompt,
                response=resp_text,
                tokens_in=tin,
                tokens_out=tout,
                latency_ms=dur_ms or 0.0,
                temperature=inv.get("temperature"),
                call_site=f"langgraph.{name}",
                parent_id=parent_sid,
                ts=et or st,
            )
            if err:
                b.error("LLMError", str(err), context={"node": name, "model": model}, parent_id=parent_sid, ts=et or st)
            return

        if rtype == "tool":
            tname = str(node.get("tool") or name)
            targs = node.get("args") if "args" in node else node.get("inputs", node.get("input", {}))
            sid = b.new_span_id(node.get("id"))
            cid = b.tool_call(tool=tname, args=targs, call_id=node.get("call_id") or node.get("id"), span_id=sid, parent_id=parent_sid, ts=st)
            for child in kids:
                walk_run_node(child, sid)
            out_val = node.get("outputs", node.get("output"))
            b.tool_result(
                call_id=cid,
                ok=not bool(err),
                output=None if err else out_val,
                error=str(err) if err else None,
                latency_ms=dur_ms or 0.0,
                span_id=sid,
                parent_id=parent_sid,
                ts=et or st,
            )
            if err:
                b.error("ToolError", str(err), context={"tool": tname, "call_id": cid}, span_id=sid, parent_id=parent_sid, ts=et or st)
            return

        if rtype == "decision":
            b.decision(
                _text_of(node.get("thought") or node.get("outputs") or node.get("output") or name),
                chosen=str(node["chosen"]) if node.get("chosen") is not None else None,
                parent_id=parent_sid,
                ts=st,
            )
            return

        if rtype == "state":
            state_obj = node.get("state") or node.get("outputs") or node.get("output") or {}
            if isinstance(state_obj, dict):
                for k, v in state_obj.items():
                    b.state_change(str(k), None, v, parent_id=parent_sid, ts=st)
            else:
                b.state_change(name, None, state_obj, parent_id=parent_sid, ts=st)
            return

        sid = b.span_start(name, attrs={"run_type": rtype}, span_id=node.get("id"), parent_id=parent_sid, ts=st)
        for child in kids:
            walk_run_node(child, sid)
        if err:
            b.error("GraphError", str(err), context={"node": name}, span_id=sid, parent_id=parent_sid, ts=et or st)
        b.span_end(sid, name, ok=not bool(err), duration_ms=_nonneg_float(dur_ms or 0.0), error=str(err) if err else None, parent_id=parent_sid, ts=et or st)

    # Dispatch: step-list export vs run tree
    steps = root_obj.get("steps") or root_obj.get("nodes") or root_obj.get("checkpoints")
    if isinstance(steps, list) and not root_obj.get("child_runs"):
        state_cache: dict[str, Any] = {}
        for step in steps:
            if not isinstance(step, dict):
                continue
            if "run_type" in step or step.get("type") in ("llm", "chat_model", "tool", "chain", "graph", "agent", "decision", "state"):
                walk_run_node(step, None)
            else:
                node_name = str(step.get("node") or step.get("name") or "step")
                ts = _parse_ts(step.get("timestamp") or step.get("ts"))
                if step.get("error"):
                    any_error = True
                    b.error("StepError", str(step["error"]), context={"node": node_name}, ts=ts)
                if "tool" in step:
                    cid = b.tool_call(tool=str(step["tool"]), args=step.get("args", step.get("input", {})), call_id=step.get("call_id"), ts=ts)
                    err = step.get("error")
                    b.tool_result(
                        call_id=cid,
                        ok=not bool(err),
                        output=None if err else step.get("output"),
                        error=str(err) if err else None,
                        latency_ms=step.get("latency_ms", 0.0),
                        ts=ts,
                    )
                elif "model" in step or "prompt" in step:
                    resp_text = _lg_extract_llm_response(step.get("output", step.get("response", "")))
                    if resp_text:
                        last_outcome = resp_text
                    tin, tout = _lg_extract_tokens(step)
                    b.llm_call(
                        model=str(step.get("model") or "langgraph-llm"),
                        prompt=step.get("prompt", step.get("input", "")),
                        response=resp_text,
                        tokens_in=tin,
                        tokens_out=tout,
                        latency_ms=step.get("latency_ms", 0.0),
                        call_site=f"langgraph.{node_name}",
                        ts=ts,
                    )
                elif isinstance(step.get("state"), dict):
                    for k, v in step["state"].items():
                        b.state_change(str(k), state_cache.get(k), v, ts=ts)
                        state_cache[k] = v
                else:
                    b.observation(node_name, step.get("output", step.get("values", step)), ts=ts)
        if root_obj.get("error"):
            any_error = True
            b.error("GraphError", str(root_obj["error"]))
    elif "run_type" in root_obj or "child_runs" in root_obj or "children" in root_obj:
        walk_run_node(root_obj, None)
    else:
        raise TraceImportError("unrecognized LangGraph structure (expected run_type/child_runs or steps)")

    return b.finish(status="failure" if any_error else None, outcome=last_outcome)


# --------------------------------------------------------------------------- Auto-detection & entry points


def _has_otel_spans(obj: Any) -> bool:
    if isinstance(obj, dict):
        if "resourceSpans" in obj or "resource_spans" in obj:
            return True
        if isinstance(obj.get("spans"), list) and obj["spans"]:
            first = obj["spans"][0]
            return isinstance(first, dict) and any(k in first for k in ("traceId", "trace_id", "spanId", "span_id"))
        return False
    if isinstance(obj, list) and obj:
        first = obj[0]
        if isinstance(first, dict) and any(k in first for k in ("traceId", "trace_id", "spanId", "span_id")):
            return True
    return False


def _is_gemini(obj: Any) -> bool:
    def check_one(d: dict[str, Any]) -> bool:
        resp = d.get("response") if isinstance(d.get("response"), dict) else d
        req = d.get("request") if isinstance(d.get("request"), dict) else d
        if "candidates" in resp or "usageMetadata" in resp or "usage_metadata" in resp:
            return True
        contents = req.get("contents")
        if isinstance(contents, list) and contents and isinstance(contents[0], dict) and "parts" in contents[0]:
            return True
        return False

    if isinstance(obj, dict):
        if isinstance(obj.get("turns"), list) and obj["turns"] and isinstance(obj["turns"][0], dict):
            return any(check_one(t) for t in obj["turns"] if isinstance(t, dict))
        return check_one(obj)
    if isinstance(obj, list) and obj:
        return any(isinstance(x, dict) and check_one(x) for x in obj)
    return False


def _is_claude_code(obj: Any) -> bool:
    rows = obj if isinstance(obj, list) else (obj.get("events") if isinstance(obj, dict) and isinstance(obj.get("events"), list) else None)
    if not rows or not all(isinstance(r, dict) for r in rows):
        return False
    codex_types = {"session_meta", "thread.started", "turn.started", "turn.completed", "turn.failed", "item.completed", "response_item"}
    if any(r.get("type") in codex_types for r in rows):
        return True
    cc_types = {"user", "assistant", "system", "summary", "result", "tool_use", "tool_result", "error"}
    if all(r.get("type") in cc_types for r in rows):
        if any("sessionId" in r or "session_id" in r or "uuid" in r or isinstance(r.get("message"), dict) for r in rows):
            return True
        if any(r.get("type") in ("tool_use", "tool_result", "result") for r in rows):
            return True
    return False


def _is_anthropic(obj: Any) -> bool:
    def check_one(d: dict[str, Any]) -> bool:
        resp = d.get("response") if isinstance(d.get("response"), dict) else d
        req = d.get("request") if isinstance(d.get("request"), dict) else d
        if "choices" in resp or resp.get("object") in ("chat.completion", "chat.completion.chunk", "response"):
            return False
        if resp.get("type") == "message" and resp.get("role") == "assistant" and isinstance(resp.get("content"), list):
            return True
        if "stop_reason" in resp and isinstance(resp.get("content"), list):
            return True
        for msg in (req.get("messages") or []):
            if isinstance(msg, dict) and isinstance(msg.get("content"), list):
                for blk in msg["content"]:
                    if isinstance(blk, dict) and blk.get("type") in ("tool_use", "tool_result", "thinking"):
                        return True
        model = str(resp.get("model") or req.get("model") or "").lower()
        if model.startswith("claude") and ("messages" in req or "content" in resp):
            return True
        return False

    if isinstance(obj, dict):
        if isinstance(obj.get("turns"), list) and obj["turns"]:
            return any(isinstance(t, dict) and check_one(t) for t in obj["turns"])
        return check_one(obj)
    if isinstance(obj, list) and obj:
        return any(isinstance(x, dict) and check_one(x) for x in obj)
    return False


def _is_openai(obj: Any) -> bool:
    def check_one(d: dict[str, Any]) -> bool:
        resp = d.get("response") if isinstance(d.get("response"), dict) else d
        req = d.get("request") if isinstance(d.get("request"), dict) else d
        if resp.get("object") in ("chat.completion", "chat.completion.chunk", "response"):
            return True
        if isinstance(resp.get("choices"), list):
            return True
        if isinstance(resp.get("output"), list) and any(
            isinstance(x, dict) and x.get("type") in ("message", "function_call", "reasoning")
            for x in resp["output"]
        ):
            return True
        msgs = req.get("messages")
        if isinstance(msgs, list) and msgs and all(isinstance(m, dict) and "role" in m for m in msgs):
            return True
        return False

    if isinstance(obj, dict):
        if isinstance(obj.get("turns"), list) and obj["turns"]:
            return any(isinstance(t, dict) and check_one(t) for t in obj["turns"])
        if isinstance(obj.get("calls"), list) and obj["calls"]:
            return any(isinstance(t, dict) and check_one(t) for t in obj["calls"])
        return check_one(obj)
    if isinstance(obj, list) and obj:
        if all(isinstance(m, dict) and "role" in m and m.get("role") in ("system", "developer", "user", "assistant", "tool", "function") for m in obj):
            return True
        return any(isinstance(x, dict) and check_one(x) for x in obj)
    return False


def _is_langgraph(obj: Any) -> bool:
    if isinstance(obj, dict):
        if "run_type" in obj and any(k in obj for k in ("child_runs", "children", "inputs", "outputs", "name")):
            return True
        if any(k in obj for k in ("steps", "checkpoints", "nodes")) and any(
            isinstance(obj.get(k), list) for k in ("steps", "checkpoints", "nodes")
        ):
            return True
        if "thread_id" in obj and ("graph" in obj or "steps" in obj or "nodes" in obj):
            return True
    if isinstance(obj, list) and obj and all(isinstance(x, dict) and "run_type" in x for x in obj):
        return True
    return False


def detect_format(source: Any) -> str:
    """Detect the external trace format from parsed JSON data, raw text, or a file path.

    Returns one of ``otel``, ``openai``, ``anthropic``, ``gemini``, ``claude-code``,
    or ``langgraph``. Raises :class:`TraceImportError` when unrecognizable.
    """
    if isinstance(source, Path):
        try:
            text = source.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise TraceImportError(f"cannot read {source}: {exc}") from exc
        data = _parse_input_text(text)
    elif isinstance(source, str):
        data = _parse_input_text(source)
    else:
        data = source

    if _has_otel_spans(data):
        return "otel"
    if _is_gemini(data):
        return "gemini"
    if _is_claude_code(data):
        return "claude-code"
    if _is_anthropic(data):
        return "anthropic"
    if _is_langgraph(data):
        return "langgraph"
    if _is_openai(data):
        return "openai"
    raise TraceImportError(
        "could not auto-detect trace format; pass --format with one of: "
        + ", ".join(f for f in IMPORT_FORMATS if f != "auto")
    )


_IMPORTERS = {
    "otel": import_otel,
    "openai": import_openai,
    "anthropic": import_anthropic,
    "gemini": import_gemini,
    "claude-code": import_claude_code,
    "langgraph": import_langgraph,
}


def import_data(
    data: Any,
    *,
    fmt: str = "auto",
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> tuple[Run, str]:
    """Convert parsed JSON/JSONL *data* into ``(Run, resolved_format)``."""
    fmt_norm = fmt.strip().lower()
    if fmt_norm not in IMPORT_FORMATS:
        raise TraceImportError(f"unknown import format {fmt!r}; expected one of {', '.join(IMPORT_FORMATS)}")
    resolved = detect_format(data) if fmt_norm == "auto" else fmt_norm
    run = _IMPORTERS[resolved](data, run_id=run_id, agent=agent, goal=goal, redactor=redactor)
    return run, resolved


def import_text(
    text: str,
    *,
    fmt: str = "auto",
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> tuple[Run, str]:
    """Parse raw JSON/JSONL *text* and convert into ``(Run, resolved_format)``."""
    data = _parse_input_text(text)
    return import_data(data, fmt=fmt, run_id=run_id, agent=agent, goal=goal, redactor=redactor)


def import_file(
    path: str | Path,
    *,
    fmt: str = "auto",
    output: str | Path | None = None,
    store: Any = None,
    run_id: str | None = None,
    agent: str | None = None,
    goal: str | None = None,
    redactor: Redactor | None = None,
) -> tuple[Run, str, Path | None]:
    """Read *path*, convert to IronTrace v1, and optionally write to *output* and/or *store*.

    Returns ``(run, resolved_format, written_path)``.
    """
    src = Path(path)
    try:
        text = src.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise TraceImportError(f"cannot read {src}: {exc}") from exc
    run, resolved = import_text(text, fmt=fmt, run_id=run_id, agent=agent, goal=goal, redactor=redactor)
    written: Path | None = None
    if output is not None:
        written = dump_run(run, output)
        run.path = written
        if store is not None:
            store.index_run(run, written)
    elif store is not None:
        dest = store.path_for(run.run_id)
        written = dump_run(run, dest)
        run.path = written
        store.index_run(run, written)
    return run, resolved, written
