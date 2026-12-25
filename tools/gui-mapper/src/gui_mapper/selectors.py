"""Selector language: parser, resolver and a ranked, uniqueness-verified generator.

Grammar (whitespace = descendant combinator, ``>`` = child combinator)::

    selector   := index_path | compound (combinator compound)*
    index_path := "/" [int ("/" int)*]                 e.g. /0/2/1  (child indexes from the root)
    compound   := [role | "*"] ["#" id] predicate* pseudo*
    predicate  := "[" attr [op value [" i"]] "]"        ops: = != *= ^= $= ~= (regex)
    pseudo     := ":nth(" int ")"                        0-based index among the step's matches
                | ":enabled" | ":disabled" | ":checked" | ":focused" | ":visible" | ":interactive"

Attributes: ``name``, ``id`` (automation id), ``class``, ``value``, ``role``, ``description``,
``source_role``; then any key of ``attrs`` (``placeholder``, ``field``, ``href``…); then any state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .model import Element, UITree
from .roles import GROUPING_ROLES, is_interactive


class SelectorError(ValueError):
    pass


@dataclass
class Predicate:
    attr: str
    op: str | None = None  # None = attribute present / truthy
    value: str = ""
    ignore_case: bool = False

    def matches(self, el: Element) -> bool:
        actual = attr_value(el, self.attr)
        if self.op is None:
            return actual not in (None, "", False)
        if actual is None:
            return self.op == "!="
        a = _stringify(actual)
        v = self.value
        if self.ignore_case:
            a, v = a.lower(), v.lower()
        if self.op == "=":
            return a == v
        if self.op == "!=":
            return a != v
        if self.op == "*=":
            return v in a
        if self.op == "^=":
            return a.startswith(v)
        if self.op == "$=":
            return a.endswith(v)
        if self.op == "~=":
            try:
                return re.search(self.value, _stringify(actual), re.I if self.ignore_case else 0) is not None
            except re.error as exc:
                raise SelectorError(f"bad regex {self.value!r}: {exc}") from exc
        raise SelectorError(f"unknown operator {self.op!r}")


@dataclass
class Compound:
    role: str | None = None
    ident: str | None = None
    predicates: list[Predicate] = field(default_factory=list)
    pseudos: list[str] = field(default_factory=list)
    nth: int | None = None
    combinator: str = " "  # how this step relates to the previous one: " " descendant, ">" child

    def matches(self, el: Element) -> bool:
        if self.role not in (None, "*") and el.role != self.role:
            return False
        if self.ident is not None and el.automation_id != self.ident:
            return False
        for p in self.pseudos:
            if p == "enabled" and not el.enabled or p == "disabled" and el.enabled:
                return False
            if p == "checked" and el.states.get("checked") is not True:
                return False
            if p == "focused" and not el.states.get("focused"):
                return False
            if p == "visible" and not el.visible:
                return False
            if p == "interactive" and not is_interactive(el.role):
                return False
        return all(pr.matches(el) for pr in self.predicates)


@dataclass
class Selector:
    steps: list[Compound] = field(default_factory=list)
    index_path: tuple[int, ...] | None = None
    text: str = ""


_PSEUDOS = ("enabled", "disabled", "checked", "focused", "visible", "interactive")
_CORE = {"name": "name", "id": "automation_id", "automation_id": "automation_id", "class": "class_name",
         "class_name": "class_name", "value": "value", "role": "role", "description": "description",
         "source_role": "source_role"}


def attr_value(el: Element, attr: str) -> Any:
    if attr in _CORE:
        return getattr(el, _CORE[attr])
    if attr in el.attrs:
        return el.attrs[attr]
    if attr in el.states:
        return el.states[attr]
    return None


def _stringify(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return ",".join(map(str, v))
    return str(v)


# --------------------------------------------------------------------------- parsing


class _Lexer:
    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def eof(self) -> bool:
        return self.i >= len(self.s)

    def skip_ws(self) -> bool:
        start = self.i
        while not self.eof() and self.s[self.i].isspace():
            self.i += 1
        return self.i > start

    def ident(self, chars: str = r"[A-Za-z0-9_\-.$]+") -> str:
        m = re.compile(chars).match(self.s, self.i)
        if not m:
            raise SelectorError(f"expected identifier at {self.i} in {self.s!r}")
        self.i = m.end()
        return m.group(0)

    def string(self, bare: str = r"[A-Za-z0-9_\-.$]+") -> str:
        q = self.peek()
        if q not in ("'", '"'):
            return self.ident(bare)
        self.i += 1
        out = []
        while True:
            if self.eof():
                raise SelectorError(f"unterminated string in {self.s!r}")
            ch = self.s[self.i]
            if ch == "\\" and self.i + 1 < len(self.s):
                out.append(self.s[self.i + 1])
                self.i += 2
                continue
            self.i += 1
            if ch == q:
                return "".join(out)
            out.append(ch)


def parse_selector(text: str) -> Selector:
    src = text.strip()
    if not src:
        raise SelectorError("empty selector")
    if src.startswith("/"):
        if src == "/":
            return Selector(index_path=(), text=src)
        parts = src[1:].split("/")
        if any(not (p.isascii() and p.isdigit()) for p in parts):
            raise SelectorError(f"bad index path {src!r}")
        return Selector(index_path=tuple(int(p) for p in parts), text=src)
    lx = _Lexer(src)
    steps: list[Compound] = []
    combinator = " "
    while True:
        lx.skip_ws()
        if lx.eof():
            break
        if lx.peek() == ">":
            if not steps:
                raise SelectorError(f"selector cannot start with '>': {src!r}")
            combinator = ">"
            lx.i += 1
            lx.skip_ws()
        comp = Compound(combinator=combinator)
        combinator = " "
        if lx.peek() == "*":
            comp.role = "*"
            lx.i += 1
        elif re.match(r"[A-Za-z]", lx.peek() or ""):
            comp.role = lx.ident().lower()
        progressed = comp.role is not None
        while not lx.eof() and lx.peek() in "#[:":
            progressed = True
            ch = lx.peek()
            lx.i += 1
            if ch == "#":
                comp.ident = lx.string()
            elif ch == "[":
                lx.skip_ws()
                attr = lx.ident(r"[A-Za-z0-9_\-.]+")
                lx.skip_ws()
                m = re.compile(r"(\*=|\^=|\$=|~=|!=|=)").match(lx.s, lx.i)
                pred = Predicate(attr=attr)
                if m:
                    lx.i = m.end()
                    lx.skip_ws()
                    pred.op = m.group(1)
                    pred.value = lx.string(r"[^\]\s]+")
                    lx.skip_ws()
                    nxt = lx.s[lx.i + 1:lx.i + 2]
                    if lx.peek() in ("i", "I") and (nxt == "]" or nxt.isspace()):
                        pred.ignore_case = True
                        lx.i += 1
                        lx.skip_ws()
                if lx.peek() != "]":
                    raise SelectorError(f"expected ']' at {lx.i} in {src!r}")
                lx.i += 1
                comp.predicates.append(pred)
            else:
                name = lx.ident().lower()
                if name == "nth":
                    m = re.compile(r"\(\s*(-?\d+)\s*\)").match(lx.s, lx.i)
                    if not m:
                        raise SelectorError(f"expected :nth(N) in {src!r}")
                    comp.nth = int(m.group(1))
                    lx.i = m.end()
                elif name in _PSEUDOS:
                    comp.pseudos.append(name)
                else:
                    raise SelectorError(f"unknown pseudo-class :{name}")
        if not progressed:
            raise SelectorError(f"unexpected {lx.peek()!r} at {lx.i} in {src!r}")
        steps.append(comp)
        if not lx.eof() and not lx.peek().isspace() and lx.peek() != ">":
            raise SelectorError(f"unexpected {lx.peek()!r} at {lx.i} in {src!r}")
    return Selector(steps=steps, text=src)


# --------------------------------------------------------------------------- resolving


Match = tuple[tuple[int, ...], Element]


class SelectorIndex:
    """Per-tree index (element list, role buckets, element → path, memoised results) shared by the
    many resolutions done while generating selectors. Build a new one after mutating the tree's structure."""

    def __init__(self, tree: UITree) -> None:
        self.tree = tree
        self.items: list[Match] = list(tree.walk())
        self.by_role: dict[str, list[Match]] = {}
        self.path_by_id: dict[int, tuple[int, ...]] = {}
        for path, el in self.items:
            self.by_role.setdefault(el.role, []).append((path, el))
            self.path_by_id[id(el)] = path
        self.cache: dict[str, list[Match]] = {}

    def path_of(self, el: Element) -> tuple[int, ...] | None:
        return self.path_by_id.get(id(el))


