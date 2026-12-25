"""Objective spec model: a tree of weighted checks combined with all / any / not."""
from __future__ import annotations

import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Union

META_KEYS = {"id", "type", "weight", "critical", "description", "confidence", "clause", "reliability"}
_VAR = re.compile(r"\$\{([A-Za-z_][\w.:-]*)\}")


class SpecError(ValueError):
    """Raised for malformed objective specs."""


@dataclass
class Check:
    type: str
    params: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    weight: float = 1.0
    critical: bool = False
    description: str = ""
    confidence: float = 1.0       # parse confidence (NL-compiled checks); 1.0 for hand-written specs
    clause: str | None = None     # NL clause this check was compiled from

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "type": self.type, **self.params}
        if self.weight != 1.0:
            d["weight"] = self.weight
        if self.critical:
            d["critical"] = True
        if self.description:
            d["description"] = self.description
        if self.confidence != 1.0:
            d["confidence"] = round(self.confidence, 3)
        if self.clause:
            d["clause"] = self.clause
        return d


@dataclass
class Group:
    mode: str  # all | any | not
    children: list["Node"]
    weight: float = 1.0
    id: str = ""
    description: str = ""
    critical: bool = False

    def to_dict(self) -> dict[str, Any]:
        if self.mode == "not":
            d: dict[str, Any] = {"not": self.children[0].to_dict()}
        else:
            d = {self.mode: [c.to_dict() for c in self.children]}
        if self.weight != 1.0:
            d["weight"] = self.weight
        if self.id:
            d["id"] = self.id
        if self.description:
            d["description"] = self.description
        if self.critical:
            d["critical"] = True
        return d


Node = Union[Check, Group]


@dataclass
class Objective:
    objective: str
    checks: Node
    root: Path = field(default_factory=Path.cwd)
    vars: dict[str, Any] = field(default_factory=dict)
    partial_threshold: float = 0.5
    meta: dict[str, Any] = field(default_factory=dict)

    def leaves(self) -> list[Check]:
        return list(iter_checks(self.checks))

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"objective": self.objective}
        if self.vars:
            d["vars"] = self.vars
        if self.partial_threshold != 0.5:
            d["partial_threshold"] = self.partial_threshold
        if self.meta:
            d["meta"] = self.meta
        d["checks"] = self.checks.to_dict()
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    # ---- variable substitution / paths --------------------------------------------------
    def variables(self) -> dict[str, str]:
        base = {"root": str(self.root), "python": sys.executable, "cwd": os.getcwd(), "sep": os.sep}
        base.update({k: str(v) for k, v in self.vars.items()})
        return base

    def _resolve_var(self, name: str, variables: dict[str, str], stack: list[str]) -> str:
        if name.startswith("env:"):
            return os.environ.get(name[4:], "")
        if name not in variables:
            raise SpecError(f"undefined variable ${{{name}}}")
        if name in stack:
            cycle = " -> ".join([*stack[stack.index(name):], name])
            raise SpecError(f"circular variable reference: {cycle}")
        raw = variables[name]
        return _VAR.sub(lambda m: self._resolve_var(m.group(1), variables, [*stack, name]), raw)

    def substitute(self, value: Any) -> Any:
        variables = self.variables()
        if isinstance(value, str):
            return _VAR.sub(lambda m: self._resolve_var(m.group(1), variables, []), value)
        if isinstance(value, list):
            return [self.substitute(v) for v in value]
        if isinstance(value, dict):
            return {k: self.substitute(v) for k, v in value.items()}
        return value

    def resolve_path(self, p: str | os.PathLike[str]) -> Path:
        path = Path(self.substitute(str(p))).expanduser()
        return path if path.is_absolute() else (self.root / path)


def iter_checks(node: Node):
    if isinstance(node, Check):
        yield node
    else:
        for c in node.children:
            yield from iter_checks(c)


def _num(value: Any, what: str) -> float:
    if isinstance(value, bool):
        raise SpecError(f"{what} must be a number, got {value!r}")
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise SpecError(f"{what} must be a number, got {value!r}") from None
    if not math.isfinite(f) or f < 0:
        raise SpecError(f"{what} must be a finite number >= 0")
    return f


