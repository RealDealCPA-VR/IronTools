"""Parameter binding and dry-run rendering of procedures."""
from __future__ import annotations

import shlex
from dataclasses import asdict, dataclass, field
from typing import Any

from .model import Parameter, Procedure
from .params import BindingError, canonical_name, coerce, substitute

SHELL_STYLES = ("angle", "mustache", "dollar_brace", "dollar", "bracket")
TEXT_STYLES = ("angle", "mustache", "dollar_brace", "bracket")


def bind_parameters(params: list[Parameter], raw: dict[str, Any], strict: bool = True) -> dict[str, Any]:
    """Coerce raw values to parameter types, fill defaults. Unknown names raise when ``strict``."""
    by_name = {p.name: p for p in params}
    alias: dict[str, str] = {}
    for p in params:
        for ph in p.placeholders:
            alias[canonical_name(ph)] = p.name
    values: dict[str, Any] = {}
    for k, v in raw.items():
        if k in by_name:
            name = k
        else:
            name = canonical_name(k)
            name = name if name in by_name else alias.get(name, name)
        if name not in by_name:
            if strict:
                raise BindingError(f"unknown parameter {k!r}; expected one of: {', '.join(sorted(by_name)) or '(none)'}")
            values[name] = v
            continue
        p = by_name[name]
        values[name] = coerce(v, p.type, name, p.enum)
    for p in params:
        if p.name not in values and p.default is not None:
            values[p.name] = p.default
    return values


def missing_required(params: list[Parameter], values: dict[str, Any]) -> list[str]:
    return [p.name for p in params if p.required and values.get(p.name) is None and p.location != "declared-only"]


@dataclass
class RenderedCommand:
    kind: str
    lang: str
    text: str
    path: str | None = None
    unbound: list[str] = field(default_factory=list)


@dataclass
class RenderedStep:
    index: int
    text: str
    commands: list[RenderedCommand]
    expectations: list[str]
    risk: str
    captures: str | None = None

    @property
    def manual(self) -> bool:
        return not self.commands


@dataclass
class RenderedProcedure:
    id: str
    title: str
    values: dict[str, Any]
    steps: list[RenderedStep]
    unbound: list[str]
    preconditions: list[str]
    warnings: list[str]

    def to_dict(self, redact: bool = True, params: list[Parameter] | None = None) -> dict:
        d = asdict(self)
        if redact and params:
            secrets = {p.name for p in params if p.secret}
            d["values"] = {k: ("***" if k in secrets else v) for k, v in d["values"].items()}
        return d

    def to_text(self) -> str:
        out = [f"# {self.title}  ({self.id})"]
        if self.preconditions:
            out.append("Preconditions:")
            out.extend(f"  - {p}" for p in self.preconditions)
        if self.warnings:
            out.append("Warnings:")
            out.extend(f"  ! {w}" for w in self.warnings)
        for s in self.steps:
            risk = f"  [risk: {s.risk}]" if s.risk not in ("none",) else ""
            out.append(f"\n## Step {s.index}: {s.text.splitlines()[0] if s.text else ''}{risk}")
            if s.manual:
                out.append("  (manual step - no command)")
            for c in s.commands:
                if c.kind in ("write_file", "append_file"):
                    verb = "write" if c.kind == "write_file" else "append to"
                    out.append(f"  [{verb} {c.path}]")
                    out.extend("    " + l for l in c.text.split("\n"))
                elif c.kind == "python":
                    out.append("  [python]")
                    out.extend("    " + l for l in c.text.split("\n"))
                else:
                    out.extend("  $ " + l for l in c.text.split("\n"))
            for e in s.expectations:
                out.append(f"  expect: {e}")
            if s.captures:
                out.append(f"  capture stdout -> {s.captures}")
        if self.unbound:
            out.append("\nUNBOUND: " + ", ".join(self.unbound))
        return "\n".join(out)


def render_value(text: str, values: dict[str, Any], styles=TEXT_STYLES, declared: set[str] | None = None,
                 quote: bool = False) -> tuple[str, list[str]]:
    return substitute(text, values, styles, quote=shlex.quote if quote else None, only=declared)


def render_procedure(proc: Procedure, values: dict[str, Any] | None = None, quote: bool = False) -> RenderedProcedure:
    """Render each command with bound parameter values (no execution).

    Produced variables (captures and shell assignments) stay as ``$NAME`` references.
    """
    values = dict(values or {})
    for p in proc.parameters:
        if p.name not in values and p.default is not None:
            values[p.name] = p.default
    declared = {p.name for p in proc.parameters}
    unbound_all: list[str] = []
    steps: list[RenderedStep] = []
    for s in proc.steps:
        cmds: list[RenderedCommand] = []
        for c in s.commands:
            if c.kind == "shell":
                txt, ub = render_value(c.code, values, SHELL_STYLES, declared, quote=quote)
                cmds.append(RenderedCommand(kind="shell", lang=c.lang, text=txt, unbound=ub))
            elif c.kind == "python":
                txt, ub = render_value(c.code, values, TEXT_STYLES, declared)
                cmds.append(RenderedCommand(kind="python", lang=c.lang, text=txt, unbound=ub))
            else:
                txt, ub = render_value(c.code, values, ("angle", "mustache", "bracket"), declared)
                path, ub2 = render_value(c.path or "", values, ("angle", "mustache", "bracket"), declared)
                cmds.append(RenderedCommand(kind=c.kind, lang=c.lang, text=txt, path=path, unbound=ub + ub2))
            for u in cmds[-1].unbound:
                if u not in unbound_all:
                    unbound_all.append(u)
        exps = []
        for e in s.all_expectations():
            if e.kind in ("contains", "regex"):
                v, _ = render_value(str(e.value), values, ("angle", "mustache", "bracket"), declared)
                exps.append(f"output {e.kind} {v!r}")
            else:
                exps.append(e.describe())
        steps.append(RenderedStep(index=s.index, text=s.text, commands=cmds, expectations=exps, risk=s.risk,
                                  captures=s.captures))
    for name in missing_required(proc.parameters, values):
        if name not in unbound_all:
            unbound_all.append(name)
    return RenderedProcedure(
        id=proc.id, title=proc.title, values=values, steps=steps, unbound=unbound_all,
        preconditions=[p.text for p in proc.preconditions], warnings=list(proc.warnings),
    )
