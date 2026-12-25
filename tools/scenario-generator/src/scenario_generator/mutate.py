"""Mutation fuzzing for example records: structure-aware operators applied at seeded random paths."""
from __future__ import annotations

import copy
import json
import math
import random
from typing import Any, Callable, Iterable

from .synth import Scenario, rng_for

Path_ = tuple


def walk(value: Any, path: Path_ = ()) -> list[tuple[Path_, Any]]:
    """All (path, value) pairs below the root (the root itself excluded), depth-first."""
    out: list[tuple[Path_, Any]] = []
    if isinstance(value, dict):
        for k, v in value.items():
            out.append(((*path, k), v))
            out.extend(walk(v, (*path, k)))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            out.append(((*path, i), v))
            out.extend(walk(v, (*path, i)))
    return out


def get_at(value: Any, path: Path_) -> Any:
    for p in path:
        value = value[p]
    return value


def set_at(value: Any, path: Path_, new: Any) -> Any:
    if not path:
        return new
    parent = get_at(value, path[:-1])
    parent[path[-1]] = new
    return value


def delete_at(value: Any, path: Path_) -> Any:
    parent = get_at(value, path[:-1])
    if isinstance(parent, dict):
        parent.pop(path[-1])
    else:
        parent.pop(path[-1])
    return value


def path_str(path: Path_) -> str:
    return "$" + "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path)


# -----------------------------------------------------------------------------------------------------
# operators: (record, path, value, rng) -> (new_record, note) or None when not applicable
# -----------------------------------------------------------------------------------------------------
Op = Callable[[Any, Path_, Any, random.Random], "tuple[Any, str] | None"]


def _drop(rec: Any, path: Path_, v: Any, rng: random.Random):
    return delete_at(rec, path), "removed"


def _null(rec: Any, path: Path_, v: Any, rng: random.Random):
    if v is None:
        return None
    return set_at(rec, path, None), f"{_short(v)} -> null"


def _type_swap(rec: Any, path: Path_, v: Any, rng: random.Random):
    if isinstance(v, bool):
        new = rng.choice(["true", 1, None])
    elif isinstance(v, (int, float)):
        new = rng.choice([str(v), [v], {"value": v}, bool(v)])
    elif isinstance(v, str):
        try:
            cand = float(v.replace(",", ""))
            if not math.isfinite(cand):
                raise ValueError("non-finite")
            new = cand
        except ValueError:
            new = rng.choice([len(v), [v], {"value": v}, v == ""])
    elif isinstance(v, list):
        new = rng.choice([{str(i): x for i, x in enumerate(v)}, ",".join(map(str, v)), len(v)])
    elif isinstance(v, dict):
        new = rng.choice([list(v.values()), str(v), None])
    else:
        new = "null"
    return set_at(rec, path, new), f"{type(v).__name__} -> {type(new).__name__}"


def _boundary(rec: Any, path: Path_, v: Any, rng: random.Random):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    cands = [0, -1, 1, -v if v else -1, v + 1, v - 1, 2 ** 31 - 1, 2 ** 31, -(2 ** 31) - 1, 2 ** 53 + 1, 10 ** 12]
    if isinstance(v, float):
        cands += [v + 0.005, round(v, 0), 1e-9, -0.0, 1e300]
    new = rng.choice([c for c in cands if c != v] or [0])
    return set_at(rec, path, new), f"{v} -> {new}"


