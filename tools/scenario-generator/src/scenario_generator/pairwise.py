"""Combinatorial (pairwise / t-wise) test design, written from scratch.

Greedy AETG-style construction: while some feasible t-tuple is uncovered, build several candidate rows, each
seeded with an uncovered tuple and completed parameter-by-parameter with the value that covers the most new
tuples without violating a constraint; keep the best candidate. Infeasible tuples (no constraint-respecting
completion exists) are detected by backtracking and excluded from the coverage goal.

Constraints are "forbidden combinations": ``{"os": "macOS", "browser": ["IE", "Edge"]}`` forbids any row whose
``os`` is macOS and whose ``browser`` is IE or Edge. Callables ``row -> bool`` (True = allowed) are accepted
from Python; they are evaluated on complete rows only (and on partial rows if they accept missing keys).
"""
from __future__ import annotations

import itertools
import json
import random
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .synth import Scenario, rng_for

Constraint = Mapping[str, Any] | Callable[[dict[str, Any]], bool]


class PairwiseError(ValueError):
    pass


def _val_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def _forbids(c: Mapping[str, Any], row: Mapping[str, Any], partial: bool) -> bool:
    """True if ``row`` matches every key of forbidden-combination ``c`` (partial rows: only if all keys set)."""
    for k, v in c.items():
        if k not in row:
            return False
        allowed = v if isinstance(v, list) else [v]
        if not any(_val_eq(row[k], a) for a in allowed):
            return False
    return True


def violates(row: Mapping[str, Any], constraints: Sequence[Constraint], partial: bool = False) -> bool:
    for c in constraints:
        if callable(c):
            if partial:
                try:
                    if not c(dict(row)):
                        return True
                except (KeyError, TypeError):
                    continue
            elif not c(dict(row)):
                return True
        elif _forbids(c, row, partial):
            return True
    return False


def _validate(params: Mapping[str, Sequence[Any]], strength: int, constraints: Sequence[Constraint]) -> None:
    if not params:
        raise PairwiseError("no parameters")
    for k, vals in params.items():
        if not isinstance(vals, (list, tuple)) or not vals:
            raise PairwiseError(f"parameter {k!r} needs a non-empty list of values")
        if len({json.dumps(v, sort_keys=True) for v in vals}) != len(vals):
            raise PairwiseError(f"parameter {k!r} has duplicate values")
    if not 1 <= strength <= len(params):
        raise PairwiseError(f"strength must be between 1 and the number of parameters ({len(params)})")
    for c in constraints:
        if not callable(c):
            unknown = set(c) - set(params)
            if unknown:
                raise PairwiseError(f"constraint mentions unknown parameter(s): {', '.join(sorted(unknown))}")


def _completable(row: dict[str, Any], names: list[str], params: Mapping[str, Sequence[Any]],
                 constraints: Sequence[Constraint], budget: list[int]) -> dict[str, Any] | None:
    """Backtracking search for a full constraint-respecting row extending ``row``."""
    if violates(row, constraints, partial=True):
        return None
    free = [n for n in names if n not in row]
    if not free:
        return dict(row) if not violates(row, constraints) else None
    budget[0] -= 1
    if budget[0] < 0:
        return None
    n = free[0]
    for v in params[n]:
        row[n] = v
        got = _completable(row, names, params, constraints, budget)
        del row[n]
        if got is not None:
            return got
    return None


def all_tuples(params: Mapping[str, Sequence[Any]], strength: int) -> list[tuple[tuple[str, int], ...]]:
    names = list(params)
    out = []
    for combo in itertools.combinations(names, strength):
        for idxs in itertools.product(*(range(len(params[n])) for n in combo)):
            out.append(tuple(zip(combo, idxs)))
    return out