def _candidates(index: SelectorIndex, step: Compound, contexts: list[Match] | None) -> list[Match]:
    pool = index.by_role.get(step.role, []) if step.role not in (None, "*") else index.items
    if contexts is None:
        return pool
    out: list[Match] = []
    for cpath, cel in contexts:
        n = len(cpath)
        if step.combinator == ">":
            out.extend((cpath + (i,), ch) for i, ch in enumerate(cel.children))
        else:
            out.extend((p, e) for p, e in pool if len(p) > n and p[:n] == cpath)
    return out


def resolve(tree: UITree, selector: str | Selector, index: SelectorIndex | None = None) -> list[Match]:
    """All ``(index_path, element)`` matches of *selector*, in document order."""
    key = selector if isinstance(selector, str) else None
    if index is not None and key is not None and key in index.cache:
        return index.cache[key]
    sel = parse_selector(selector) if isinstance(selector, str) else selector
    if sel.index_path is not None:
        el = tree.element_at(sel.index_path)
        return [(sel.index_path, el)] if el is not None else []
    idx = index or SelectorIndex(tree)
    contexts: list[Match] | None = None
    for step in sel.steps:
        found: list[Match] = []
        seen: set[tuple[int, ...]] = set()
        for path, el in _candidates(idx, step, contexts):
            if path in seen:
                continue
            if step.matches(el):
                seen.add(path)
                found.append((path, el))
        found.sort(key=lambda m: m[0])
        if step.nth is not None:
            i = step.nth
            found = [found[i]] if -len(found) <= i < len(found) else []
        contexts = found
        if not contexts:
            break
    result = contexts or []
    if index is not None and key is not None:
        index.cache[key] = result
    return result


