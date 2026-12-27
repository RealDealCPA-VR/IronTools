"""Deterministic replay ("cassette").

A :class:`Replayer` is a :class:`~flight_recorder.recorder.Recorder` whose wrapped tools
and LLM callables are *served from a recording* instead of being executed. The agent
function runs again, unchanged, and every tool/LLM interaction is compared with the
recorded one, in order:

* **strict** mode raises :class:`DivergenceError` at the first mismatch (different kind of
  call, different tool, different arguments, different prompt, or a call beyond the end
  of the recording);
* **lenient** mode records the divergence and keeps going: it skips ahead to a later
  matching interaction, serves the recorded result for the same tool despite changed
  arguments, or (with ``live_fallback``) executes the real function.

The replay itself is recorded (in memory or to ``path``), so the replayed run can be
diffed against the original.
"""
from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .recorder import FakeClock, Recorder
from .redact import Redactor
from .trace import Event, Run, load_run, short

MODES = ("strict", "lenient")


@dataclass
class Interaction:
    """One recorded tool call (with its result) or LLM call."""

    kind: str  # "tool" | "llm"
    seq: int
    name: str  # tool name or model
    payload: Any  # tool args or prompt
    result: Event | None
    consumed: bool = False

    def describe(self) -> str:
        if self.kind == "tool":
            return f"tool {self.name}({short(self.payload, 50)})"
        return f"llm {self.name} prompt={short(self.payload, 50)}"


@dataclass
class Divergence:
    """A point where the replayed agent did something the recording did not."""

    kind: str
    recorded_seq: int | None
    replay_seq: int | None
    expected: str | None
    actual: str | None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "recorded_seq": self.recorded_seq,
            "replay_seq": self.replay_seq,
            "expected": self.expected,
            "actual": self.actual,
            "detail": self.detail,
        }

    def __str__(self) -> str:
        where = f"recorded seq {self.recorded_seq}" if self.recorded_seq is not None else "past end of recording"
        msg = f"{self.kind} at {where}"
        if self.expected:
            msg += f": expected {self.expected}"
        if self.actual:
            msg += f", got {self.actual}"
        if self.detail:
            msg += f" ({self.detail})"
        return msg


class DivergenceError(RuntimeError):
    """Raised (strict mode, or when nothing can be served) on divergence."""

    def __init__(self, divergence: Divergence) -> None:
        super().__init__(str(divergence))
        self.divergence = divergence


class ReplayedToolError(RuntimeError):
    """Re-raised when the recorded tool call failed with a non-builtin exception type."""


@dataclass
class ReplayReport:
    source_run_id: str
    mode: str
    interactions: int
    matched: int
    divergences: list[Divergence] = field(default_factory=list)
    recorded_status: str = ""
    replay_status: str = ""
    recorded_outcome: Any = None
    replay_outcome: Any = None
    live_calls: int = 0
    replay_run: Run | None = None

    @property
    def outcome_match(self) -> bool:
        return self.recorded_outcome == self.replay_outcome

    @property
    def status_match(self) -> bool:
        return self.recorded_status == self.replay_status

    @property
    def first_divergence(self) -> Divergence | None:
        if not self.divergences:
            return None
        with_seq = [d for d in self.divergences if d.recorded_seq is not None]
        if with_seq:
            return min(with_seq, key=lambda d: d.recorded_seq)  # type: ignore[arg-type, return-value]
        return self.divergences[0]

    @property
    def first_divergence_seq(self) -> int | None:
        d = self.first_divergence
        return d.recorded_seq if d else None

    @property
    def ok(self) -> bool:
        return not self.divergences and self.outcome_match and self.status_match

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_run_id": self.source_run_id,
            "mode": self.mode,
            "ok": self.ok,
            "interactions": self.interactions,
            "matched": self.matched,
            "live_calls": self.live_calls,
            "first_divergence_seq": self.first_divergence_seq,
            "divergences": [d.to_dict() for d in self.divergences],
            "recorded_status": self.recorded_status,
            "replay_status": self.replay_status,
            "status_match": self.status_match,
            "outcome_match": self.outcome_match,
            "recorded_outcome": self.recorded_outcome,
            "replay_outcome": self.replay_outcome,
        }

    def render(self) -> str:
        lines = [
            f"replay of {self.source_run_id} ({self.mode} mode): {'OK' if self.ok else 'DIVERGED'}",
            f"  interactions matched: {self.matched}/{self.interactions}"
            + (f"  live calls: {self.live_calls}" if self.live_calls else ""),
            f"  status:  recorded={self.recorded_status} replay={self.replay_status}"
            + ("" if self.status_match else "  <-- differs"),
            f"  outcome: {'match' if self.outcome_match else 'differs'}",
        ]
        if not self.outcome_match:
            lines.append(f"    recorded: {short(self.recorded_outcome, 100)}")
            lines.append(f"    replay:   {short(self.replay_outcome, 100)}")
        if self.divergences:
            if self.first_divergence_seq is not None:
                lines.append(f"  first divergence at recorded seq {self.first_divergence_seq}")
            else:
                lines.append("  first divergence past end of recording")
            missing = [d for d in self.divergences if d.kind == "missing_call"]
            others = [d for d in self.divergences if d.kind != "missing_call"]
            for d in others:
                lines.append(f"  - {d}")
            for d in missing[:3]:
                lines.append(f"  - {d}")
            if len(missing) > 3:
                lines.append(f"  - ... and {len(missing) - 3} more recorded calls never made by the replay")
        return "\n".join(lines)


