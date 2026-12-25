"""Value expressions: the small language a generalized program uses for tool arguments.

An expression is a JSON object:

``{"const": v}``                      a literal
``{"ref": "params.dir"}``             a skill parameter
``{"ref": "s3", "path": [0, "id"]}``  (part of) the output of step ``s3``
``{"ref": "item", "path": ["id"]}``   the current loop element
``{"ref": "index"}``                  the current loop index
``{"ref": "L1.s4"}``                  list of outputs of body step ``s4`` collected by loop ``L1``
``{"template": [{"lit": "x/"}, expr, ...]}``  string concatenation (non-str parts JSON-encoded)
``{"join": expr, "sep": ", "}``       join a list into a string
``{"len": expr}``                     length of a list/string
``{"num": expr, "as": "float"}``      parse a string as a number
``{"basename": expr}`` / ``{"dirname": expr}``   path components (``/`` or ``\\`` separated)
``{"object": {k: expr}}`` / ``{"array": [expr]}``   structures

This module enumerates candidate expressions that reproduce an observed value from a
context (parameters, earlier outputs, loop state) and evaluates expressions.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

MISSING = object()
MIN_SUBSTRING = 3
JOIN_SEPARATORS = (", ", ",", "\n", " ", "; ", " | ", "\n\n")
MAX_SOURCES = 4000
MAX_LIST_ITEMS = 60
MAX_DEPTH = 4


class EvalError(Exception):
    """An expression could not be evaluated in a context."""


def norm(value: Any) -> Any:
    """JSON round-trip normalisation used for all comparisons."""
    try:
        return json.loads(json.dumps(value, sort_keys=True, default=str))
    except (TypeError, ValueError):
        return repr(value)


def _same_norm(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_norm(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_norm(x, y) for x, y in zip(a, b))
    return a == b


def same(a: Any, b: Any) -> bool:
    """Equality that distinguishes bools from ints (recursively) and is JSON-normalised."""
    return _same_norm(norm(a), norm(b))


def to_text(value: Any) -> str:
    """How a non-string value is rendered inside a template."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def truthy(value: Any) -> bool:
    """Truthiness used for optional-step conditions (``"false"``/``"0"``/``"no"`` are false)."""
    if isinstance(value, str) and value.strip().lower() in ("", "false", "0", "no", "off", "none"):
        return False
    return bool(value)


def basename(value: Any) -> str:
    text = str(value).replace("\\", "/").rstrip("/")
    return text.rsplit("/", 1)[-1]


def dirname(value: Any) -> str:
    text = str(value).replace("\\", "/").rstrip("/")
    if "/" not in text:
        return ""
    head = text.rsplit("/", 1)[0]
    return head or "/"


def is_trivial(value: Any) -> bool:
    return value is None or isinstance(value, bool) or value in ("", 0, 1, -1) or value == [] or value == {}


@dataclass
class Context:
    """Everything a step can see when it runs."""

    params: dict[str, Any]
    outputs: dict[str, Any] = field(default_factory=dict)  # var -> value (steps run so far)
    order: list[str] = field(default_factory=list)  # execution order of ``outputs`` keys
    body_vars: set[str] = field(default_factory=set)  # vars produced in the current loop iteration
    item: Any = MISSING
    index: int | None = None
    collections: dict[str, list[Any]] = field(default_factory=dict)  # "L1.s4" -> outputs

    def copy(self) -> "Context":
        return Context(dict(self.params), dict(self.outputs), list(self.order), set(self.body_vars),
                       self.item, self.index, {k: list(v) for k, v in self.collections.items()})

    def set_output(self, var: str, value: Any, *, in_body: bool = False) -> None:
        self.outputs[var] = value
        if var in self.order:
            self.order.remove(var)
        self.order.append(var)
        if in_body:
            self.body_vars.add(var)


# ----------------------------------------------------------------- evaluation
def _index(value: Any, path: Iterable[Any]) -> Any:
    for key in path:
        if isinstance(value, dict):
            if key not in value:
                raise EvalError(f"missing key {key!r}")
            value = value[key]
        elif isinstance(value, (list, tuple, str)) and isinstance(key, int) and not isinstance(key, bool):
            if not -len(value) <= key < len(value):
                raise EvalError(f"index {key} out of range")
            value = value[key]
        else:
            raise EvalError(f"cannot index {type(value).__name__} with {key!r}")
    return value