def parse_node(raw: Any, path: str = "checks", counter: dict[str, int] | None = None) -> Node:
    counter = counter if counter is not None else {}
    if isinstance(raw, list):
        raw = {"all": raw}
    if not isinstance(raw, dict):
        raise SpecError(f"{path}: expected an object or list, got {type(raw).__name__}")
    kinds = [k for k in ("all", "any", "not", "type") if k in raw]
    if len(kinds) > 1:
        raise SpecError(f"{path}: ambiguous node has multiple kinds: {', '.join(kinds)}")
    for mode in ("all", "any"):
        if mode in raw:
            items = raw[mode]
            if not isinstance(items, list) or not items:
                raise SpecError(f"{path}.{mode}: must be a non-empty list")
            children = [parse_node(c, f"{path}.{mode}[{i}]", counter) for i, c in enumerate(items)]
            return Group(mode, children, weight=_num(raw.get("weight", 1.0), f"{path}.weight"),
                         id=str(raw.get("id", "")), description=str(raw.get("description", "")),
                         critical=bool(raw.get("critical", False)))
    if "not" in raw:
        child = parse_node(raw["not"], f"{path}.not", counter)
        return Group("not", [child], weight=_num(raw.get("weight", 1.0), f"{path}.weight"),
                     id=str(raw.get("id", "")), description=str(raw.get("description", "")),
                     critical=bool(raw.get("critical", False)))
    if "type" not in raw:
        raise SpecError(f"{path}: a check needs a 'type' (or use all/any/not)")
    ctype = str(raw["type"])
    n = counter.get(ctype, 0) + 1
    counter[ctype] = n
    params = {k: v for k, v in raw.items() if k not in META_KEYS}
    conf = _num(raw.get("confidence", 1.0), f"{path}.confidence")
    return Check(
        type=ctype,
        params=params,
        id=str(raw.get("id") or f"{ctype}-{n}"),
        weight=_num(raw.get("weight", 1.0), f"{path}.weight"),
        critical=bool(raw.get("critical", False)),
        description=str(raw.get("description", "")),
        confidence=max(0.0, min(1.0, conf)),
        clause=raw.get("clause"),
    )


def _dedupe_ids(node: Node) -> None:
    seen: dict[str, int] = {}
    for c in iter_checks(node):
        if c.id in seen:
            seen[c.id] += 1
            c.id = f"{c.id}~{seen[c.id]}"
        else:
            seen[c.id] = 1


def parse_objective(data: dict[str, Any] | list[Any], base_dir: Path | None = None,
                    root: str | Path | None = None) -> Objective:
    """Build an Objective from a spec dict. ``root`` overrides the spec's own root."""
    if isinstance(data, list):
        data = {"checks": data}
    if not isinstance(data, dict):
        raise SpecError("spec must be a JSON object")
    if "checks" not in data:
        raise SpecError("spec has no 'checks'")
    node = parse_node(data["checks"])
    _dedupe_ids(node)
    base = Path(base_dir) if base_dir else Path.cwd()
    if root is not None:
        r = Path(root)
    elif data.get("root"):
        r = Path(str(data["root"]))
        r = r if r.is_absolute() else base / r
    else:
        r = Path.cwd()
    threshold = _num(data.get("partial_threshold", 0.5), "partial_threshold")
    if not 0.0 <= threshold <= 1.0:
        raise SpecError("partial_threshold must be within [0, 1]")
    vars_ = data.get("vars", {})
    if not isinstance(vars_, dict):
        raise SpecError("vars must be an object")
    meta = data.get("meta", {})
    if not isinstance(meta, dict):
        raise SpecError("meta must be an object")
    return Objective(objective=str(data.get("objective", data.get("title", "objective"))), checks=node,
                     root=r.resolve(), vars=dict(vars_), partial_threshold=threshold,
                     meta=dict(meta))


def load_objective(path: str | Path, root: str | Path | None = None) -> Objective:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpecError(f"{p}: invalid JSON: {exc}") from exc
    return parse_objective(data, base_dir=p.resolve().parent, root=root)
