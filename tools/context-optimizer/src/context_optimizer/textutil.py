"""Identifier-aware text processing shared by scoring, dedup and evaluation."""
from __future__ import annotations

import re
from functools import lru_cache

_WORD = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*|\d+")
_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_IDENT = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_PATHLIKE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w-]+\.(?:py|pyi|js|jsx|ts|tsx|mjs|cjs|go|rs|java|rb|c|h|cpp|hpp|cs|"
                       r"md|rst|txt|json|jsonl|yaml|yml|toml|ini|cfg|log|sh|sql|html|css))(?![\w])")
_BACKTICK = re.compile(r"`([^`\n]{1,120})`")
_CODEISH = re.compile(r"\b(?:[a-z]+(?:[A-Z][a-z0-9]*)+|[A-Za-z]+(?:_[A-Za-z0-9]+)+|[A-Z][a-z]+(?:[A-Z][a-z0-9]*)+)\b"
                      r"|\b[A-Za-z_]\w*(?=\()")

STOPWORDS = frozenset("""
a an and are as at be but by for from has have how i if in into is it its me my of on or our so that the their
then there these this to was we were what when where which while who why will with you your can could should would
do does did not no yes all any each get set new use using used make made need needs want please also just only
self cls this none null true false return def function class const let var import export from async await
""".split())

ABBREVIATIONS = {
    "cfg": "config", "conf": "config", "configuration": "config", "configure": "config", "configured": "config",
    "configuring": "config", "configurable": "config", "configs": "config", "msg": "message", "msgs": "message",
    "err": "error", "exc": "exception", "req": "request", "res": "response", "resp": "response",
    "ctx": "context", "db": "database", "auth": "authentication", "authn": "authentication",
    "repo": "repository", "dir": "directory", "fn": "function", "func": "function", "impl": "implementation",
    "init": "initialize", "tmp": "temp", "num": "number", "idx": "index", "util": "utility", "utils": "utility",
    "env": "environment", "params": "parameter", "param": "parameter", "args": "argument", "arg": "argument",
    "calc": "calculate", "info": "information", "doc": "document", "docs": "document", "spec": "specification",
}

SYNONYM_GROUPS = [
    ["delete", "remove", "drop", "erase", "purge"],
    ["create", "add", "insert", "make", "new"],
    ["get", "fetch", "load", "read", "retrieve"],
    ["save", "store", "persist", "write"],
    ["error", "exception", "failure", "fault"],
    ["bug", "error", "issue", "defect"],
    ["config", "setting", "option", "preference"],
    ["authentication", "login", "signin", "credential"],
    ["calculate", "compute", "sum", "total"],
    ["price", "cost", "amount", "fee"],
    ["cart", "basket"],
    ["user", "account", "customer"],
    ["test", "spec", "check", "verify"],
    ["start", "run", "launch", "execute"],
    ["retry", "backoff", "attempt"],
    ["parse", "decode", "deserialize"],
    ["serialize", "encode", "dump"],
    ["slow", "latency", "performance", "timeout"],
]


@lru_cache(maxsize=65536)
def stem(word: str) -> str:
    """Small deterministic suffix stripper (plural, -ing, -ed, silent e)."""
    w = word
    if len(w) <= 3 or w.isdigit():
        return w
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("es") and (w[-3] in "sxz" or w.endswith(("ches", "shes"))):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    elif w.endswith("ing") and len(w) > 5:
        w = w[:-3]
        if len(w) > 2 and w[-1] == w[-2] and w[-1] not in "lsz":
            w = w[:-1]
    elif w.endswith("ed") and len(w) > 4:
        w = w[:-2]
        if len(w) > 2 and w[-1] == w[-2] and w[-1] not in "lsz":
            w = w[:-1]
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    return w


_SYN: dict[str, set[str]] = {}
for _group in SYNONYM_GROUPS:
    _stems = {stem(w) for w in _group}
    for _s in _stems:
        _SYN.setdefault(_s, set()).update(_stems - {_s})


@lru_cache(maxsize=65536)
def split_identifier(name: str) -> tuple[str, ...]:
    parts: list[str] = []
    for chunk in re.split(r"[_$\-.\s/]+", name):
        if chunk:
            parts.extend(p.lower() for p in _SPLIT.findall(chunk))
    return tuple(parts)


def normalise(word: str) -> str:
    w = word.lower()
    return stem(ABBREVIATIONS.get(w, w))


def terms(text: str, keep_stopwords: bool = False) -> list[str]:
    """Normalised search terms: identifiers are split into parts and also kept whole."""
    out: list[str] = []
    for m in _WORD.finditer(text or ""):
        raw = m.group(0)
        pieces = split_identifier(raw)
        for p in pieces:
            if len(p) < 2 and not p.isdigit():
                continue
            if not keep_stopwords and p in STOPWORDS:
                continue
            out.append(normalise(p))
        if len(pieces) > 1:
            joined = raw.lower().strip("_$")
            if joined and joined not in STOPWORDS:
                out.append(joined)
    return out


def synonyms(term: str) -> set[str]:
    return set(_SYN.get(term, ()))


def expand(query_terms: list[str], weight: float = 0.5) -> dict[str, float]:
    q: dict[str, float] = {}
    for t in query_terms:
        q[t] = 1.0
    for t in list(q):
        for s in synonyms(t):
            q.setdefault(s, weight)
    return q


def identifiers(text: str) -> set[str]:
    """Raw identifiers (as written) appearing in text, lower-cased, without stopwords."""
    return {m.group(0).lower() for m in _IDENT.finditer(text or "")
            if len(m.group(0)) > 2 and m.group(0).lower() not in STOPWORDS}


def mentions(task: str) -> dict[str, set[str]]:
    """Explicit mentions in a task: file paths/names and code-like symbols."""
    paths = {m.group(1) for m in _PATHLIKE.finditer(task)}
    symbols: set[str] = set()
    for m in _BACKTICK.finditer(task):
        inner = m.group(1).strip()
        if _PATHLIKE.fullmatch(inner) or "/" in inner and "." in inner.rsplit("/", 1)[-1]:
            paths.add(inner)
            continue
        for ident in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", inner):
            if len(ident) > 2 and ident.lower() not in STOPWORDS:
                symbols.add(ident)
    for m in _CODEISH.finditer(task):
        s = m.group(0)
        if s.lower() not in STOPWORDS and len(s) > 2:
            symbols.add(s)
    # dotted references like pricing.apply_discount -> both parts
    for m in re.finditer(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b", task):
        if not _PATHLIKE.fullmatch(m.group(0)):
            symbols.update(x for x in m.groups() if len(x) > 2 and x.lower() not in STOPWORDS)
    return {"paths": paths, "symbols": symbols}