def _builtin_exception(error: str | None) -> BaseException:
    text = error or "recorded tool failure"
    kind, sep, msg = text.partition(": ")
    exc_type = getattr(builtins, kind, None)
    if isinstance(exc_type, type) and issubclass(exc_type, Exception) and (sep or not msg):
        try:
            if not msg:
                return exc_type()
            if exc_type is KeyError:
                try:
                    unquoted = ast.literal_eval(msg)
                except (SyntaxError, ValueError):
                    unquoted = msg
                return KeyError(unquoted)
            return exc_type(msg)
        except Exception:  # pragma: no cover - exotic constructors
            pass
    return ReplayedToolError(text)


class Replayer(Recorder):
    """Re-run an agent with tools/LLMs served from a recorded run.

    Parameters
    ----------
    source:
        a :class:`Run` or path to an IronTrace file.
    mode:
        ``"strict"`` (raise at first divergence) or ``"lenient"`` (record and continue).
    live_fallback:
        in lenient mode, execute the real tool/LLM when nothing recorded can be served.
    llm_result:
        builds the value returned to the agent from a recorded ``llm_call`` event
        (default: the response text).
    path:
        optional file to record the replayed run into.
    """

    def __init__(
        self,
        source: Run | str | Path,
        *,
        mode: str = "strict",
        live_fallback: bool = False,
        llm_result: Callable[[Event], Any] | None = None,
        path: str | Path | None = None,
        redactor: Redactor | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        run = source if isinstance(source, Run) else load_run(source)
        self.source = run
        super().__init__(
            goal=run.goal,
            agent=run.agent,
            inputs=run.inputs,
            path=path,
            run_id=f"{run.run_id}-replay",
            redactor=redactor,
            clock=clock or FakeClock(start=run.started),
            deterministic=True,
            capture_env=False,
            env={"replay_of": run.run_id, "replay_mode": mode},
        )
        self.mode = mode
        self.live_fallback = live_fallback
        self.llm_result = llm_result or (lambda ev: ev.data.get("response", ""))
        self.tape = self._build_tape(run)
        self._pos = 0
        self.divergences: list[Divergence] = []
        self.matched = 0
        self.live_calls = 0

    # ------------------------------------------------------------- tape
    @staticmethod
    def _build_tape(run: Run) -> list[Interaction]:
        results = run.results_by_call_id()
        tape: list[Interaction] = []
        for ev in run.events:
            if ev.type == "tool_call":
                tape.append(Interaction("tool", ev.seq, str(ev.data.get("tool")), ev.data.get("args", {}),
                                        results.get(str(ev.data.get("call_id")))))
            elif ev.type == "llm_call":
                tape.append(Interaction("llm", ev.seq, str(ev.data.get("model")), ev.data.get("prompt"), ev))
        return tape

    @property
    def remaining(self) -> list[Interaction]:
        return [i for i in self.tape if not i.consumed]

    def _normalize(self, payload: Any) -> Any:
        return self._clean({"x": payload})["x"]

    def _matches(self, item: Interaction, kind: str, name: str, payload: Any) -> bool:
        return (not item.consumed and item.kind == kind and item.name == name and item.payload == payload)

    def _diverge(self, div: Divergence, *, fatal: bool) -> None:
        self.divergences.append(div)
        if fatal:
            raise DivergenceError(div)

    def _next(self) -> Interaction | None:
        while self._pos < len(self.tape) and self.tape[self._pos].consumed:
            self._pos += 1
        return self.tape[self._pos] if self._pos < len(self.tape) else None

    def _consume(self, item: Interaction) -> None:
        item.consumed = True
        self.matched += 1

    def _lookup(self, kind: str, name: str, payload: Any, describe: str) -> Interaction | None:
        """Find the recorded interaction to serve, recording divergences. None → go live."""
        expected = self._next()
        replay_seq = self._seq - 1 if kind == "tool" else self._seq
        if expected is not None and self._matches(expected, kind, name, payload):
            self._consume(expected)
            self._pos += 1
            return expected

        # classify the mismatch against the expected (next unused) interaction
        if expected is None:
            div = Divergence("extra_call", None, replay_seq, None, describe, "recording exhausted")
        elif expected.kind != kind:
            div = Divergence("different_kind", expected.seq, replay_seq, expected.describe(), describe)
        elif expected.name != name:
            div = Divergence("different_tool" if kind == "tool" else "different_model",
                             expected.seq, replay_seq, expected.describe(), describe)
        else:
            what = "args" if kind == "tool" else "prompt"
            div = Divergence(f"different_{what}", expected.seq, replay_seq, expected.describe(), describe,
                             _payload_delta(expected.payload, payload))
        if self.mode == "strict":
            self._diverge(div, fatal=True)

        # lenient: 1) an exact, still-unused match anywhere on the tape (ahead first, then
        #    behind, which covers re-ordered calls). Calls jumped over stay available and are
        #    reported as missing only if they are never made.
        order = list(range(self._pos, len(self.tape))) + list(range(0, self._pos))
        for j in order:
            cand = self.tape[j]
            if self._matches(cand, kind, name, payload):
                self.divergences.append(Divergence(
                    "out_of_order", expected.seq if expected is not None else cand.seq, replay_seq,
                    expected.describe() if expected is not None else None, describe,
                    f"served recorded seq {cand.seq}"))
                self._consume(cand)
                if j >= self._pos:
                    self._pos = j + 1
                return cand
        self.divergences.append(div)
        # 2) live execution if allowed
        if self.live_fallback:
            return None
        # 3) same tool/model, different payload -> serve recorded result
        if expected is not None and expected.kind == kind and expected.name == name:
            self._consume(expected)
            self._pos += 1
            return expected
        # 4) nothing to serve
        raise DivergenceError(div)

    # ----------------------------------------------------------- hooks
    def _execute_tool(self, tool_name: str, fn: Callable[..., Any], args: tuple[Any, ...],
                      kwargs: dict[str, Any], argdict: dict[str, Any]) -> Any:
        payload = self._normalize(argdict)
        item = self._lookup("tool", tool_name, payload, f"tool {tool_name}({short(payload, 50)})")
        if item is None:
            self.live_calls += 1
            return fn(*args, **kwargs)
        res = item.result
        if res is None:
            self._diverge(
                Divergence(
                    "missing_result", item.seq, self._seq - 1, item.describe(), None,
                    "recording has no tool_result for this call",
                ),
                fatal=True,
            )
            raise AssertionError("unreachable")  # pragma: no cover
        if res.data.get("ok", True):
            return res.data.get("output")
        raise _builtin_exception(res.data.get("error"))

    def _execute_llm(self, fn: Callable[..., Any], prompt: Any, model: str, kwargs: dict[str, Any]) -> Any:
        payload = self._normalize(prompt)
        item = self._lookup("llm", model, payload, f"llm {model} prompt={short(payload, 50)}")
        if item is None:
            self.live_calls += 1
            return fn(prompt, **kwargs)
        ev = item.result
        assert ev is not None
        self._usage_override = (int(ev.data.get("tokens_in", 0) or 0), int(ev.data.get("tokens_out", 0) or 0))
        return self.llm_result(ev)

    # ----------------------------------------------------------- report
    def report(self) -> ReplayReport:
        divs = list(self.divergences)
        flagged = {d.recorded_seq for d in divs if d.recorded_seq is not None}
        for item in self.tape:
            if not item.consumed and item.seq not in flagged:
                divs.append(Divergence("missing_call", item.seq, None, item.describe(), None,
                                       "recorded call never made by replay"))
        replay_run = self.to_run()
        return ReplayReport(
            source_run_id=self.source.run_id,
            mode=self.mode,
            interactions=len(self.tape),
            matched=self.matched,
            divergences=divs,
            recorded_status=self.source.status,
            replay_status=replay_run.status,
            recorded_outcome=self.source.outcome,
            replay_outcome=replay_run.outcome,
            live_calls=self.live_calls,
            replay_run=replay_run,
        )


def _string_delta(a: str, b: str) -> str:
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    lo = max(0, i - 8)
    return f"first difference at char {i}: {short(a[lo:i + 24], 40)} -> {short(b[lo:i + 24], 40)}"


def _payload_delta(expected: Any, actual: Any) -> str:
    if isinstance(expected, str) and isinstance(actual, str):
        return _string_delta(expected, actual)
    if isinstance(expected, dict) and isinstance(actual, dict):
        parts = []
        for k in sorted(set(expected) | set(actual)):
            if expected.get(k, "<missing>") != actual.get(k, "<missing>"):
                parts.append(f"{k}: {short(expected.get(k, '<missing>'), 30)} -> {short(actual.get(k, '<missing>'), 30)}")
        return "; ".join(parts)
    return f"{short(expected, 40)} -> {short(actual, 40)}"


def replay(
    source: Run | str | Path,
    agent_fn: Callable[[Recorder, dict[str, Any]], Any],
    *,
    mode: str = "strict",
    live_fallback: bool = False,
    path: str | Path | None = None,
    redactor: Redactor | None = None,
    llm_result: Callable[[Event], Any] | None = None,
) -> ReplayReport:
    """Replay ``agent_fn(recorder, inputs)`` against a recording and return a report.

    Exceptions raised by the agent (including :class:`DivergenceError`) are captured in
    the replayed run's ``run_end`` and do not propagate.
    """
    rep = Replayer(source, mode=mode, live_fallback=live_fallback, path=path, redactor=redactor,
                   llm_result=llm_result)
    try:
        rep.run(agent_fn)
    except Exception:
        pass
    return rep.report()
