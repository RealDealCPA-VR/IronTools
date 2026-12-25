"""Orchestration: traces → program → self-check → quality → package."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .align import Slot, align, consistency, describe_alignment
from .executor import CheckResult, check_fixture, make_fixture
from .extract import TraceSteps, extract_steps, rejection_reasons
from .generalize import Generalizer
from .loops import detect_loops, learn_bodies
from .program import Program, validate_skill_name
from .quality import score_program
from .trace import Run, TraceError, expand_paths, load_run


@dataclass
class CompileOptions:
    name: str | None = None
    description: str | None = None
    include_llm: bool = True
    min_traces: int = 1
    min_consistency: float = 0.5
    detect_loops: bool = True


@dataclass
class CompileResult:
    program: Program | None
    accepted: list[str] = field(default_factory=list)
    rejected: dict[str, list[str]] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)
    fixtures: list[dict[str, Any]] = field(default_factory=list)
    alignment: list[str] = field(default_factory=list)
    quality: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.program is not None and not self.reasons

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "name": self.program.name if self.program else None,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "reasons": self.reasons,
            "quality": self.quality,
            "checks": [c.to_dict() for c in self.checks],
            "alignment": self.alignment,
            "warnings": self.program.warnings if self.program else [],
            "parameters": [p.to_dict() for p in self.program.parameters] if self.program else [],
        }

    def write(self, out_dir: str | Path, *, version: str | None = None) -> Path:
        """Write the skill package to ``out_dir/<name>`` and return its path."""
        from .codegen import write_package

        if self.program is None:
            raise ValueError("nothing to write: compilation produced no program")
        validate_skill_name(self.program.name)
        if version:
            self.program.version = version
        return write_package(self.program, self.fixtures, Path(out_dir) / self.program.name)


def _load_all(sources: Sequence[str | Path | Run]) -> tuple[list[Run], dict[str, list[str]]]:
    runs: list[Run] = []
    errors: dict[str, list[str]] = {}
    paths: list[Any] = []
    for s in sources:
        if isinstance(s, Run):
            paths.append(s)
        else:
            paths.extend(expand_paths([s]))
    for p in paths:
        if isinstance(p, Run):
            runs.append(p)
            continue
        try:
            runs.append(load_run(p))
        except (TraceError, OSError, UnicodeDecodeError) as exc:
            errors[str(p)] = [f"unreadable: {exc}"]
    return runs, errors


def compile_traces(sources: Sequence[str | Path | Run], options: CompileOptions | None = None) -> CompileResult:
    """Compile one or more IronTrace runs of the same task into a skill program."""
    opts = options or CompileOptions()
    if opts.name is not None:
        validate_skill_name(opts.name)
    runs, load_errors = _load_all(sources)
    rejected = dict(load_errors)
    given = len(runs) + len(load_errors)
    usable: list[TraceSteps] = []

    def _reject(run: Run, reasons: list[str]) -> None:
        key = run.label
        if key in rejected:
            key = run.path or f"{run.label}#{len(rejected)}"
        rejected[key] = reasons

    for run in runs:
        reasons = rejection_reasons(run, include_llm=opts.include_llm)
        if reasons:
            _reject(run, reasons)
            continue
        ts = extract_steps(run, include_llm=opts.include_llm)
        if not ts.steps:
            _reject(run, ["no successful tool calls left after removing failed ones"])
            continue
        usable.append(ts)
    result = CompileResult(program=None, accepted=[t.label for t in usable], rejected=rejected)
    if len(usable) < max(1, opts.min_traces):
        result.reasons.append(
            f"need at least {max(1, opts.min_traces)} successful trace(s), got {len(usable)}"
        )
        return result

    # structure: loops then alignment
    if opts.detect_loops:
        first_pass = [detect_loops(t.steps, t.inputs) for t in usable]
        bodies = learn_bodies(first_pass)
        nodes = [detect_loops(t.steps, t.inputs, bodies) for t in usable]
    else:
        from .loops import StepNode

        nodes = [[StepNode(s) for s in t.steps] for t in usable]
    slots: list[Slot] = align(nodes)
    cons = consistency(slots, len(usable))
    result.alignment = describe_alignment(slots, len(usable))
    for s in slots:
        if s.is_loop and len(s.present()) < len(usable):
            result.reasons.append(f"loop {s.sig} is missing from some traces (optional loops are not supported)")
    if cons < opts.min_consistency:
        result.reasons.append(
            f"inconsistent step sequences: only {cons:.0%} of aligned steps occur in every trace "
            f"(minimum {opts.min_consistency:.0%}); these traces may not be the same task"
        )

    gen = Generalizer(usable, slots, name=opts.name, description=opts.description)
    program = gen.run()
    extra = {**gen.promoted, **gen.condition_params}
    result.fixtures = [make_fixture(program, i, t, extra) for i, t in enumerate(usable)]
    result.checks = [check_fixture(program, f) for f in result.fixtures]
    failed = [c for c in result.checks if not c.ok]
    for c in failed:
        result.reasons.append(f"self-check failed on {c.trace}: {c.error}")
    result.quality = score_program(
        program,
        traces_given=given,
        traces_used=len(usable),
        checks_passed=len(result.checks) - len(failed),
        consistency=cons,
        promoted=gen.stats.promoted,
        bound=gen.stats.bound,
        constants=gen.stats.constants,
    )
    result.quality["compiler"] = f"skill_compiler/{__version__}"
    program.quality = dict(result.quality)
    for t in usable:
        program.warnings.extend(f"{t.label}: {w}" for w in t.warnings)
    result.program = program
    return result
