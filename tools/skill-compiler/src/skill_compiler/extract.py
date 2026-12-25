"""Turn IronTrace runs into flat lists of program steps, rejecting unusable runs."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .trace import Event, Run
from .values import norm

LLM_TOOL = "llm"


@dataclass
class RawStep:
    """One tool (or LLM) invocation observed in a trace."""

    tool: str
    args: dict[str, Any]
    output: Any
    seq: int
    kind: str = "tool"  # tool | llm
    model: str | None = None
    note: str | None = None  # the agent's most recent decision before this step

    @property
    def sig(self) -> str:
        return self.tool


@dataclass
class TraceSteps:
    run: Run
    steps: list[RawStep]
    dropped_failed: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.run.label

    @property
    def inputs(self) -> dict[str, Any]:
        return norm(self.run.inputs)

    @property
    def outcome(self) -> Any:
        return norm(self.run.outcome)


def rejection_reasons(run: Run, *, include_llm: bool = True) -> list[str]:
    """Why a run cannot be used as a skill source (empty list = usable)."""
    reasons: list[str] = []
    if run.truncated or run.end is None:
        reasons.append("trace is truncated (no run_end)")
    elif run.status != "success":
        summary = run.end.data.get("summary") if run.end else None
        reasons.append(f"run status is {run.status!r}" + (f" ({summary})" if summary else ""))
    calls = [e for e in run.events if e.type == "tool_call"]
    llm = [e for e in run.events if e.type == "llm_call"] if include_llm else []
    if not calls and not llm:
        reasons.append("run contains no tool calls")
    return reasons


def extract_steps(run: Run, *, include_llm: bool = True) -> TraceSteps:
    """Ordered tool/LLM steps of a run. Failed tool calls the agent recovered from are dropped."""
    by_call_id: dict[str, deque[Event]] = {}
    by_span_id: dict[str, deque[Event]] = {}
    for ev in run.events:
        if ev.type != "tool_result":
            continue
        cid = ev.data.get("call_id")
        if cid is not None:
            by_call_id.setdefault(str(cid), deque()).append(ev)
        elif ev.span_id is not None:
            by_span_id.setdefault(str(ev.span_id), deque()).append(ev)
    steps: list[RawStep] = []
    dropped = 0
    warnings: list[str] = []
    last_note: str | None = None
    for ev in run.events:
        if ev.type == "decision":
            last_note = str(ev.data.get("thought", "")) or None
        elif ev.type == "tool_call":
            cid = ev.data.get("call_id")
            res: Event | None = None
            if cid is not None:
                q = by_call_id.get(str(cid))
                res = q.popleft() if q else None
            elif ev.span_id is not None:
                q = by_span_id.get(str(ev.span_id))
                res = q.popleft() if q else None
            if res is None:
                warnings.append(f"seq {ev.seq}: tool_call without tool_result dropped")
                dropped += 1
                continue
            if not res.data.get("ok", True):
                dropped += 1
                continue
            tool_name = ev.data.get("tool")
            if not isinstance(tool_name, str) or not tool_name:
                warnings.append(f"seq {ev.seq}: tool_call with missing/empty tool name dropped")
                dropped += 1
                continue
            args = ev.data.get("args") if isinstance(ev.data.get("args"), dict) else {}
            steps.append(RawStep(tool_name, norm(args), norm(res.data.get("output")), ev.seq,
                                 note=last_note))
            last_note = None
        elif ev.type == "llm_call" and include_llm:
            steps.append(RawStep(LLM_TOOL, {"prompt": norm(ev.data.get("prompt"))}, norm(ev.data.get("response")),
                                 ev.seq, kind="llm", model=str(ev.data.get("model", "")) or None, note=last_note))
            last_note = None
    if dropped:
        warnings.append(f"{dropped} failed or unanswered tool call(s) ignored (the run recovered)")
    return TraceSteps(run, steps, dropped, warnings)
