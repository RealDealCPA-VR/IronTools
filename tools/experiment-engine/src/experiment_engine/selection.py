"""Winner selection: correctness gate, then multi-objective choice with significance.

Measurements of different cases live on different scales (sorting 10 vs 10 000 items), so
every sample is *normalised per case*: divided by the median of that case across the
candidates still in contention. A normalised wall time of 0.5 means "twice as fast as the
field on this case". All comparisons use these per-trial normalised samples:

- **lexicographic**: walk the objectives in order; at each step keep the best candidate plus
  every candidate *not significantly worse* (Mann-Whitney p >= alpha or |Cliff's delta| <
  min_effect). One survivor = winner; several after the last objective = statistical tie.
- **weighted**: per trial, ``sum(weight x cost) / sum(weight)`` where cost is the normalised
  value for ``min`` goals and its reciprocal for ``max`` goals; the lowest median composite
  wins only if it is significantly better than every other candidate.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from . import stats
from .spec import Objective, SelectionSpec

Record = dict[str, Any]


def _fmt(v: float, metric: str) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "n/a"
    if metric in ("wall_time", "cpu_time"):
        if v < 1e-3:
            return f"{v * 1e6:.1f} µs"
        if v < 1:
            return f"{v * 1e3:.2f} ms"
        return f"{v:.3f} s"
    if metric == "peak_memory":
        for unit in ("B", "KiB", "MiB", "GiB"):
            if abs(v) < 1024 or unit == "GiB":
                return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
            v /= 1024
    if metric == "output_size":
        return f"{v:.0f} B"
    return f"{v:.4g}"


@dataclass
class GateResult:
    rate: float
    correct: int
    total: int
    errors: int
    passed: bool
    first_failure: str = ""


@dataclass
class Step:
    metric: str
    goal: str
    survivors_before: list[str]
    survivors_after: list[str]
    best: str
    comparisons: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class Decision:
    status: str  # winner | tie | no_eligible
    winner: str | None
    leader: str | None
    tied: list[str]
    gate: dict[str, GateResult]
    ranking: list[str]
    pareto: list[str]
    steps: list[Step]
    summaries: dict[str, dict[str, float]]  # candidate -> metric -> normalised median
    raw: dict[str, dict[str, float]]  # candidate -> metric -> sum of per-case medians
    mode: str
    justification: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d


# --------------------------------------------------------------------------- helpers


def gate(records: Iterable[Record], candidates: list[str], threshold: float) -> dict[str, GateResult]:
    by: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        by[r["candidate"]].append(r)
    out = {}
    for c in candidates:
        rs = by.get(c, [])
        correct = sum(1 for r in rs if r["ok"] and r["correct"])
        errors = sum(1 for r in rs if not r["ok"])
        rate = correct / len(rs) if rs else 0.0
        first = next((f"{r['case_id']}: {r['error'] or r['detail']}" for r in rs if not (r["ok"] and r["correct"])), "")
        out[c] = GateResult(rate, correct, len(rs), errors, bool(rs) and rate >= threshold - 1e-12, first[:300])
    return out


def per_case_medians(records: Iterable[Record], metric: str) -> dict[str, dict[str, float]]:
    """candidate -> case -> median raw value (successful trials only)."""
    vals: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in records:
        if r["ok"] and metric in r["metrics"] and r["metrics"][metric] is not None:
            vals[r["candidate"]][r["case_id"]].append(float(r["metrics"][metric]))
    return {c: {k: stats.median(v) for k, v in cases.items()} for c, cases in vals.items()}


def _case_scales(pooled: dict[str, list[float]]) -> dict[str, tuple[float, bool]]:
    """Return case -> (positive scale, all_zero). Handles zero-median and negative-valued metrics cleanly."""
    scales: dict[str, tuple[float, bool]] = {}
    for case, vals in pooled.items():
        med = stats.median(vals)
        if med != 0:
            scales[case] = (abs(med), False)
        else:
            nz = [abs(x) for x in vals if x != 0]
            if nz:
                scales[case] = (stats.mean(nz), False)
            else:
                scales[case] = (1.0, True)
    return scales


def normalized_samples(records: list[Record], metric: str, candidates: list[str]) -> dict[str, list[float]]:
    """Per-trial values divided by the per-case median across *candidates*."""
    if metric == "correctness":
        out: dict[str, list[float]] = defaultdict(list)
        for r in records:
            if r["candidate"] in candidates:
                out[r["candidate"]].append(1.0 if (r["ok"] and r["correct"]) else 0.0)
        return dict(out)
    pooled: dict[str, list[float]] = defaultdict(list)
    for r in records:
        if r["candidate"] in candidates and r["ok"] and r["metrics"].get(metric) is not None:
            v = float(r["metrics"][metric])
            if math.isfinite(v):
                pooled[r["case_id"]].append(v)
    scales = _case_scales(pooled)
    out = defaultdict(list)
    for r in records:
        if r["candidate"] in candidates and r["ok"] and r["metrics"].get(metric) is not None:
            v = float(r["metrics"][metric])
            if not math.isfinite(v):
                continue
            scale, all_zero = scales.get(r["case_id"], (1.0, True))
            out[r["candidate"]].append(1.0 if all_zero else v / scale)
    return dict(out)


def _cost(value: float | None, goal: str) -> float:
    if value is None or not math.isfinite(value):
        return math.inf
    if goal == "min":
        return value
    if value > 0:
        return 1.0 / value
    return 1e9 - value


def composite_samples(records: list[Record], objectives: list[Objective], candidates: list[str]) -> dict[str, list[float]]:
    norm_by_metric: dict[str, dict[tuple[str, str, int, int], float]] = {}
    for o in objectives:
        samples: dict[tuple[str, str, int, int], float] = {}
        if o.metric == "correctness":
            for r in records:
                if r["candidate"] in candidates:
                    samples[(r["candidate"], r["case_id"], r["trial"], r.get("round", 0))] = 1.0 if (r["ok"] and r["correct"]) else 0.0
        else:
            pooled: dict[str, list[float]] = defaultdict(list)
            for r in records:
                if r["candidate"] in candidates and r["ok"] and r["metrics"].get(o.metric) is not None:
                    v = float(r["metrics"][o.metric])
                    if math.isfinite(v):
                        pooled[r["case_id"]].append(v)
            scales = _case_scales(pooled)
            for r in records:
                if r["candidate"] in candidates and r["ok"] and r["metrics"].get(o.metric) is not None:
                    v = float(r["metrics"][o.metric])
                    if not math.isfinite(v):
                        continue
                    scale, all_zero = scales[r["case_id"]]
                    samples[(r["candidate"], r["case_id"], r["trial"], r.get("round", 0))] = 1.0 if all_zero else v / scale
        norm_by_metric[o.metric] = samples
    total_w = sum(o.weight for o in objectives) or 1.0
    out: dict[str, list[float]] = defaultdict(list)
    keys = set.intersection(*(set(s) for s in norm_by_metric.values())) if norm_by_metric else set()
    for key in sorted(keys, key=str):
        comp = 0.0
        for o in objectives:
            v = norm_by_metric[o.metric][key]
            comp += o.weight * ((1.0 - v) if o.metric == "correctness" else _cost(v, o.goal))
        out[key[0]].append(comp / total_w)
    return dict(out)


def pareto_front(points: dict[str, list[float]]) -> list[str]:
    """Names whose cost vectors (lower is better in every dimension) are not dominated."""
    front = []
    for a, va in points.items():
        dominated = False
        for b, vb in points.items():
            if a == b:
                continue
            if all(y <= x for x, y in zip(va, vb)) and any(y < x for x, y in zip(va, vb)):
                dominated = True
                break
        if not dominated:
            front.append(a)
    return sorted(front)


# --------------------------------------------------------------------------- selection


def select(records: list[Record], candidates: list[str], spec: SelectionSpec,
           metric_goals: dict[str, str] | None = None) -> Decision:
    metric_goals = metric_goals or {}
    g = gate(records, candidates, spec.correctness_threshold)
    eligible = [c for c in candidates if g[c].passed]
    metrics_seen = sorted({m for r in records for m in r["metrics"]} | {"correctness"})
    summaries: dict[str, dict[str, float]] = {c: {} for c in candidates}
    raw: dict[str, dict[str, float]] = {c: {} for c in candidates}
    pool = eligible or candidates
    for m in metrics_seen:
        ns = normalized_samples(records, m, pool)
        pcm = per_case_medians(records, m) if m != "correctness" else {}
        for c in candidates:
            if c in ns and ns[c]:
                summaries[c][m] = stats.median(ns[c]) if m != "correctness" else stats.mean(ns[c])
            if c in pcm:
                raw[c][m] = sum(pcm[c].values())
    for c in candidates:
        summaries[c]["correctness"] = g[c].rate
    steps: list[Step] = []
    if not eligible:
        ranking = sorted(candidates, key=lambda c: -g[c].rate)
        d = Decision("no_eligible", None, ranking[0] if ranking else None, [], g, ranking, [], steps, summaries, raw,
                     spec.mode)
        d.justification = justify(d, spec)
        return d
    if spec.mode == "weighted":
        comp = composite_samples(records, spec.objectives, eligible)
        meds = {c: stats.median(comp[c]) if comp.get(c) else math.inf for c in eligible}
        order = sorted(eligible, key=lambda c: (meds[c], c))
        best = order[0]
        tied = [best]
        cmps: dict[str, dict[str, Any]] = {}
        for c in order[1:]:
            cmp = stats.compare_samples(comp.get(best, []), comp.get(c, []), goal="min", alpha=spec.alpha,
                                        min_effect=spec.min_effect)
            cmps[c] = cmp.to_dict()
            if not (cmp.significant and cmp.a_better):
                tied.append(c)
        steps.append(Step("composite", "min", list(eligible), tied, best, cmps))
        for c in eligible:
            summaries[c]["composite"] = meds[c]
        ranking = order
    else:
        survivors = list(eligible)
        for o in spec.objectives:
            ns = normalized_samples(records, o.metric, survivors)
            score = {c: (stats.median(ns[c]) if o.metric != "correctness" else stats.mean(ns[c]))
                     if ns.get(c) else (math.inf if o.goal == "min" else -math.inf) for c in survivors}
            best = sorted(survivors, key=lambda c: (score[c] if o.goal == "min" else -score[c], c))[0]
            keep = [best]
            cmps = {}
            for c in survivors:
                if c == best:
                    continue
                cmp = stats.compare_samples(ns.get(best, []), ns.get(c, []), goal=o.goal, alpha=spec.alpha,
                                            min_effect=spec.min_effect)
                cmps[c] = cmp.to_dict()
                if not (cmp.significant and cmp.a_better):
                    keep.append(c)
            steps.append(Step(o.metric, o.goal, list(survivors), keep, best, cmps))
            survivors = keep
            if len(survivors) == 1:
                break
        tied = survivors

        def key(c: str) -> tuple[float, ...]:
            return tuple(_cost(summaries[c].get(o.metric), o.goal) if o.metric != "correctness"
                         else -summaries[c].get("correctness", 0.0) for o in spec.objectives)
        ranking = sorted(eligible, key=lambda c: (c not in tied, key(c), c))
    ranking += sorted([c for c in candidates if c not in eligible], key=lambda c: -g[c].rate)
    pts = {c: [(-summaries[c].get("correctness", 0.0) if o.metric == "correctness"
                else _cost(summaries[c].get(o.metric), o.goal)) for o in spec.objectives] for c in eligible}
    pareto = pareto_front(pts)
    status = "winner" if len(tied) == 1 else "tie"
    d = Decision(status, tied[0] if status == "winner" else None, ranking[0], sorted(tied, key=ranking.index), g,
                 ranking, pareto, steps, summaries, raw, spec.mode)
    d.justification = justify(d, spec)
    return d


def justify(d: Decision, spec: SelectionSpec) -> str:
    """Plain-English explanation of the decision."""
    parts: list[str] = []
    thr = f"{spec.correctness_threshold:.0%}"
    passed = [c for c, gr in d.gate.items() if gr.passed]
    failed = [c for c, gr in d.gate.items() if not gr.passed]
    if failed:
        lines = [f"{c} ({d.gate[c].rate:.1%} correct; e.g. {d.gate[c].first_failure})" for c in failed]
        parts.append(f"Correctness gate (>= {thr}) excluded " + "; ".join(lines) + ".")
    if d.status == "no_eligible":
        parts.append(f"No candidate passed the correctness gate, so no winner is declared; the most correct was "
                     f"{d.leader} at {d.gate[d.leader].rate:.1%}." if d.leader else "No candidates ran.")
        return " ".join(parts)
    parts.append(f"{len(passed)} candidate(s) passed the gate: {', '.join(passed)}.")
    for step in d.steps:
        if step.metric == "composite":
            parts.append(f"Using weighted scalarisation of {', '.join(f'{o.metric} (w={o.weight:g})' for o in spec.objectives)}, "
                         f"{step.best} has the lowest median composite cost ({d.summaries[step.best].get('composite', math.nan):.3f}).")
        else:
            parts.append(f"On {step.metric} ({step.goal}), {step.best} leads"
                         + (f" with {_fmt(d.raw.get(step.best, {}).get(step.metric, math.nan), step.metric)} total "
                            f"of per-case medians" if step.metric in d.raw.get(step.best, {}) else "") + ".")
        for c, cmp in step.comparisons.items():
            verdict = ("significantly better than" if cmp["significant"] and cmp["a_better"]
                       else "not significantly different from")
            ratio = cmp.get("ratio")
            rel = ""
            if isinstance(ratio, (int, float)) and ratio == ratio and ratio > 0 and step.metric != "correctness":
                if ratio < 1:
                    rel = f"{1 / ratio:.2f}x lower median, "
                elif ratio > 1:
                    rel = f"{ratio:.2f}x higher median, "
                else:
                    rel = "equal medians, "
            parts.append(f"  {step.best} is {verdict} {c} ({rel}Mann-Whitney p={cmp['p_value']:.3g}, "
                         f"Cliff's δ={cmp['delta']:+.2f} {cmp['magnitude']}).")
    if d.status == "winner":
        parts.append(f"Winner: {d.winner}.")
    else:
        parts.append(f"Statistical tie between {', '.join(d.tied)}: the data do not show a significant difference "
                     f"(alpha={spec.alpha:g}, minimum effect |δ|>={spec.min_effect:g}). {d.leader} has the best point estimate.")
    if d.pareto and len(d.pareto) > 1:
        parts.append(f"Pareto-optimal across objectives: {', '.join(d.pareto)}.")
    return "\n".join(parts)