def resolve_one(tree: UITree, selector: str) -> Element | None:
    hits = resolve(tree, selector)
    return hits[0][1] if len(hits) == 1 else None


# --------------------------------------------------------------------------- generation


def quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def format_id(ident: str) -> str:
    return "#" + (ident if re.fullmatch(r"[A-Za-z0-9_\-.$]+", ident) else quote(ident))


_UNSTABLE_ID = re.compile(
    r"(^\d+$)|(\d{5,})|([0-9a-f]{8,})|(^:r[0-9a-z]+:$)|(^(ember|ext-gen|ext-comp|yui_|gwt-uid-|mui-|react-select-|headlessui-|radix-)[\w-]*\d)"
    r"|(^[0-9a-f]{8}-[0-9a-f]{4}-)|(^__)", re.I)


def is_stable_id(ident: str, platform: str = "") -> bool:
    if not ident:
        return False
    if (platform.startswith("windows") or platform in ("uia", "win32")) and re.fullmatch(r"\d{1,5}", ident):
        return True  # Win32 dialog control ids are resource ids, stable across runs
    return _UNSTABLE_ID.search(ident) is None


def _role_name(el: Element) -> str:
    return f"{el.role}[name={quote(el.name)}]" if el.name else el.role


@dataclass
class Candidate:
    selector: str
    kind: str
    score: int

    def to_dict(self) -> dict[str, Any]:
        return {"selector": self.selector, "kind": self.kind, "score": self.score}


