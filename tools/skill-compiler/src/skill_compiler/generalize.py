"""Generalization: turn aligned slots into a parameterised program.

For every argument of every step, candidate expressions are *proposed* from one observed
instance (exact references to parameters or earlier outputs, numeric conversions,
lengths, string templates, list joins) and *verified* against every other instance
(every trace, every loop iteration). The first verified candidate wins. Values that are
identical everywhere and unbindable stay constants; values that vary but cannot be
explained become new skill parameters.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .align import Slot
from .extract import TraceSteps
from .loops import LoopNode, StepNode
from .program import LoopSpec, Parameter, Program, Spec, StepSpec, validate_skill_name
from .values import (
    Context,
    EvalError,
    candidates,
    evaluate,
    is_const,
    is_trivial,
    refs_in,
    same,
    truthy,
)

Instance = tuple[Context, Any]
Promote = Callable[[tuple[Any, ...], list[Instance]], "dict[str, Any] | None"]

MAX_PROPOSERS = 3
MAX_ARRAY_LEN = 20


def _verify(expr: dict[str, Any], insts: list[Instance]) -> bool:
    for ctx, value in insts:
        try:
            if not same(evaluate(expr, ctx), value):
                return False
        except EvalError:
            return False
        except Exception:
            return False
    return True


def _proposers(insts: list[Instance]) -> list[int]:
    def key(i: int) -> tuple[int, int]:
        v = insts[i][1]
        size = len(v) if isinstance(v, (str, list, dict)) else 0
        return (1 if is_trivial(v) else 0, -size)

    order = sorted(range(len(insts)), key=key)
    # always include the first instance (stable choice) plus the most informative ones
    chosen: list[int] = []
    for i in [0] + order:
        if i not in chosen:
            chosen.append(i)
        if len(chosen) >= MAX_PROPOSERS:
            break
    return chosen


def bind(insts: list[Instance], path: tuple[Any, ...] = (), promote: Promote | None = None,
         stats: "BindStats | None" = None) -> dict[str, Any] | None:
    """Find one expression reproducing every observed value (or None if impossible)."""
    if not insts:
        return None
    tried: set[str] = set()
    for idx in _proposers(insts):
        ctx, value = insts[idx]
        for cand in candidates(value, ctx):
            key = json.dumps(cand, sort_keys=True)
            if key in tried:
                continue
            tried.add(key)
            if _verify(cand, insts):
                if stats is not None:
                    stats.bound += 1
                return cand
    values = [v for _, v in insts]
    first = values[0]
    if all(isinstance(v, dict) for v in values) and first and all(set(v) == set(first) for v in values):
        subs: dict[str, Any] = {}
        complete = True
        for k in first:
            sub = bind([(c, v[k]) for c, v in insts], path + (k,), promote, stats)
            if sub is None:
                complete = False
                continue
            subs[k] = sub
        if complete and all(is_const(s) for s in subs.values()):
            return {"const": first}
        if stats is not None and not complete:
            stats.partial = True
        return {"object": subs} if subs else None
    if (all(isinstance(v, list) for v in values) and 0 < len(first) <= MAX_ARRAY_LEN
            and all(len(v) == len(first) for v in values)):
        elems = []
        for i in range(len(first)):
            sub = bind([(c, v[i]) for c, v in insts], path + (i,), promote, stats)
            if sub is None:
                return None
            elems.append(sub)
        if all(is_const(s) for s in elems):
            return {"const": first}
        return {"array": elems}
    if all(same(v, first) for v in values):
        if stats is not None:
            stats.constants += 1
        return {"const": first}
    if stats is not None:
        stats.varying_unbound += 1
    return promote(path, insts) if promote is not None else None


@dataclass
class BindStats:
    bound: int = 0
    constants: int = 0
    varying_unbound: int = 0
    promoted: int = 0
    partial: bool = False


def _json_type(values: list[Any]) -> dict[str, Any]:
    types: set[str] = set()
    for v in values:
        if v is None:
            types.add("null")
        elif isinstance(v, bool):
            types.add("boolean")
        elif isinstance(v, int):
            types.add("integer")
        elif isinstance(v, float):
            types.add("number")
        elif isinstance(v, str):
            types.add("string")
        elif isinstance(v, list):
            types.add("array")
        else:
            types.add("object")
    if {"integer", "number"} <= types:
        types.discard("integer")
    types.discard("null") if len(types) > 1 else None
    if len(types) == 1:
        return {"type": next(iter(types))}
    return {"type": sorted(types)}


def slugify(text: str, max_words: int = 6) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    stop = {"the", "a", "an", "and", "of", "in", "to", "for", "with", "on", "from"}
    keep = [w for w in words if w not in stop][:max_words] or words[:max_words] or ["skill"]
    return "-".join(keep)


@dataclass
class Generalizer:
    traces: list[TraceSteps]
    slots: list[Slot]
    name: str | None = None
    description: str | None = None
    warnings: list[str] = field(default_factory=list)
    stats: BindStats = field(default_factory=BindStats)

    def __post_init__(self) -> None:
        self.n = len(self.traces)
        self.ctx: list[Context] = [Context(params=dict(t.inputs)) for t in self.traces]
        self.promoted: dict[str, dict[int, Any]] = {}
        self.condition_params: dict[str, dict[int, Any]] = {}
        self._step_no = 0
        self._loop_no = 0

    # ------------------------------------------------------------ helpers
    def _next_var(self) -> str:
        self._step_no += 1
        return f"s{self._step_no}"

    def _promoter(self, tool: str, arg: str, trace_of: list[int] | None, in_loop: bool) -> Promote:
        def promote(path: tuple[Any, ...], insts: list[Instance]) -> dict[str, Any] | None:
            label = "_".join(str(p) for p in (tool, arg) + path)
            if in_loop or trace_of is None:
                self.warnings.append(f"value of {label} varies inside a loop and could not be explained")
                return None
            base = re.sub(r"[^a-zA-Z0-9_]", "_", label).strip("_").lower() or "value"
            name = base
            k = 2
            while name in self.promoted or any(name in c.params for c in self.ctx):
                name = f"{base}_{k}"
                k += 1
            values: dict[int, Any] = {}
            for (ctx, v), t in zip(insts, trace_of):
                values[t] = v
                self.ctx[t].params[name] = v
                ctx.params[name] = v
            self.promoted[name] = values
            self.stats.promoted += 1
            self.warnings.append(f"promoted varying value {label} to parameter {name!r}")
            return {"ref": f"params.{name}"}

        return promote

    def _condition(self, present: set[int], label: str) -> dict[str, Any]:
        for key in sorted({k for t in self.traces for k in t.inputs}):
            pattern = [truthy(t.inputs.get(key)) for t in self.traces]
            if all(pattern[t] == (t in present) for t in range(self.n)):
                return {"ref": f"params.{key}"}
        base = f"include_{label}"
        name = base
        k = 2
        while (name in self.condition_params or name in self.promoted
               or any(name in c.params for c in self.ctx)):
            name = f"{base}_{k}"
            k += 1
        self.condition_params[name] = {t: (t in present) for t in range(self.n)}
        for t in range(self.n):
            self.ctx[t].params[name] = t in present
        return {"ref": f"params.{name}"}

    def _bind_args(self, tool: str, insts: list[tuple[Context, dict[str, Any], int]], in_loop: bool) -> dict[str, Any]:
        keys: list[str] = []
        for _, args, _ in insts:
            for k in args:
                if k not in keys:
                    keys.append(k)
        out: dict[str, Any] = {}
        for k in keys:
            have = [(c, a[k], t) for c, a, t in insts if k in a]
            if len(have) < len(insts):
                self.warnings.append(f"{tool}: argument {k!r} missing in some calls; kept where observed")
            expr = bind([(c, v) for c, v, _ in have], (), self._promoter(tool, k, [t for *_, t in have], in_loop),
                        self.stats)
            if expr is None:
                expr = {"const": have[0][1]}
                self.warnings.append(f"{tool}.{k}: could not generalize; using first observed value")
            out[k] = expr
        return out

    # ----------------------------------------------------------- main pass
    def run(self) -> Program:
        specs: list[Spec] = []
        for slot in self.slots:
            present = slot.present()
            optional = len(present) < self.n
            if slot.is_loop:
                specs.append(self._loop(slot, present, optional))
            else:
                specs.append(self._step(slot, present, optional))
        returns, complete = self._returns()
        params = self._parameters(specs, returns)
        goal = self.traces[0].run.goal
        name = validate_skill_name(self.name) if self.name is not None else slugify(goal or self.traces[0].run.agent or "skill")
        desc = self.description or (goal or f"Skill compiled from {self.traces[0].run.agent} runs")
        return Program(
            name=name,
            description=desc,
            goal=goal,
            parameters=params,
            steps=specs,
            returns=returns,
            returns_complete=complete,
            source_traces=[t.label for t in self.traces],
            warnings=list(dict.fromkeys(self.warnings)),
        )

    def _step(self, slot: Slot, present: set[int], optional: bool) -> StepSpec:
        var = self._next_var()
        first = slot.first()
        assert isinstance(first, StepNode)
        cond = self._condition(present, var) if optional else None
        insts = []
        for t in sorted(present):
            node = slot.instances[t]
            assert isinstance(node, StepNode)
            insts.append((self.ctx[t].copy(), node.step.args, t))
        args = self._bind_args(first.step.tool, insts, in_loop=False)
        for t in sorted(present):
            node = slot.instances[t]
            assert isinstance(node, StepNode)
            self.ctx[t].set_output(var, node.step.output)
        return StepSpec(var, first.step.tool, args, first.step.kind, first.step.model, optional, cond,
                        sorted(present), first.step.note)

    def _loop(self, slot: Slot, present: set[int], optional: bool) -> LoopSpec:
        self._loop_no += 1
        lvar = f"L{self._loop_no}"
        cond = self._condition(present, lvar) if optional else None
        nodes = {t: slot.instances[t] for t in sorted(present)}
        over = bind([(self.ctx[t].copy(), n.items) for t, n in nodes.items()  # type: ignore[union-attr]
                     ], (), None, self.stats)
        if over is None:
            self.warnings.append(f"{lvar}: could not find the list the loop iterates over")
            over = {"const": next(iter(nodes.values())).items}  # type: ignore[union-attr]
        elif is_const(over) and any(n.items for n in nodes.values()):  # type: ignore[union-attr]
            self.warnings.append(f"{lvar}: loop iterates over a constant list")
        first = next(iter(nodes.values()))
        assert isinstance(first, LoopNode)
        # iteration contexts
        ictx: dict[tuple[int, int], Context] = {}
        for t, node in nodes.items():
            assert isinstance(node, LoopNode)
            for k, item in enumerate(node.items):
                c = self.ctx[t].copy()
                c.item, c.index, c.body_vars = item, k, set()
                ictx[(t, k)] = c
        body: list[StepSpec] = []
        template = next((n.iterations[0] for n in nodes.values() if isinstance(n, LoopNode) and n.iterations), [])
        for j, proto in enumerate(template):
            bvar = self._next_var()
            insts = []
            for (t, k), c in ictx.items():
                st = nodes[t].iterations[k][j]  # type: ignore[union-attr]
                insts.append((c.copy(), st.args, t))
            args = self._bind_args(proto.tool, insts, in_loop=True)
            for (t, k), c in ictx.items():
                c.set_output(bvar, nodes[t].iterations[k][j].output, in_body=True)  # type: ignore[union-attr]
            body.append(StepSpec(bvar, proto.tool, args, proto.kind, proto.model, note=proto.note))
        for t, node in nodes.items():
            assert isinstance(node, LoopNode)
            for j, b in enumerate(body):
                self.ctx[t].collections[f"{lvar}.{b.var}"] = [it[j].output for it in node.iterations]
        iterations = [len(n.items) for n in nodes.values()]  # type: ignore[union-attr]
        return LoopSpec(lvar, over, body, optional, cond, sorted(present), iterations)

    def _returns(self) -> tuple[dict[str, Any] | None, bool]:
        outcomes = [t.outcome for t in self.traces]
        if all(o is None for o in outcomes):
            return None, True
        local = BindStats()
        expr = bind([(self.ctx[t].copy(), outcomes[t]) for t in range(self.n)], (), None, local)
        if expr is None:
            self.warnings.append("run outcome could not be generalized; the skill returns None")
            return None, False
        if local.partial:
            self.warnings.append("run outcome only partially generalized; tests check the call sequence only")
            return expr, False
        return expr, True

    def _parameters(self, specs: list[Spec], returns: dict[str, Any] | None) -> list[Parameter]:
        used: list[str] = []

        def collect(expr: Any) -> None:
            for r in sorted(refs_in(expr)):
                if r.startswith("params.") and r[7:] not in used:
                    used.append(r[7:])

        for s in specs:
            collect(s.condition)
            if isinstance(s, LoopSpec):
                collect(s.over)
                for b in s.body:
                    collect(b.args)
            else:
                collect(s.args)
        collect(returns)
        params: list[Parameter] = []
        for name in used:
            if name in self.promoted:
                per = self.promoted[name]
                origin = "promoted"
            elif name in self.condition_params:
                per = self.condition_params[name]
                origin = "condition"
            else:
                per = {t: tr.inputs[name] for t, tr in enumerate(self.traces) if name in tr.inputs}
                origin = "input"
            values = [per[t] for t in sorted(per)]
            required = len(per) == self.n and all(v is not None for v in values) and origin != "condition"
            schema = _json_type(values)
            schema["description"] = {
                "input": f"Run input {name!r}.",
                "promoted": "Value that differed between source runs and could not be derived; supply it.",
                "condition": "Whether to run an optional step (observed in some source runs only).",
            }[origin]
            examples: list[Any] = []
            for v in values:
                if v not in examples:
                    examples.append(v)
            default = None
            if origin == "condition":
                default = sum(1 for v in values if v) > len(values) / 2
            params.append(Parameter(name, schema, required, default, origin, examples[:3]))
        all_inputs = sorted({k for t in self.traces for k in t.inputs})
        for k in all_inputs:
            if k not in used:
                self.warnings.append(f"run input {k!r} is never used by the compiled program")
        return params