def resolve_ref(ref: str, ctx: Context) -> Any:
    if ref.startswith("params."):
        key = ref[len("params."):]
        if key not in ctx.params:
            raise EvalError(f"missing parameter {key!r}")
        return ctx.params[key]
    if ref == "item":
        if ctx.item is MISSING:
            raise EvalError("no loop item")
        return ctx.item
    if ref == "index":
        if ctx.index is None:
            raise EvalError("no loop index")
        return ctx.index
    if ref in ctx.collections:
        return ctx.collections[ref]
    if ref in ctx.outputs:
        return ctx.outputs[ref]
    raise EvalError(f"unknown reference {ref!r}")


def evaluate(expr: Any, ctx: Context) -> Any:
    if not isinstance(expr, dict):
        raise EvalError(f"bad expression {expr!r}")
    if "const" in expr:
        return expr["const"]
    if "ref" in expr:
        return _index(resolve_ref(expr["ref"], ctx), expr.get("path", []))
    if "template" in expr:
        parts = expr["template"]
        if not isinstance(parts, list):
            raise EvalError("template must be a list")
        out = []
        for part in parts:
            if not isinstance(part, dict):
                raise EvalError(f"bad template part {part!r}")
            out.append(str(part["lit"]) if "lit" in part else to_text(evaluate(part, ctx)))
        return "".join(out)
    if "join" in expr:
        seq = evaluate(expr["join"], ctx)
        if not isinstance(seq, list):
            raise EvalError("join of a non-list")
        return str(expr.get("sep", "")).join(to_text(x) for x in seq)
    if "len" in expr:
        v = evaluate(expr["len"], ctx)
        if not isinstance(v, (list, str, dict)):
            raise EvalError("len of a scalar")
        return len(v)
    if "num" in expr:
        v = evaluate(expr["num"], ctx)
        try:
            f = float(str(v).strip().replace(",", ""))
        except ValueError:
            raise EvalError(f"not a number: {v!r}") from None
        if not math.isfinite(f):
            raise EvalError(f"not a finite number: {v!r}")
        return int(f) if expr.get("as") == "int" else f
    if "basename" in expr:
        v = evaluate(expr["basename"], ctx)
        if not isinstance(v, str):
            raise EvalError("basename of a non-string")
        return basename(v)
    if "dirname" in expr:
        v = evaluate(expr["dirname"], ctx)
        if not isinstance(v, str):
            raise EvalError("dirname of a non-string")
        return dirname(v)
    if "object" in expr:
        return {k: evaluate(v, ctx) for k, v in expr["object"].items()}
    if "array" in expr:
        return [evaluate(v, ctx) for v in expr["array"]]
    raise EvalError(f"unknown expression {expr!r}")


def refs_in(expr: Any) -> set[str]:
    """All reference names used by an expression."""
    out: set[str] = set()
    if isinstance(expr, dict):
        if "ref" in expr:
            out.add(expr["ref"])
        for k, v in expr.items():
            if k in ("const", "lit"):
                continue
            out |= refs_in(v)
    elif isinstance(expr, list):
        for v in expr:
            out |= refs_in(v)
    return out


def is_const(expr: Any) -> bool:
    return isinstance(expr, dict) and "const" in expr


def describe(expr: Any) -> str:
    """Short human-readable rendering (used in SKILL.md and reports)."""
    if not isinstance(expr, dict):
        return repr(expr)
    if "const" in expr:
        return json.dumps(expr["const"], ensure_ascii=False)[:80]
    if "ref" in expr:
        return expr["ref"] + "".join(f"[{p!r}]" for p in expr.get("path", []))
    if "template" in expr:
        return '"' + "".join(p["lit"].replace("\n", "\\n") if "lit" in p else "{" + describe(p) + "}"
                             for p in expr["template"]) + '"'
    if "join" in expr:
        return f"join({describe(expr['join'])}, {expr.get('sep', '')!r})"
    if "len" in expr:
        return f"len({describe(expr['len'])})"
    if "num" in expr:
        return f"{expr.get('as', 'float')}({describe(expr['num'])})"
    if "basename" in expr:
        return f"basename({describe(expr['basename'])})"
    if "dirname" in expr:
        return f"dirname({describe(expr['dirname'])})"
    if "object" in expr:
        return "{" + ", ".join(f"{k}: {describe(v)}" for k, v in expr["object"].items()) + "}"
    if "array" in expr:
        return "[" + ", ".join(describe(v) for v in expr["array"]) + "]"
    return json.dumps(expr)