def _unique_is(tree: UITree, selector: str, path: tuple[int, ...], index: SelectorIndex | None = None) -> bool:
    hits = resolve(tree, selector, index)
    return len(hits) == 1 and hits[0][0] == path


def generate_selectors(tree: UITree, target: Element | tuple[int, ...], limit: int = 5,
                       index: SelectorIndex | None = None) -> list[Candidate]:
    """Ranked, verified-unique selectors for *target* (best first). The index path is always last."""
    index = index or SelectorIndex(tree)
    path = target if isinstance(target, tuple) else index.path_of(target)
    if path is None:
        raise SelectorError("element is not part of this tree")
    el = tree.element_at(path)
    if el is None:
        raise SelectorError("element is not part of this tree")
    out: list[Candidate] = []

    def add(sel: str, kind: str, score: int) -> bool:
        if any(c.selector == sel for c in out):
            return True
        if _unique_is(tree, sel, path, index):
            out.append(Candidate(sel, kind, score))
            return True
        return False

    if el.automation_id:
        stable = is_stable_id(el.automation_id, tree.platform)
        if not add(format_id(el.automation_id), "automation_id", 100 if stable else 35):
            add(f"{el.role}{format_id(el.automation_id)}", "role+automation_id", 95 if stable else 33)
    if el.name:
        add(_role_name(el), "role+name", 90)
    for key, score in (("placeholder", 80), ("field", 80), ("href", 70)):
        v = el.attrs.get(key)
        if isinstance(v, str) and v:
            add(f"{el.role}[{key}={quote(v)}]", f"role+{key}", score)
    # scoped by the nearest ancestors that have a unique selector themselves
    if len(out) < limit or max((c.score for c in out), default=0) < 75:
        for depth, anc in enumerate(tree.ancestors(path)[:6]):
            anc_path = path[: len(path) - 1 - depth]
            anc_sel = None
            if anc.automation_id and is_stable_id(anc.automation_id, tree.platform) and _unique_is(tree, format_id(anc.automation_id), anc_path, index):
                anc_sel = format_id(anc.automation_id)
            elif anc.name and (anc.role in GROUPING_ROLES or anc.role in ("list", "listbox", "table", "tablist", "radiogroup", "tree")) \
                    and _unique_is(tree, _role_name(anc), anc_path, index):
                anc_sel = _role_name(anc)
            if anc_sel is None:
                continue
            if add(f"{anc_sel} {_role_name(el)}", "scoped", 75 if el.name else 65):
                break
            if el.name and add(f"{anc_sel} {el.role}", "scoped", 60):
                break
    if len(out) < limit or max((c.score for c in out), default=0) < 40:
        base = _role_name(el)
        hits = resolve(tree, base, index)
        idx = next((i for i, (p, _) in enumerate(hits) if p == path), None)
        if idx is not None:
            add(f"{base}:nth({idx})", "nth", 40 if el.name else 30)
    out.sort(key=lambda c: -c.score)
    idx_cand = Candidate("/" + "/".join(map(str, path)), "index_path", 10)
    if limit <= 1:
        return [out[0]] if out else [idx_cand]
    out = out[: limit - 1]
    out.append(idx_cand)
    return out


def best_selector(tree: UITree, target: Element | tuple[int, ...], index: SelectorIndex | None = None) -> str:
    return generate_selectors(tree, target, limit=2, index=index)[0].selector


def selector_report(tree: UITree, interactive_only: bool = True, limit: int = 4) -> list[dict[str, Any]]:
    rows = []
    index = SelectorIndex(tree)
    for path, el in index.items:
        if interactive_only and not is_interactive(el.role):
            continue
        cands = generate_selectors(tree, path, limit=limit, index=index)
        rows.append({"path": "/" + "/".join(map(str, path)), "element": el.label(), "best": cands[0].selector,
                     "score": cands[0].score, "candidates": [c.to_dict() for c in cands]})
    return rows