def _string(rec: Any, path: Path_, v: Any, rng: random.Random):
    if not isinstance(v, str):
        return None
    ops: list[tuple[str, Callable[[str], str]]] = [
        ("empty", lambda s: ""),
        ("truncate", lambda s: s[: max(0, len(s) // 2)]),
        ("repeat", lambda s: (s or "x") * rng.choice([2, 10, 500])),
        ("upper", lambda s: s.upper() if s != s.upper() else s.lower()),
        ("pad", lambda s: f"  {s} \t"),
        ("unicode", lambda s: s[: len(s) // 2] + rng.choice(["\u200b", "\u202e", "é", "😀", "\u0000", "Ω"]) + s[len(s) // 2:]),
        ("special", lambda s: s + rng.choice(["'", "\"", ";--", "<", "%s", "{0}", "\\", "\n"])),
        ("bitflip", lambda s: _bitflip(s, rng)),
        ("digits", lambda s: "".join(rng.choice("0123456789") if c.isdigit() else c for c in s)),
    ]
    name, fn = rng.choice(ops)
    new = fn(v)
    if new == v:
        new = v + "\u200b"
        name = "zero-width append"
    return set_at(rec, path, new), f"string {name}"


def _bitflip(s: str, rng: random.Random) -> str:
    if not s:
        return "\x01"
    i = rng.randrange(len(s))
    c = chr((ord(s[i]) ^ (1 << rng.randrange(5))) or 1)
    return s[:i] + c + s[i + 1:]


def _array(rec: Any, path: Path_, v: Any, rng: random.Random):
    if not isinstance(v, list):
        return None
    choices = ["empty", "duplicate", "shuffle", "remove", "grow"] if v else ["empty_add"]
    op = rng.choice(choices)
    new = copy.deepcopy(v)
    if op == "empty":
        new = []
    elif op == "duplicate":
        new.append(copy.deepcopy(rng.choice(v)))
    elif op == "shuffle":
        rng.shuffle(new)
        if new == v:
            new = list(reversed(new))
    elif op == "remove":
        new.pop(rng.randrange(len(new)))
    elif op == "grow":
        new = new * rng.choice([3, 50])
    else:
        new = [None]
    return set_at(rec, path, new), f"array {op}"


def _add_field(rec: Any, path: Path_, v: Any, rng: random.Random):
    if not isinstance(v, dict):
        return None
    key = rng.choice(["__proto__", "unexpected", "id", "constructor", "", "x" * 64])
    actual = key
    while actual in v:
        actual += "_extra"
    v[actual] = rng.choice([None, "surprise", 1, [], {}])
    return rec, f"added property {actual!r}"


OPERATORS: dict[str, tuple[str, Op]] = {
    "drop_field": ("remove a property / array element", _drop),
    "null": ("replace a value with null", _null),
    "type_swap": ("replace a value with one of another JSON type", _type_swap),
    "boundary": ("replace a number with a boundary / overflow value", _boundary),
    "string": ("string mutation: empty, truncate, repeat, case, pad, unicode, special chars, bit flip", _string),
    "array": ("array mutation: empty, duplicate, shuffle, remove, grow", _array),
    "add_field": ("add an unexpected property", _add_field),
}


def mutate_record(record: Any, rng: random.Random, operators: Iterable[str] | None = None,
                  max_tries: int = 50) -> tuple[Any, dict[str, Any]] | None:
    ops = list(operators or OPERATORS)
    targets = walk(record)
    whole = [((), record)] if isinstance(record, (dict, list)) else []
    for _ in range(max_tries):
        op = rng.choice(ops)
        pool = targets + (whole if op in ("add_field", "array") else [])
        if not pool:
            return None
        path, value = rng.choice(pool)
        if op == "drop_field" and not path:
            continue
        rec = copy.deepcopy(record)
        res = OPERATORS[op][1](rec, path, get_at(rec, path), rng)
        if res is None:
            continue
        new, note = res
        if new != record or op in ("add_field",):
            return new, {"operator": op, "path": path_str(path), "note": note}
    return None


def generate_mutants(records: list[Any] | list[Scenario], n: int = 20, seed: int | str | None = 0,
                     operators: Iterable[str] | None = None, stack: int = 1) -> list[Scenario]:
    """``n`` mutants per input record; ``stack`` > 1 applies several mutations to the same mutant."""
    if n < 0:
        raise ValueError("n must be >= 0")
    if stack < 1:
        raise ValueError("stack must be >= 1")
    ops = list(operators or OPERATORS)
    bad = [o for o in ops if o not in OPERATORS]
    if bad:
        raise KeyError(f"unknown operators: {', '.join(bad)}; available: {', '.join(OPERATORS)}")
    out: list[Scenario] = []
    for ri, rec in enumerate(records):
        origin = rec.id if isinstance(rec, Scenario) else f"record-{ri + 1:04d}"
        value = rec.input if isinstance(rec, Scenario) else rec
        seen: set[str] = set()
        made = 0
        for k in range(n * 3):
            if made >= n:
                break
            rng = rng_for(seed, "mutate", ri, k)
            cur, applied = value, []
            for _ in range(max(1, stack)):
                res = mutate_record(cur, rng, ops)
                if res is None:
                    break
                cur, info = res
                applied.append(info)
            if not applied:
                continue
            key = json.dumps(cur, sort_keys=True, default=str)
            if key in seen:
                continue
            seen.add(key)
            made += 1
            out.append(Scenario(id=f"mutant-{origin}-{made:03d}", kind="mutant", category=applied[0]["operator"],
                                input=cur, expected={"mutations": applied, "original": origin},
                                description="; ".join(f"{a['operator']} at {a['path']} ({a['note']})" for a in applied),
                                tags=["mutant", *sorted({a["operator"] for a in applied})], seed=seed,
                                meta={"origin": origin}))
    return out


def _short(v: Any, n: int = 30) -> str:
    r = repr(v)
    return r if len(r) <= n else r[: n - 1] + "…"
