from __future__ import annotations

import random

from experiment_engine.selection import composite_samples, gate, normalized_samples, pareto_front, select
from experiment_engine.spec import Objective, SelectionSpec


def recs(name, times, mem=1000.0, correct=True, cases=("a", "b"), scale=None, ok=True):
    out = []
    for case in cases:
        k = (scale or {}).get(case, 1.0)
        for t, v in enumerate(times):
            out.append({"candidate": name, "case_id": case, "trial": t, "round": 0, "ok": ok, "correct": correct,
                        "error": None if ok else "boom", "error_kind": None if ok else "exception", "detail": "",
                        "metrics": {"wall_time": v * k, "peak_memory": mem} if ok else {}})
    return out


def jitter(base, n=12, seed=0, spread=0.05):
    rng = random.Random(seed)
    return [base * (1 + rng.uniform(-spread, spread)) for _ in range(n)]


def test_gate_and_rates():
    rs = recs("good", [1, 1]) + recs("bad", [1, 1], correct=False) + recs("crashy", [1, 1], ok=False)
    g = gate(rs, ["good", "bad", "crashy", "absent"], 1.0)
    assert g["good"].passed and g["good"].rate == 1.0
    assert not g["bad"].passed and g["bad"].rate == 0.0
    assert g["crashy"].errors == 4 and "boom" in g["crashy"].first_failure
    assert not g["absent"].passed


def test_normalisation_removes_case_scale():
    rs = recs("x", [1.0, 1.0], scale={"a": 1, "b": 1000}) + recs("y", [2.0, 2.0], scale={"a": 1, "b": 1000})
    ns = normalized_samples(rs, "wall_time", ["x", "y"])
    assert max(ns["x"]) < 1 < min(ns["y"])
    assert len(set(round(v, 9) for v in ns["x"])) == 1  # both cases map to the same relative value


def test_clear_winner_lexicographic():
    rs = recs("fast", jitter(1.0, seed=1)) + recs("slow", jitter(2.0, seed=2)) + recs("buggy", jitter(0.5), correct=False)
    d = select(rs, ["fast", "slow", "buggy"], SelectionSpec())
    assert d.status == "winner" and d.winner == "fast"
    assert d.ranking == ["fast", "slow", "buggy"]
    assert not d.gate["buggy"].passed
    assert "excluded buggy" in d.justification and "Winner: fast" in d.justification
    assert "significantly better than slow" in d.justification


def test_statistical_tie():
    rs = recs("a", jitter(1.0, seed=3, spread=0.3)) + recs("b", jitter(1.0, seed=4, spread=0.3))
    d = select(rs, ["a", "b"], SelectionSpec())
    assert d.status == "tie" and d.winner is None and sorted(d.tied) == ["a", "b"]
    assert "Statistical tie" in d.justification


def test_lexicographic_falls_through_to_second_objective():
    rs = recs("lean", jitter(1.0, seed=5, spread=0.3), mem=100) + recs("fat", jitter(1.0, seed=6, spread=0.3), mem=900)
    spec = SelectionSpec(objectives=[Objective("wall_time", "min"), Objective("peak_memory", "min")])
    d = select(rs, ["fat", "lean"], spec)
    assert d.status == "winner" and d.winner == "lean"
    assert [s.metric for s in d.steps] == ["wall_time", "peak_memory"]
    assert d.steps[0].survivors_after == ["fat", "lean"] or set(d.steps[0].survivors_after) == {"fat", "lean"}


def test_weighted_mode_trades_off():
    # quick but memory-hungry vs slower but lean; memory weight decides
    rs = recs("quick", jitter(1.0, seed=7), mem=1000) + recs("lean", jitter(1.3, seed=8), mem=100)
    by_time = select(rs, ["quick", "lean"], SelectionSpec(mode="weighted", objectives=[
        Objective("wall_time", "min", 1.0), Objective("peak_memory", "min", 0.0)]))
    assert by_time.winner == "quick"
    by_mem = select(rs, ["quick", "lean"], SelectionSpec(mode="weighted", objectives=[
        Objective("wall_time", "min", 1.0), Objective("peak_memory", "min", 1.0)]))
    assert by_mem.winner == "lean" and "composite" in by_mem.summaries["lean"]
    comp = composite_samples(rs, [Objective("wall_time", "min")], ["quick", "lean"])
    assert len(comp["quick"]) == 24


def test_max_goal_objective():
    rs = recs("a", [1.0] * 6) + recs("b", [1.0] * 6)
    for r in rs:
        r["metrics"]["quality"] = 0.9 if r["candidate"] == "a" else 0.5
    d = select(rs, ["a", "b"], SelectionSpec(objectives=[Objective("quality", "max")]))
    assert d.winner == "a"


def test_no_eligible_and_pareto():
    rs = recs("x", [1.0], correct=False) + recs("y", [1.0, 1.0], correct=False)
    d = select(rs, ["x", "y"], SelectionSpec())
    assert d.status == "no_eligible" and d.winner is None and "No candidate passed" in d.justification
    assert pareto_front({"a": [1, 5], "b": [2, 2], "c": [3, 3], "d": [1, 5]}) == ["a", "b", "d"]


def test_partial_correctness_threshold():
    rs = recs("mostly", jitter(1.0), cases=("a", "b", "c", "d"))
    for r in rs:
        if r["case_id"] == "d":
            r["correct"] = False
    assert not select(rs, ["mostly"], SelectionSpec(correctness_threshold=1.0)).gate["mostly"].passed
    assert select(rs, ["mostly"], SelectionSpec(correctness_threshold=0.75)).winner == "mostly"