def generate_pairwise(params: Mapping[str, Sequence[Any]], strength: int = 2,
                      constraints: Sequence[Constraint] | None = None, seed: int | str | None = 0,
                      candidates: int = 20, include: Iterable[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Return rows (dicts) covering every feasible ``strength``-tuple of parameter values."""
    constraints = list(constraints or [])
    _validate(params, strength, constraints)
    names = list(params)
    rng = rng_for(seed, "pairwise")
    index = {n: {json.dumps(v, sort_keys=True): i for i, v in enumerate(params[n])} for n in names}

    def tuples_of(row: Mapping[str, Any], subset: Iterable[str] | None = None) -> set:
        keys = [n for n in names if n in row] if subset is None else list(subset)
        return {tuple((n, index[n][json.dumps(row[n], sort_keys=True)]) for n in combo)
                for combo in itertools.combinations(keys, strength)}

    uncovered: set = set()
    infeasible: list = []
    for t in all_tuples(params, strength):
        partial = {n: params[n][i] for n, i in t}
        if _completable(dict(partial), names, params, constraints, [5000]) is None:
            infeasible.append(t)
        else:
            uncovered.add(t)

    rows: list[dict[str, Any]] = []
    for r in include or []:
        r = dict(r)
        if set(r) != set(names) or any(json.dumps(r[n], sort_keys=True) not in index[n] for n in names):
            raise PairwiseError(f"included row {r!r} must assign a known value to every parameter")
        if violates(r, constraints):
            raise PairwiseError(f"included row {r!r} violates a constraint")
        rows.append(r)
        uncovered -= tuples_of(r)

    order = sorted(uncovered)
    while uncovered:
        best: dict[str, Any] | None = None
        best_gain = -1
        pool = [t for t in order if t in uncovered]
        seeds = pool[:1] + rng.sample(pool, min(len(pool), candidates) - 1) if len(pool) > 1 else pool
        for seed_tuple in seeds:
            row = _build_row(seed_tuple, names, params, constraints, uncovered, strength, index, rng)
            if row is None:
                continue
            gain = len(tuples_of(row) & uncovered)
            if gain > best_gain:
                best, best_gain = row, gain
        if best is None or best_gain <= 0:
            # every seed failed greedy completion: fall back to exhaustive completion of the first uncovered tuple
            t = pool[0]
            full = _completable({n: params[n][i] for n, i in t}, names, params, constraints, [100000])
            if full is None:
                uncovered.discard(t)
                infeasible.append(t)
                continue
            best = full
        rows.append(best)
        uncovered -= tuples_of(best)
    return rows


def _build_row(seed_tuple: tuple, names: list[str], params: Mapping[str, Sequence[Any]], constraints: Sequence[Constraint],
               uncovered: set, strength: int, index: dict, rng: random.Random) -> dict[str, Any] | None:
    row: dict[str, Any] = {n: params[n][i] for n, i in seed_tuple}
    if violates(row, constraints, partial=True):
        return None
    rest = [n for n in names if n not in row]
    rng.shuffle(rest)
    for n in rest:
        scored = []
        assigned = [m for m in names if m in row]
        for i, v in enumerate(params[n]):
            row[n] = v
            if violates(row, constraints, partial=True):
                continue
            gain = 0
            for combo in itertools.combinations(assigned, strength - 1):
                t = tuple(sorted(((m, index[m][json.dumps(row[m], sort_keys=True)]) for m in (*combo, n)),
                                 key=lambda x: names.index(x[0])))
                if t in uncovered:
                    gain += 1
            scored.append((gain, rng.random(), i))
        if not scored:
            return None
        scored.sort(reverse=True)
        chosen = None
        for _, _, i in scored:  # prefer the best value that still admits a full completion
            row[n] = params[n][i]
            if _completable(dict(row), names, params, constraints, [2000]) is not None:
                chosen = i
                break
        if chosen is None:
            return None
        row[n] = params[n][chosen]
    ordered = {n: row[n] for n in names}
    return None if violates(ordered, constraints) else ordered


def coverage(rows: Sequence[Mapping[str, Any]], params: Mapping[str, Sequence[Any]], strength: int = 2,
             constraints: Sequence[Constraint] | None = None) -> dict[str, Any]:
    """Exhaustive coverage check: which feasible t-tuples are covered, and which rows violate constraints."""
    constraints = list(constraints or [])
    _validate(params, strength, constraints)
    names = list(params)
    covered: set = set()
    for r in rows:
        for combo in itertools.combinations(names, strength):
            covered.add(tuple((n, json.dumps(r.get(n), sort_keys=True)) for n in combo))
    feasible, missing = 0, []
    for t in all_tuples(params, strength):
        partial = {n: params[n][i] for n, i in t}
        if _completable(dict(partial), names, params, constraints, [5000]) is None:
            continue
        feasible += 1
        key = tuple((n, json.dumps(params[n][i], sort_keys=True)) for n, i in t)
        if key not in covered:
            missing.append(partial)
    bad = [i for i, r in enumerate(rows) if violates(r, constraints)]
    exhaustive = 1
    for v in params.values():
        exhaustive *= len(v)
    return {"strength": strength, "rows": len(rows), "feasible_tuples": feasible, "covered": feasible - len(missing),
            "ratio": 1.0 if feasible == 0 else (feasible - len(missing)) / feasible, "missing": missing,
            "constraint_violations": bad, "exhaustive_rows": exhaustive}


def load_params(path: str | Path) -> tuple[dict[str, list[Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Read ``{"parameters": {...}, "constraints": [...], "include": [...]}`` or a bare parameter mapping."""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise PairwiseError("parameters file must be a JSON object")
    if "parameters" in data:
        if not isinstance(data["parameters"], dict):
            raise PairwiseError("'parameters' must be a JSON object")
        constraints = data.get("constraints", [])
        include = data.get("include", [])
        if not isinstance(constraints, list) or not isinstance(include, list):
            raise PairwiseError("'constraints' and 'include' must be JSON arrays")
        return dict(data["parameters"]), list(constraints), list(include)
    return data, [], []


def to_scenarios(rows: Sequence[Mapping[str, Any]], seed: int | str | None = 0, strength: int = 2,
                 expected: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None) -> list[Scenario]:
    return [Scenario(id=f"combo-{i + 1:03d}", kind="combination", category=f"{strength}-wise", input=dict(r),
                     expected=expected(r) if expected else {}, description=", ".join(f"{k}={v}" for k, v in r.items()),
                     tags=["pairwise"], seed=seed) for i, r in enumerate(rows)]
