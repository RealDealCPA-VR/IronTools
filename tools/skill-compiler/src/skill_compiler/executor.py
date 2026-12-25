"""Program interpreter, mock tools built from recorded results, and the trace self-check."""
from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from .extract import TraceSteps
from .program import LoopSpec, Program, StepSpec
from .values import Context, EvalError, evaluate, norm, same, truthy


class SkillRuntimeError(Exception):
    """Raised by the interpreter for bad parameters or missing tools."""


class MockMismatch(AssertionError):
    """A call made by the skill differs from the recorded call sequence."""


class MockTools(Mapping):
    """A tool registry that replays a recorded call sequence and checks every call."""

    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.expected = list(calls)
        self.pos = 0
        self.made: list[dict[str, Any]] = []

    def __getitem__(self, name: str) -> Callable[..., Any]:
        if not any(c["tool"] == name for c in self.expected):
            raise KeyError(name)

        def tool(**kwargs: Any) -> Any:
            return self._call(name, kwargs)

        return tool

    def __iter__(self) -> Iterator[str]:
        return iter(sorted({c["tool"] for c in self.expected}))

    def __len__(self) -> int:
        return len({c["tool"] for c in self.expected})

    def _call(self, name: str, kwargs: dict[str, Any]) -> Any:
        args = norm(kwargs)
        if self.pos >= len(self.expected):
            raise MockMismatch(f"unexpected extra call #{self.pos}: {name}({args})")
        exp = self.expected[self.pos]
        if exp["tool"] != name or not same(exp["args"], args):
            raise MockMismatch(
                f"call #{self.pos}: expected {exp['tool']}({exp['args']}), got {name}({args})"
            )
        self.pos += 1
        self.made.append({"tool": name, "args": args})
        if exp.get("ok", True) is False:
            raise RuntimeError(exp.get("error") or "recorded tool failure")
        return copy.deepcopy(exp.get("output"))

    @property
    def remaining(self) -> list[dict[str, Any]]:
        return self.expected[self.pos:]


def prepare_params(program: Program, params: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(params)
    missing = [p.name for p in program.parameters if p.required and out.get(p.name) is None]
    if missing:
        raise SkillRuntimeError(f"missing required parameter(s): {', '.join(missing)}")
    for p in program.parameters:
        if p.name not in out:
            out[p.name] = p.default
    return out


def _call(tools: Mapping[str, Callable[..., Any]], step: StepSpec, ctx: Context) -> Any:
    try:
        fn = tools[step.tool]
    except KeyError:
        raise SkillRuntimeError(f"tool {step.tool!r} is not available") from None
    try:
        args = {k: evaluate(v, ctx) for k, v in step.args.items()}
    except EvalError as exc:
        raise SkillRuntimeError(f"{step.var} ({step.tool}): cannot build arguments: {exc}") from None
    return fn(**args)


def run_program(program: Program, params: Mapping[str, Any], tools: Mapping[str, Callable[..., Any]]) -> Any:
    """Execute a program against a tool registry (reference semantics for ``skill.py``)."""
    ctx = Context(params=prepare_params(program, params))
    for spec in program.steps:
        if isinstance(spec, LoopSpec):
            for b in spec.body:
                ctx.collections[f"{spec.var}.{b.var}"] = []
        if spec.optional and spec.condition is not None:
            try:
                should_run = truthy(evaluate(spec.condition, ctx))
            except EvalError as exc:
                raise SkillRuntimeError(f"{spec.var}: cannot evaluate condition: {exc}") from None
            if not should_run:
                continue
        if isinstance(spec, LoopSpec):
            try:
                seq = evaluate(spec.over, ctx)
            except EvalError as exc:
                raise SkillRuntimeError(f"{spec.var}: cannot evaluate loop source: {exc}") from None
            if not isinstance(seq, list):
                raise SkillRuntimeError(f"{spec.var}: loop source is not a list")
            collected: dict[str, list[Any]] = {b.var: [] for b in spec.body}
            for index, item in enumerate(seq):
                ictx = ctx.copy()
                ictx.item, ictx.index, ictx.body_vars = item, index, set()
                for b in spec.body:
                    out = _call(tools, b, ictx)
                    ictx.set_output(b.var, out, in_body=True)
                    collected[b.var].append(out)
            for var, values in collected.items():
                ctx.collections[f"{spec.var}.{var}"] = values
        else:
            ctx.set_output(spec.var, _call(tools, spec, ctx))
    if program.returns is None:
        return None
    try:
        return evaluate(program.returns, ctx)
    except EvalError as exc:
        raise SkillRuntimeError(f"cannot build the return value: {exc}") from None


# -------------------------------------------------------------- fixtures
def trace_params(program: Program, trace_index: int, trace: TraceSteps,
                 extra: dict[str, dict[int, Any]] | None = None) -> dict[str, Any]:
    """The parameter values that reproduce one source trace."""
    out: dict[str, Any] = {}
    extra = extra or {}
    for p in program.parameters:
        if p.name in extra and trace_index in extra[p.name]:
            out[p.name] = extra[p.name][trace_index]
        elif p.name in trace.inputs:
            out[p.name] = trace.inputs[p.name]
    return out


def make_fixture(program: Program, trace_index: int, trace: TraceSteps,
                 extra: dict[str, dict[int, Any]] | None = None) -> dict[str, Any]:
    return {
        "trace": trace.label,
        "run_id": trace.run.run_id,
        "params": trace_params(program, trace_index, trace, extra),
        "calls": [{"tool": s.tool, "args": s.args, "output": s.output} for s in trace.steps],
        "outcome": trace.outcome,
        "check_outcome": bool(program.returns_complete and program.returns is not None),
    }


@dataclass
class CheckResult:
    trace: str
    ok: bool
    calls_expected: int
    calls_made: int
    outcome_ok: bool | None
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace": self.trace,
            "ok": self.ok,
            "calls_expected": self.calls_expected,
            "calls_made": self.calls_made,
            "outcome_ok": self.outcome_ok,
            "error": self.error,
        }


def check_fixture(program: Program, fixture: dict[str, Any]) -> CheckResult:
    tools = MockTools(fixture["calls"])
    try:
        outcome = run_program(program, fixture["params"], tools)
    except Exception as exc:  # noqa: BLE001 - report any failure
        return CheckResult(fixture["trace"], False, len(fixture["calls"]), tools.pos, None,
                           f"{type(exc).__name__}: {exc}")
    if tools.remaining:
        nxt = tools.remaining[0]
        return CheckResult(fixture["trace"], False, len(fixture["calls"]), tools.pos, None,
                           f"skill stopped early; next recorded call was {nxt['tool']}({nxt['args']})")
    outcome_ok: bool | None = None
    if fixture.get("check_outcome"):
        outcome_ok = same(outcome, fixture["outcome"])
        if not outcome_ok:
            return CheckResult(fixture["trace"], False, len(fixture["calls"]), tools.pos, False,
                               f"outcome {outcome!r} != recorded {fixture['outcome']!r}")
    return CheckResult(fixture["trace"], True, len(fixture["calls"]), tools.pos, outcome_ok)