# ------------------------------------------------------------------- sources
@dataclass
class Source:
    expr: dict[str, Any]
    value: Any
    rank: float
    kind: str  # item | body | param | output | collection | index | len | join


def _walk(value: Any, path: tuple[Any, ...] = (), depth: int = 0) -> Iterator[tuple[tuple[Any, ...], Any]]:
    yield path, value
    if depth >= MAX_DEPTH:
        return
    if isinstance(value, dict):
        for k in list(value)[:MAX_LIST_ITEMS]:
            yield from _walk(value[k], path + (k,), depth + 1)
    elif isinstance(value, list):
        for i, v in enumerate(value[:MAX_LIST_ITEMS]):
            yield from _walk(v, path + (i,), depth + 1)


def _ref(name: str, path: tuple[Any, ...]) -> dict[str, Any]:
    return {"ref": name, "path": list(path)} if path else {"ref": name}


def sources(ctx: Context) -> list[Source]:
    """Enumerate every value visible in ``ctx`` with a preference rank (lower is better)."""
    out: list[Source] = []

    def add_tree(name: str, value: Any, base_rank: float, kind: str) -> None:
        for path, v in _walk(value):
            out.append(Source(_ref(name, path), v, base_rank + 0.05 * len(path), kind))

    if ctx.item is not MISSING:
        add_tree("item", ctx.item, 0.0, "item")
    for pos, var in enumerate(reversed(ctx.order)):
        if var in ctx.body_vars:
            add_tree(var, ctx.outputs[var], 1.0 + 0.01 * pos, "body")
    for key, val in ctx.params.items():
        add_tree(f"params.{key}", val, 2.0, "param")
    for pos, var in enumerate(reversed(ctx.order)):
        if var not in ctx.body_vars:
            add_tree(var, ctx.outputs[var], 3.0 + 0.01 * pos, "output")
    for name, coll in ctx.collections.items():
        out.append(Source({"ref": name}, coll, 4.0, "collection"))
    if ctx.index is not None:
        out.append(Source({"ref": "index"}, ctx.index, 6.0, "index"))
    # derived: path components, lengths and joins of lists of scalars
    derived: list[Source] = []
    for s in out:
        v = s.value
        if isinstance(v, str) and ("/" in v or "\\" in v) and len(v) < 400 and "\n" not in v:
            b, d = basename(v), dirname(v)
            if b and b != v:
                derived.append(Source({"basename": s.expr}, b, s.rank + 2.5, "path"))
            if d and d != v:
                derived.append(Source({"dirname": s.expr}, d, s.rank + 2.6, "path"))
        if isinstance(v, list) and s.kind != "index":
            derived.append(Source({"len": s.expr}, len(v), s.rank + 4.0, "len"))
            if v and all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in v):
                for sep in JOIN_SEPARATORS:
                    derived.append(Source({"join": s.expr, "sep": sep}, sep.join(to_text(x) for x in v),
                                          s.rank + 3.0 + 0.01 * JOIN_SEPARATORS.index(sep), "join"))
    out.extend(derived)
    if len(out) > MAX_SOURCES:
        out.sort(key=lambda s: s.rank)
        return out[:MAX_SOURCES]
    return out


# ---------------------------------------------------------------- candidates
_NUM_RE = re.compile(r"^\s*-?(?:\d+(?:,\d{3})+|\d+)(?:\.\d+)?\s*$")


def _exact_ok(src: Source, target: Any) -> bool:
    if src.kind in ("join",):
        return isinstance(target, str) and len(target) >= MIN_SUBSTRING and src.value == target
    if is_trivial(target) and src.kind not in ("param", "item"):
        return False
    if src.kind == "len" and isinstance(target, int) and not isinstance(target, bool) and target < 2:
        return False
    return same(src.value, target)


