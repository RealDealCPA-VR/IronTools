"""The recording SDK: :class:`Recorder` writes IronTrace events while an agent runs.

Typical use::

    with Recorder(goal="Total invoices", agent="demo", inputs={"dir": "./inv"},
                  path="runs/r1.jsonl") as rec:

        @rec.tool
        def list_files(path: str) -> list[str]: ...

        llm = rec.wrap_llm(my_model, model="local-7b")
        rec.decision("Need the file list first", options=["list", "guess"], chosen="list")
        files = list_files("./inv")
        rec.state("files_seen", len(files))
        rec.set_outcome({"total": 200.0})

Every event is redacted, serialised as one JSON line and flushed immediately (``fsync``
optional), so a crash leaves a valid prefix of the run. ``run_end`` is inferred from how
the ``with`` block exits.
"""
from __future__ import annotations

import contextlib
import copy
import functools
import hashlib
import inspect
import json
import os
import platform
import sys
import threading
import time
import traceback as _tb
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

from . import __version__
from .redact import Redactor
from .trace import FORMAT_VERSION, Event, Run, estimate_tokens, to_jsonable

F = TypeVar("F", bound=Callable[..., Any])

ABORT_EXCEPTIONS = (KeyboardInterrupt, SystemExit, GeneratorExit)


class FakeClock:
    """Deterministic clock: every reading advances time by ``step`` seconds.

    Pass it as ``clock=`` to make recordings byte-for-byte reproducible. ``advance()``
    simulates work (e.g. a slow tool) without sleeping.
    """

    def __init__(self, start: float = 1766600000.0, step: float = 0.001) -> None:
        self._t = float(start)
        self.step = float(step)
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            t = self._t
            self._t = round(self._t + self.step, 6)
            return round(t, 6)

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._t = round(self._t + float(seconds), 6)

    def sleep(self, seconds: float) -> None:  # drop-in for time.sleep in simulations
        self.advance(seconds)


class IdFactory:
    """Generates span/call ids. Deterministic mode yields ``s1, s2, ... / c1, c2, ...``."""

    def __init__(self, deterministic: bool = False) -> None:
        self.deterministic = deterministic
        self._counters: dict[str, int] = {}
        self._lock = threading.Lock()

    def __call__(self, kind: str) -> str:
        if not self.deterministic:
            return f"{kind}_{uuid.uuid4().hex[:12]}"
        with self._lock:
            n = self._counters.get(kind, 0) + 1
            self._counters[kind] = n
        return f"{kind}{n}"


class _Writer:
    """Append-only JSONL writer that flushes (and optionally fsyncs) every line."""

    def __init__(self, path: Path, fsync: bool = False) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.fsync = fsync
        self._fh = path.open("w", encoding="utf-8", newline="\n")

    def write(self, line: str) -> None:
        self._fh.write(line + "\n")
        self._fh.flush()
        if self.fsync:
            try:
                os.fsync(self._fh.fileno())
            except OSError:  # pragma: no cover - e.g. some network filesystems
                pass

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()


