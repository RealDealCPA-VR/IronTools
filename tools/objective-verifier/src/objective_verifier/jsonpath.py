"""A small, dependency-free JSONPath subset.

Supported: ``$`` root, ``.key``, ``['key']`` / ``["key"]``, ``[n]`` (negative allowed), ``[*]`` /
``.*`` wildcards, ``..key`` recursive descent, and a trailing ``.length()``. Keys may also be
written without the leading ``$`` (``a.b[0]``).
"""
from __future__ import annotations

import re
from typing import Any

_TOKEN = re.compile(
    r"""
    \.\.(?P<rkey>[A-Za-z_$][\w$-]*|\*)        # ..key  recursive descent
  | \.(?P<key>[A-Za-z_$][\w$-]*|\*)           # .key   or .*
  | \[\s*(?P<idx>-?\d+)\s*\]                   # [0]
  | \[\s*\*\s*\]                               # [*]
  | \[\s*(?P<q>['"])(?P<qkey>.*?)(?P=q)\s*\]   # ['key']
    """,
    re.VERBOSE,
)


class JsonPathError(ValueError):
    pass


def tokenize(path: str) -> list[tuple[str, Any]]:
    p = path.strip()
    if not p:
        raise JsonPathError("empty JSONPath")
    length = False
    if p.endswith(".length()"):
        p, length = p[: -len(".length()")], True
    if p.startswith("$"):
        p = p[1:]
    elif p and not p.startswith((".", "[")):
        p = "." + p
    tokens: list[tuple[str, Any]] = []
    pos = 0
    while pos < len(p):
        m = _TOKEN.match(p, pos)
        if not m:
            raise JsonPathError(f"cannot parse JSONPath {path!r} at {p[pos:]!r}")
        if m.group("rkey") is not None:
            tokens.append(("recurse", m.group("rkey")))
        elif m.group("key") is not None:
            tokens.append(("wild", None) if m.group("key") == "*" else ("key", m.group("key")))
        elif m.group("idx") is not None:
            tokens.append(("index", int(m.group("idx"))))
        elif m.group("qkey") is not None:
            tokens.append(("key", m.group("qkey")))
        else:
            tokens.append(("wild", None))
        pos = m.end()
    if length:
        tokens.append(("length", None))
    return tokens


def _walk_all(node: Any) -> list[Any]:
    out = [node]
    if isinstance(node, dict):
        for v in node.values():
            out.extend(_walk_all(v))
    elif isinstance(node, list):
        for v in node:
            out.extend(_walk_all(v))
    return out


def find(data: Any, path: str) -> list[Any]:
    """Return every value matched by ``path`` (empty list if none)."""
    current = [data]
    for kind, arg in tokenize(path):
        nxt: list[Any] = []
        for node in current:
            if kind == "key":
                if isinstance(node, dict) and arg in node:
                    nxt.append(node[arg])
            elif kind == "index":
                if isinstance(node, list) and -len(node) <= arg < len(node):
                    nxt.append(node[arg])
            elif kind == "wild":
                if isinstance(node, dict):
                    nxt.extend(node.values())
                elif isinstance(node, list):
                    nxt.extend(node)
            elif kind == "recurse":
                for sub in _walk_all(node):
                    if arg == "*":
                        if isinstance(sub, dict):
                            nxt.extend(sub.values())
                        elif isinstance(sub, list):
                            nxt.extend(sub)
                    elif isinstance(sub, dict) and arg in sub:
                        nxt.append(sub[arg])
            elif kind == "length":
                if isinstance(node, (list, dict, str)):
                    nxt.append(len(node))
        current = nxt
    return current


def is_multi(path: str) -> bool:
    """Whether the path can produce several matches (wildcards / recursion)."""
    return any(k in ("wild", "recurse") for k, _ in tokenize(path))


def first(data: Any, path: str) -> tuple[bool, Any]:
    vals = find(data, path)
    return (True, vals[0]) if vals else (False, None)
