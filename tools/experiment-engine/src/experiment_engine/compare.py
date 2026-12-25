"""Re-run comparison: did anything really change between two results files?"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from . import stats


def _goals(results: dict[str, Any]) -> dict[str, str]:
    goals = {"wall_time": "min", "cpu_time": "min", "peak_memory": "min", "output_size": "min"}
    for m in results.get("experiment", {}).get("metrics", []):
        goals[m["name"]] = m.get("goal", "min")
    return goals


def _values(results: dict[str, Any]) -> dict[tuple[str, str, str], list[float]]:
    """(candidate, metric, case) -> raw values of successful trials."""
    out: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    for r in results["records"]:
        if r["ok"]:
            for m, v in r["metrics"].items():
                if v is not None:
                    out[(r["candidate"], m, r["case_id"])].append(float(v))
    return out


def _correctness(results: dict[str, Any], cases: set[str] | None = None) -> dict[str, float]:
    tot: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in results["records"]:
        if cases is not None and r["case_id"] not in cases:
            continue
        tot[r["candidate"]][1] += 1
        tot[r["candidate"]][0] += int(r["ok"] and r["correct"])
    return {c: k / n for c, (k, n) in tot.items() if n}


def compare_results(old: dict[str, Any], new: dict[str, Any], *, alpha: float = 0.05,
                    min_effect: float = 0.147, min_change: float = 0.05) -> dict[str, Any]:
    """Compare two runs of (nominally) the same experiment.

    For every candidate and metric present in both runs, trial values of each shared case are
    divided by the *old* per-case median, pooled, and compared with Mann-Whitney U + Cliff's
    delta. A change is reported only when it is statistically significant, the effect size is
    non-negligible *and* the median moved by at least ``min_change`` (practical significance).
    """
    old_h, new_h = old.get("input_hashes", {}), new.get("input_hashes", {})
    shared_cases = sorted(set(old_h) & set(new_h))
    mismatched = sorted(c for c in shared_cases if old_h[c] != new_h[c])
    comparable_cases = [c for c in shared_cases if c not in mismatched]
    fp_old, fp_new = old.get("fingerprint", {}), new.get("fingerprint", {})
    env_diff = {k: [fp_old.get(k), fp_new.get(k)] for k in sorted(set(fp_old) | set(fp_new))
                if fp_old.get(k) != fp_new.get(k)}
    goals = _goals(new)
    case_filter = set(comparable_cases) if comparable_cases else None
    ov, nv = _values(old), _values(new)
    oc, nc = _correctness(old, case_filter), _correctness(new, case_filter)
    cands = sorted(set(oc) & set(nc))
    metrics = sorted({m for (_, m, _) in ov} & {m for (_, m, _) in nv})
    rows = []
    for c in cands:
        rows.append({"candidate": c, "metric": "correctness", "old": oc[c], "new": nc[c],
                     "ratio": (nc[c] / oc[c]) if oc[c] else None, "p_value": None, "delta": None,
                     "verdict": "unchanged" if abs(nc[c] - oc[c]) < 1e-12 else
                     ("improvement" if nc[c] > oc[c] else "regression")})
        for m in metrics:
            a_old, a_new = [], []
            for case in comparable_cases:
                o = ov.get((c, m, case), [])
                n = nv.get((c, m, case), [])
                if not o or not n:
                    continue
                base = stats.median(o)
                if base != 0:
                    scale = abs(base)
                    a_old += [x / scale for x in o]
                    a_new += [x / scale for x in n]
                else:
                    nz = [abs(x) for x in o + n if x != 0]
                    if not nz:
                        continue
                    scale = stats.mean(nz)
                    a_old += [x / scale for x in o]
                    a_new += [x / scale for x in n]
            if not a_old or not a_new:
                continue
            cmp = stats.compare_samples(a_new, a_old, goal=goals.get(m, "min"), alpha=alpha, min_effect=min_effect)
            med_old = stats.median(a_old)
            med_new = stats.median(a_new)
            rel_move = abs(med_new - med_old) / abs(med_old) if med_old != 0 else abs(med_new - med_old)
            verdict = "unchanged"
            if cmp.significant and rel_move >= min_change:
                verdict = "improvement" if cmp.a_better else "regression"
            ratio = (med_new / med_old) if med_old != 0 else None
            rows.append({"candidate": c, "metric": m, "old": med_old, "new": med_new,
                         "ratio": ratio, "p_value": cmp.p_value, "delta": cmp.delta,
                         "magnitude": cmp.magnitude, "verdict": verdict})
    od, nd = old.get("decision", {}), new.get("decision", {})
    return {
        "comparable_cases": len(comparable_cases), "mismatched_inputs": mismatched,
        "only_in_old": sorted(set(old_h) - set(new_h)), "only_in_new": sorted(set(new_h) - set(old_h)),
        "environment_changes": env_diff, "rows": rows,
        "winner_old": od.get("winner"), "winner_new": nd.get("winner"),
        "status_old": od.get("status"), "status_new": nd.get("status"),
        "winner_changed": (od.get("winner"), od.get("status")) != (nd.get("winner"), nd.get("status")),
        "regressions": [r for r in rows if r["verdict"] == "regression"],
        "improvements": [r for r in rows if r["verdict"] == "improvement"],
        "seed_old": old.get("seed"), "seed_new": new.get("seed"),
    }