def _bind_args(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    """Map positional/keyword arguments to parameter names for the ``args`` payload."""
    try:
        sig = inspect.signature(fn)
        bound = sig.bind_partial(*args, **kwargs)
    except (TypeError, ValueError):
        out: dict[str, Any] = {}
        if args:
            out["args"] = list(args)
        out.update(kwargs)
        return out
    out = {}
    for name, value in bound.arguments.items():
        if name in ("self", "cls"):
            continue
        param = sig.parameters[name]
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            out.update(value)
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            out[name] = list(value)
        else:
            out[name] = value
    return out


def _truncate(value: Any, limit: int) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"...[truncated {len(value) - limit} chars]"
    if isinstance(value, dict):
        return {k: _truncate(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_truncate(v, limit) for v in value]
    return value


def _llm_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        for key in ("text", "response", "content", "output", "completion"):
            if key in result:
                val = result[key]
                return val if isinstance(val, str) else json.dumps(to_jsonable(val), ensure_ascii=False)
        return json.dumps(to_jsonable(result), ensure_ascii=False)
    for attr in ("text", "content", "response"):
        val = getattr(result, attr, None)
        if isinstance(val, str):
            return val
    return str(result)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _llm_tokens(result: Any, prompt: Any, text: str) -> tuple[int, int]:
    tin = tout = None
    src = result if isinstance(result, dict) else getattr(result, "__dict__", {})
    usage = src.get("usage") if isinstance(src, dict) else None
    usage_dict = usage if isinstance(usage, dict) else getattr(usage, "__dict__", {})
    for d in (src, usage_dict):
        if not isinstance(d, dict):
            continue
        for k in ("tokens_in", "input_tokens", "prompt_tokens"):
            if _is_int(d.get(k)):
                tin = d[k]
        for k in ("tokens_out", "output_tokens", "completion_tokens"):
            if _is_int(d.get(k)):
                tout = d[k]
    if tin is None:
        tin = estimate_tokens(prompt)
    if tout is None:
        tout = estimate_tokens(text)
    return int(tin), int(tout)


class Span:
    """Handle returned by :meth:`Recorder.span`; ``attrs`` may be updated inside the block."""

    def __init__(self, span_id: str, name: str, attrs: dict[str, Any]) -> None:
        self.span_id = span_id
        self.name = name
        self.attrs = attrs
        self.ok = True


class Recorder:
    """Records one agent run as IronTrace.

    Parameters
    ----------
    goal, agent, inputs:
        written into ``run_start``.
    path:
        output ``.jsonl`` file. If omitted and ``store`` is given the store chooses the
        path; if both are omitted the run is kept in memory only (``rec.events``).
    store:
        a :class:`~flight_recorder.storage.RunStore`; the run is indexed on close.
    run_id:
        explicit run id. Default: time-based unique id (or a content hash when
        ``deterministic``).
    redactor:
        a :class:`~flight_recorder.redact.Redactor`; default redacts common secrets.
        Pass ``Redactor.disabled()`` to turn redaction off.
    clock:
        callable returning epoch seconds. ``FakeClock`` gives reproducible files.
    deterministic:
        sequential span/call ids and a hash-based run id (use with ``FakeClock``).
    fsync:
        ``os.fsync`` after every event (slower, survives power loss).
    max_field_chars:
        truncate very long strings inside payloads.
    capture_tracebacks:
        include formatted tracebacks in ``error`` events.
    """

    def __init__(
        self,
        goal: str = "",
        agent: str = "agent",
        inputs: dict[str, Any] | None = None,
        *,
        path: str | Path | None = None,
        store: Any = None,
        run_id: str | None = None,
        redactor: Redactor | None = None,
        clock: Callable[[], float] | None = None,
        deterministic: bool = False,
        ids: Callable[[str], str] | None = None,
        env: dict[str, Any] | None = None,
        capture_env: bool = True,
        fsync: bool = False,
        max_field_chars: int | None = None,
        capture_tracebacks: bool = True,
    ) -> None:
        self.goal = goal
        self.agent = agent
        self.inputs = dict(inputs or {})
        self.redactor = redactor if redactor is not None else Redactor()
        self.clock: Callable[[], float] = clock or time.time
        self._timer: Callable[[], float] = clock or time.perf_counter
        self.deterministic = deterministic
        self.ids = ids or IdFactory(deterministic=deterministic)
        self.max_field_chars = max_field_chars
        self.capture_tracebacks = capture_tracebacks
        self.store = store
        self.run_id = run_id or self._default_run_id()
        if path is None and store is not None:
            path = store.path_for(self.run_id)
        self.path: Path | None = Path(path) if path is not None else None
        self.fsync = fsync
        self._env = dict(env or {})
        self.capture_env = capture_env

        self.events: list[Event] = []
        self._seq = 0
        self._writer: _Writer | None = None
        self._lock = threading.RLock()
        self._local = threading.local()
        self._state: dict[str, Any] = {}
        self._started = False
        self._ended = False
        self._outcome: Any = None
        self._summary: str | None = None
        self._forced_status: str | None = None
        self._seen_exc: set[int] = set()

    @property
    def _usage_override(self) -> tuple[int, int] | None:
        return getattr(self._local, "usage_override", None)

    @_usage_override.setter
    def _usage_override(self, value: tuple[int, int] | None) -> None:
        self._local.usage_override = value

    # ------------------------------------------------------------------ ids
    def _default_run_id(self) -> str:
        if self.deterministic:
            blob = json.dumps(
                {"goal": self.goal, "agent": self.agent, "inputs": to_jsonable(self.inputs)},
                sort_keys=True,
            )
            return "run-" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:10]
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(self.clock()))
        return f"{stamp}-{uuid.uuid4().hex[:8]}"

    # ------------------------------------------------------------ lifecycle
    def __enter__(self) -> "Recorder":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        if self._ended:
            return False
        if exc is not None:
            if id(exc) not in self._seen_exc:
                self._record_exception(exc, context={"where": "run"})
            status = "aborted" if isinstance(exc, ABORT_EXCEPTIONS) else "failure"
            summary = f"{type(exc).__name__}: {exc}"
            self.end(status=status, summary=self._summary or summary)
        else:
            self.end()
        return False

    def start(self) -> Event:
        """Write ``run_start`` (called automatically by ``with`` or the first event)."""
        with self._lock:
            if self._started:
                return self.events[0]
            self._started = True
            if self.path is not None:
                self._writer = _Writer(self.path, fsync=self.fsync)
            data: dict[str, Any] = {"goal": self.goal, "agent": self.agent, "inputs": to_jsonable(self.inputs)}
            env = dict(self._env)
            if self.capture_env:
                env.setdefault("python", platform.python_version())
                env.setdefault("platform", sys.platform)
                env.setdefault("recorder", f"flight_recorder/{__version__}")
            if env:
                data["env"] = to_jsonable(env)
            try:
                return self._emit_locked("run_start", data, None, None)
            except BaseException:
                self._started = False
                if self._writer is not None:
                    self._writer.close()
                    self._writer = None
                raise

    def end(self, status: str | None = None, outcome: Any = None, summary: str | None = None) -> Event | None:
        """Write ``run_end`` and close the file. Idempotent."""
        with self._lock:
            if self._ended:
                return None
            if not self._started:
                self.start()
            if outcome is not None:
                self._outcome = outcome
            if summary is not None:
                self._summary = summary
            final = status or self._forced_status or "success"
            if final not in ("success", "failure", "aborted"):
                raise ValueError(f"invalid run status {final!r}")
            data: dict[str, Any] = {"status": final, "outcome": to_jsonable(self._outcome)}
            if self._summary:
                data["summary"] = self._summary
            ev = self._emit_locked("run_end", data, None, None)
            self._ended = True
            if self._writer is not None:
                self._writer.close()
            if self.store is not None and self.path is not None:
                try:
                    self.store.index_path(self.path)
                except Exception:  # pragma: no cover - indexing must never break the agent
                    pass
            return ev

    close = end

    @property
    def ended(self) -> bool:
        return self._ended

    def set_outcome(self, outcome: Any, summary: str | None = None) -> None:
        """Set the value written in ``run_end.outcome``."""
        self._outcome = outcome
        if summary is not None:
            self._summary = summary

    def fail(self, reason: str, outcome: Any = None) -> None:
        """Mark the run as failed without raising (``run_end.status = "failure"``)."""
        self._forced_status = "failure"
        self._summary = reason
        if outcome is not None:
            self._outcome = outcome

    def abort(self, reason: str) -> None:
        self._forced_status = "aborted"
        self._summary = reason

    def run(self, agent_fn: Callable[["Recorder", dict[str, Any]], Any]) -> Any:
        """Run ``agent_fn(recorder, inputs)`` inside this recorder; its return value is the outcome."""
        with self:
            outcome = agent_fn(self, copy.deepcopy(self.inputs))
            if self._outcome is None:
                self.set_outcome(outcome)
            return outcome

    def to_run(self) -> Run:
        return Run(events=list(self.events), path=self.path, truncated=not self._ended)

    # --------------------------------------------------------------- emit
    def _clean(self, data: dict[str, Any]) -> dict[str, Any]:
        cleaned = to_jsonable(data)
        cleaned = self.redactor.redact(cleaned)
        if self.max_field_chars:
            cleaned = _truncate(cleaned, self.max_field_chars)
        return cleaned

    def _emit_locked(self, type_: str, data: dict[str, Any], span_id: str | None, parent_id: str | None) -> Event:
        ev = Event(
            run_id=self.run_id,
            seq=self._seq,
            ts=round(float(self.clock()), 6),
            type=type_,
            data=self._clean(data),
            span_id=span_id,
            parent_id=parent_id,
            v=FORMAT_VERSION,
        )
        self._seq += 1
        self.events.append(ev)
        if self._writer is not None:
            self._writer.write(ev.to_json())
        return ev

    def emit(self, type_: str, data: dict[str, Any], *, span_id: str | None = None, parent_id: str | None = None) -> Event:
        """Emit a raw event (parent defaults to the current span)."""
        with self._lock:
            if self._ended:
                raise RuntimeError("recorder already ended")
            if not self._started:
                self.start()
            if parent_id is None:
                parent_id = self.current_span
            return self._emit_locked(type_, data, span_id, parent_id)

    # -------------------------------------------------------------- spans
    def _stack(self) -> list[str]:
        st = getattr(self._local, "stack", None)
        if st is None:
            st = []
            self._local.stack = st
        return st

    @property
    def current_span(self) -> str | None:
        st = self._stack()
        return st[-1] if st else None

    @contextlib.contextmanager
    def span(self, name: str, /, **attrs: Any) -> Iterator[Span]:
        """Group the events emitted inside the block under a named span."""
        sid = self.ids("span")
        handle = Span(sid, name, dict(attrs))
        data: dict[str, Any] = {"name": name}
        if attrs:
            data["attrs"] = attrs
        self.emit("span_start", data, span_id=sid)
        parent = self.current_span
        self._stack().append(sid)
        t0 = self._timer()
        err: BaseException | None = None
        try:
            yield handle
        except BaseException as exc:
            err = exc
            handle.ok = False
            raise
        finally:
            self._stack().pop()
            end: dict[str, Any] = {"name": name, "ok": handle.ok and err is None,
                                   "duration_ms": round((self._timer() - t0) * 1000.0, 3)}
            if err is not None:
                end["error"] = f"{type(err).__name__}: {err}"
            if handle.attrs != attrs:
                end["attrs"] = handle.attrs
            if not self._ended:
                self.emit("span_end", end, span_id=sid, parent_id=parent)

    # -------------------------------------------------------------- tools
    def tool(self, fn: F | None = None, *, name: str | None = None) -> Any:
        """Decorator recording each call as ``tool_call`` + ``tool_result``.

        Usable bare (``@rec.tool``) or with options (``@rec.tool(name="search")``).
        """

        def decorate(f: F) -> F:
            tool_name = name or getattr(f, "__name__", "tool")

            @functools.wraps(f)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                return self.call_tool(tool_name, f, *args, **kwargs)

            wrapper.__flight_recorder_tool__ = tool_name  # type: ignore[attr-defined]
            return wrapper  # type: ignore[return-value]

        if fn is not None and callable(fn):
            return decorate(fn)
        if isinstance(fn, str):  # @rec.tool("name")
            name = fn
        return decorate

    def wrap_tools(self, tools: dict[str, Callable[..., Any]]) -> dict[str, Callable[..., Any]]:
        """Wrap a ``name -> function`` registry; returns a new dict of recorded tools."""
        return {n: self.tool(f, name=n) for n, f in tools.items()}

    def call_tool(self, tool_name: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        argdict = _bind_args(fn, args, kwargs)
        call_id = self.ids("call")
        sid = self.ids("span")
        parent = self.current_span
        self.emit("tool_call", {"tool": tool_name, "args": argdict, "call_id": call_id}, span_id=sid, parent_id=parent)
        self._stack().append(sid)
        t0 = self._timer()
        try:
            result = self._execute_tool(tool_name, fn, args, kwargs, argdict)
        except BaseException as exc:
            latency = round((self._timer() - t0) * 1000.0, 3)
            self._stack().pop()
            self.emit(
                "tool_result",
                {"call_id": call_id, "ok": False, "output": None,
                 "error": f"{type(exc).__name__}: {exc}", "latency_ms": latency},
                span_id=sid, parent_id=parent,
            )
            if not isinstance(exc, ABORT_EXCEPTIONS) and id(exc) not in self._seen_exc:
                self._record_exception(exc, context={"tool": tool_name, "call_id": call_id}, span_id=sid, parent_id=parent)
            raise
        latency = round((self._timer() - t0) * 1000.0, 3)
        self._stack().pop()
        self.emit(
            "tool_result",
            {"call_id": call_id, "ok": True, "output": result, "latency_ms": latency},
            span_id=sid, parent_id=parent,
        )
        return result

    def _execute_tool(self, tool_name: str, fn: Callable[..., Any], args: tuple[Any, ...],
                      kwargs: dict[str, Any], argdict: dict[str, Any]) -> Any:
        """Hook overridden by the replayer."""
        return fn(*args, **kwargs)

    # ---------------------------------------------------------------- LLM
    def wrap_llm(self, fn: Callable[..., Any], *, model: str = "unknown") -> Callable[..., Any]:
        """Wrap an LLM callable ``fn(prompt, **kw)`` so each call becomes an ``llm_call`` event.

        ``fn`` may return a string, a dict (``text``/``response``/``content`` plus optional
        ``tokens_in``/``tokens_out`` or a ``usage`` dict) or an object with ``.text``.
        Token counts are estimated when the callable does not report them.
        """

        @functools.wraps(fn)
        def wrapper(prompt: Any, **kwargs: Any) -> Any:
            return self.call_llm(fn, prompt, model=kwargs.pop("model", model), **kwargs)

        wrapper.__flight_recorder_llm__ = model  # type: ignore[attr-defined]
        return wrapper

    def call_llm(self, fn: Callable[..., Any], prompt: Any, *, model: str = "unknown", **kwargs: Any) -> Any:
        sid = self.ids("span")
        parent = self.current_span
        self._stack().append(sid)
        t0 = self._timer()
        try:
            result = self._execute_llm(fn, prompt, model, kwargs)
        except BaseException as exc:
            self._stack().pop()
            if not isinstance(exc, ABORT_EXCEPTIONS):
                self._record_exception(
                    exc, context={"model": model, "prompt": to_jsonable(prompt)}, span_id=sid, parent_id=parent
                )
            raise
        latency = round((self._timer() - t0) * 1000.0, 3)
        self._stack().pop()
        text = _llm_text(result)
        tin, tout = _llm_tokens(result, prompt, text)
        if self._usage_override is not None:
            tin, tout = self._usage_override
            self._usage_override = None
        data: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "response": text,
            "tokens_in": tin,
            "tokens_out": tout,
            "latency_ms": latency,
        }
        if "temperature" in kwargs:
            data["temperature"] = kwargs["temperature"]
        self.emit("llm_call", data, span_id=sid, parent_id=parent)
        return result

    def _execute_llm(self, fn: Callable[..., Any], prompt: Any, model: str, kwargs: dict[str, Any]) -> Any:
        """Hook overridden by the replayer."""
        return fn(prompt, **kwargs)

    # ---------------------------------------------------- other event types
    def decision(self, thought: str, options: list[str] | None = None, chosen: str | None = None,
                 **extra: Any) -> Event:
        data: dict[str, Any] = {"thought": thought}
        if options is not None:
            data["options"] = list(options)
        if chosen is not None:
            data["chosen"] = chosen
        data.update(extra)
        return self.emit("decision", data)

    def state(self, key: str, after: Any, *, before: Any = ...) -> Event:
        """Record a state change; ``before`` defaults to the last value recorded for ``key``."""
        with self._lock:
            if self._ended:
                raise RuntimeError("recorder already ended")
            prev = self._state.get(key) if before is ... else before
            ev = self.emit("state_change", {"key": key, "before": prev, "after": after})
            self._state[key] = copy.deepcopy(to_jsonable(after))
            return ev

    def get_state(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._state.get(key, default))

    def observe(self, source: str, content: Any) -> Event:
        return self.emit("observation", {"source": source, "content": content})

    def error(self, kind: str, message: str, *, traceback: str | None = None,
              context: dict[str, Any] | None = None) -> Event:
        data: dict[str, Any] = {"kind": kind, "message": message}
        if traceback:
            data["traceback"] = traceback
        if context:
            data["context"] = context
        return self.emit("error", data)

    def exception(self, exc: BaseException, context: dict[str, Any] | None = None) -> Event:
        """Record a caught exception as an ``error`` event (the run continues)."""
        return self._record_exception(exc, context=context)

    def _record_exception(self, exc: BaseException, *, context: dict[str, Any] | None = None,
                          span_id: str | None = None, parent_id: str | None = None) -> Event:
        self._seen_exc.add(id(exc))
        data: dict[str, Any] = {"kind": type(exc).__name__, "message": str(exc)}
        if self.capture_tracebacks:
            data["traceback"] = "".join(_tb.format_exception(type(exc), exc, exc.__traceback__))
        if context:
            data["context"] = context
        return self.emit("error", data, span_id=span_id, parent_id=parent_id)
