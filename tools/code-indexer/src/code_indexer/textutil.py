"""Identifier splitting, text normalisation, abbreviations and synonyms for search."""
from __future__ import annotations

import re
from functools import lru_cache

_WORD = re.compile(r"[\w$]+")
_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?(?:[a-z]|[^\W\d_A-Za-z])+|[A-Z]+|\d+")

STOPWORDS = frozenset("""
a an and are as at be been but by for from has have if in into is it its of on or that the their then
there these this those to was were will with which while who whom why how what when where can could
should would may might must do does did done not no yes so than too very via per each any all some
such only own same other also just about above after again against before below between both during
further here more most once out over under until up down off we you your our they them he she i me my
self cls none true false return returns returned def function var let const new
""".split())

ABBREVIATIONS = {
    "cfg": "config", "conf": "config", "msg": "message", "req": "request", "res": "response",
    "resp": "response", "db": "database", "num": "number", "idx": "index", "str": "string",
    "fn": "function", "func": "function", "auth": "authentication", "impl": "implementation",
    "util": "utility", "utils": "utility", "mgr": "manager", "svc": "service", "repo": "repository",
    "ctx": "context", "env": "environment", "arg": "argument", "args": "argument", "param": "parameter",
    "params": "parameter", "val": "value", "err": "error", "btn": "button", "calc": "calculate",
    "init": "initialize", "info": "information", "id": "identifier", "ids": "identifier",
    "tmp": "temporary", "temp": "temporary", "dir": "directory", "addr": "address", "qty": "quantity",
    "amt": "amount", "pwd": "password", "usr": "user", "lib": "library", "pkg": "package",
    "doc": "document", "docs": "document", "src": "source", "dst": "destination", "dest": "destination",
    "async": "asynchronous", "sync": "synchronize", "ttl": "expiry", "url": "url", "uri": "url",
}

SYNONYM_GROUPS = [
    ["delete", "remove", "drop", "erase", "destroy", "unlink", "purge", "clear"],
    ["create", "make", "build", "add", "insert", "new", "construct"],
    ["get", "fetch", "retrieve", "load", "read", "find", "lookup", "query"],
    ["update", "modify", "edit", "change", "set", "patch", "apply"],
    ["config", "setting", "option", "configuration", "preference"],
    ["authentication", "login", "authenticate", "authorization", "credential", "token", "session"],
    ["error", "exception", "failure", "fault", "problem"],
    ["initialize", "setup", "bootstrap", "start", "boot"],
    ["parse", "decode", "deserialize", "unmarshal"],
    ["serialize", "encode", "dump", "stringify", "marshal"],
    ["total", "sum", "aggregate"],
    ["price", "cost", "amount", "charge", "fee"],
    ["user", "account", "member", "customer", "client"],
    ["validate", "check", "verify", "ensure", "assert"],
    ["send", "post", "publish", "emit", "dispatch", "notify"],
    ["request", "http", "api", "endpoint"],
    ["database", "sql", "store", "storage", "repository", "persistence"],
    ["cache", "memo", "memoize"],
    ["log", "logger", "logging", "trace"],
    ["calculate", "compute", "calc", "evaluate"],
    ["discount", "coupon", "promotion", "rebate"],
    ["tax", "vat", "duty"],
    ["inventory", "stock", "warehouse"],
    ["order", "purchase", "checkout"],
    ["cart", "basket", "bag"],
    ["item", "product", "sku", "article"],
    ["list", "enumerate", "collection", "array"],
    ["file", "path", "document"],
    ["connect", "connection", "socket", "link"],
    ["render", "draw", "display", "show", "paint"],
    ["test", "spec"],
]

_SYN: dict[str, set[str]] = {}


@lru_cache(maxsize=65536)
def stem(word: str) -> str:
    """A tiny, deterministic suffix stripper: plurals, -ing, -ed, and a trailing silent 'e'.

    ``calculate``/``calculating``/``calculated`` all map to ``calculat``.
    """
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


def _build_synonyms() -> None:
    for group in SYNONYM_GROUPS:
        stems = {stem(w) for w in group}
        for s in stems:
            _SYN.setdefault(s, set()).update(stems - {s})


_build_synonyms()


@lru_cache(maxsize=65536)
def split_identifier(name: str) -> tuple[str, ...]:
    """``parseHTTPResponse2_fast`` -> ('parse', 'http', 'response', '2', 'fast')."""
    parts: list[str] = []
    for chunk in re.split(r"[_$\-.\s/]+", name):
        if not chunk:
            continue
        found = _SPLIT.findall(chunk)
        parts.extend(p.lower() for p in found if p)
    return tuple(parts)


def normalise(word: str) -> str:
    w = word.lower()
    w = ABBREVIATIONS.get(w, w)
    return stem(w)


def tokenize(text: str, keep_stopwords: bool = False) -> list[str]:
    """Tokenize code or prose into normalised search terms (identifier-aware)."""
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
        joined = raw.lower().strip("_$")
        if len(pieces) > 1 and joined and joined not in STOPWORDS:
            out.append(joined)
    return out


def synonyms(term: str) -> set[str]:
    return set(_SYN.get(term, ()))


def expand_query(text: str, use_synonyms: bool = True, synonym_weight: float = 0.5) -> dict[str, float]:
    """Query terms with weights; synonyms get ``synonym_weight`` unless they are query terms."""
    terms: dict[str, float] = {}
    for t in tokenize(text):
        terms[t] = 1.0
    if use_synonyms:
        for t in list(terms):
            for s in synonyms(t):
                if s not in terms:
                    terms[s] = synonym_weight
    return terms