def _text_forms(src: Source) -> str | None:
    v = src.value
    if isinstance(v, str):
        return v if len(v) >= MIN_SUBSTRING or (src.kind in ("param", "item") and len(v) >= 1) else None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        return to_text(v)
    return None


def _bounded(text: str, start: int, end: int, piece: str) -> bool:
    """Short or numeric pieces must not be glued to neighbouring alphanumerics."""
    if len(piece) >= MIN_SUBSTRING and not piece.replace(".", "").isdigit():
        return True
    before = text[start - 1] if start > 0 else ""
    before2 = text[start - 2] if start > 1 else ""
    after = text[end] if end < len(text) else ""
    after2 = text[end + 1] if end + 1 < len(text) else ""
    # a "." only glues when it continues a number (e.g. "5" inside "1.5" or "5.25")
    glued_before = before.isalnum() or (before == "." and before2.isdigit())
    glued_after = after.isalnum() or (after == "." and after2.isdigit())
    return not glued_before and not glued_after


def _cover(target: str, occ: list[tuple[int, int, Source]], key: Any) -> list[dict[str, Any]] | None:
    chosen: list[tuple[int, int, Source]] = []
    taken = [False] * len(target)
    for start, end, src in sorted(occ, key=key):
        if any(taken[start:end]):
            continue
        for i in range(start, end):
            taken[i] = True
        chosen.append((start, end, src))
    if not chosen:
        return None
    chosen.sort(key=lambda t: t[0])
    parts: list[dict[str, Any]] = []
    pos = 0
    for start, end, src in chosen:
        if start > pos:
            parts.append({"lit": target[pos:start]})
        parts.append(src.expr)
        pos = end
    if pos < len(target):
        parts.append({"lit": target[pos:]})
    return parts


def template_candidates(target: str, srcs: list[Source], limit: int = 3) -> list[dict[str, Any]]:
    occ: list[tuple[int, int, Source]] = []
    for src in srcs:
        if src.kind in ("collection", "index"):
            continue
        piece = _text_forms(src)
        if not piece or (piece == target and isinstance(src.value, str)):
            continue  # whole-string equality is an exact match, found elsewhere
        start = target.find(piece)
        while start >= 0:
            if _bounded(target, start, start + len(piece), piece):
                occ.append((start, start + len(piece), src))
            start = target.find(piece, start + 1)
    if not occ:
        return []
    out: list[dict[str, Any]] = []
    for key in (
        lambda t: (-(t[1] - t[0]), t[2].rank, t[0]),
        lambda t: (t[2].rank, -(t[1] - t[0]), t[0]),
        lambda t: (-(t[1] - t[0]) if t[2].kind in ("param", "item") else 0, t[2].rank, t[0]),
    ):
        parts = _cover(target, occ, key)
        if parts and any("lit" not in p for p in parts):
            cand = {"template": parts}
            if cand not in out:
                out.append(cand)
        if len(out) >= limit:
            break
    return out


def candidates(target: Any, ctx: Context, *, srcs: list[Source] | None = None, limit: int = 12) -> list[dict[str, Any]]:
    """Ranked expressions that evaluate to ``target`` in ``ctx`` (constants excluded)."""
    srcs = sources(ctx) if srcs is None else srcs
    found: list[tuple[float, dict[str, Any]]] = []
    seen: set[str] = set()

    def add(rank: float, expr: dict[str, Any]) -> None:
        key = json.dumps(expr, sort_keys=True)
        if key not in seen:
            seen.add(key)
            found.append((rank, expr))

    for s in srcs:
        if _exact_ok(s, target):
            add(s.rank, s.expr)
    if isinstance(target, (int, float)) and not isinstance(target, bool) and not is_trivial(target):
        for s in srcs:
            if isinstance(s.value, str) and _NUM_RE.match(s.value) and s.kind not in ("join",):
                try:
                    f = float(s.value.strip().replace(",", ""))
                except ValueError:
                    continue
                if f == target:
                    add(s.rank + 0.5, {"num": s.expr, "as": "int" if isinstance(target, int) else "float"})
    if isinstance(target, str) and target:
        for i, t in enumerate(template_candidates(target, srcs)):
            add(8.0 + i, t)
    found.sort(key=lambda x: x[0])
    return [e for _, e in found[:limit]]
