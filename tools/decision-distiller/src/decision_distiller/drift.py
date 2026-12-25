"""Population Stability Index (PSI) per feature between the training data and new data.

``PSI = sum((p_new - p_ref) * ln(p_new / p_ref))`` over bins (numeric: reference deciles,
categorical: categories; missing values get their own bin). Rule of thumb: < 0.10 stable,
0.10-0.25 moderate shift, > 0.25 significant shift (retrain or review the policy).
"""
from __future__ import annotations

import math
from typing import Any, Sequence

EPS = 1e-4


def severity(psi: float) -> str:
    if psi < 0.10:
        return "stable"
    if psi < 0.25:
        return "moderate"
    return "significant"


def _quantile_edges(values: Sequence[float], bins: int) -> list[float]:
    s = sorted(values)
    if not s:
        return []
    edges = []
    for k in range(1, bins):
        pos = (len(s) - 1) * k / bins
        lo = int(math.floor(pos))
        hi = min(lo + 1, len(s) - 1)
        edges.append(s[lo] + (s[hi] - s[lo]) * (pos - lo))
    return sorted(set(edges))


def _is_missing_val(v: Any) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def profile_feature(values: Sequence[Any], kind: str, bins: int = 10) -> dict[str, Any]:
    """Reference profile stored in the model: bin edges / categories and proportions."""
    n = len(values)
    missing = sum(1 for v in values if _is_missing_val(v)) / n if n else 0.0
    present = [v for v in values if not _is_missing_val(v)]
    if kind == "numeric":
        edges = _quantile_edges([float(v) for v in present], bins)
        props = _numeric_props(present, edges, n)
        return {"kind": "numeric", "edges": edges, "props": props, "missing": missing}
    cats: dict[str, int] = {}
    for v in present:
        cats[str(v)] = cats.get(str(v), 0) + 1
    return {"kind": "categorical", "props": {c: k / n for c, k in sorted(cats.items())}, "missing": missing}


def _numeric_props(present: Sequence[Any], edges: list[float], n: int) -> list[float]:
    counts = [0] * (len(edges) + 1)
    for v in present:
        x = float(v)
        b = 0
        while b < len(edges) and x > edges[b]:
            b += 1
        counts[b] += 1
    return [c / n if n else 0.0 for c in counts]


def psi_terms(ref: Sequence[float], new: Sequence[float]) -> list[float]:
    out = []
    for p, q in zip(ref, new):
        p, q = max(p, EPS), max(q, EPS)
        out.append((q - p) * math.log(q / p))
    return out


def feature_psi(profile: dict[str, Any], new_values: Sequence[Any]) -> dict[str, Any]:
    n = len(new_values)
    if n == 0:
        return {"psi": 0.0, "severity": "stable", "top_bins": []}
    miss_new = sum(1 for v in new_values if _is_missing_val(v)) / n
    present = [v for v in new_values if not _is_missing_val(v)]
    if profile["kind"] == "numeric":
        new_props = _numeric_props(present, profile["edges"], n)
        ref_props = list(profile["props"])
        labels = []
        edges = profile["edges"]
        for i in range(len(ref_props)):
            lo = f"{edges[i - 1]:.4g}" if i > 0 else "-inf"
            hi = f"{edges[i]:.4g}" if i < len(edges) else "inf"
            labels.append(f"({lo}, {hi}]")
    else:
        cats = sorted(set(profile["props"]) | {str(v) for v in present})
        counts: dict[str, int] = {}
        for v in present:
            counts[str(v)] = counts.get(str(v), 0) + 1
        ref_props = [profile["props"].get(c, 0.0) for c in cats]
        new_props = [counts.get(c, 0) / n if n else 0.0 for c in cats]
        labels = cats
    ref_props.append(profile.get("missing", 0.0))
    new_props.append(miss_new)
    labels.append("<missing>")
    terms = psi_terms(ref_props, new_props)
    total = sum(terms)
    top = sorted(zip(labels, ref_props, new_props, terms), key=lambda t: -abs(t[3]))[:3]
    return {"psi": total, "severity": severity(total),
            "top_bins": [{"bin": b, "reference": round(r, 4), "new": round(q, 4), "contribution": round(c, 4)}
                         for b, r, q, c in top if abs(c) > 1e-6]}


def drift_report(profiles: dict[str, dict[str, Any]], new_X: Sequence[dict[str, Any]]) -> dict[str, Any]:
    feats = {}
    for name, prof in profiles.items():
        feats[name] = feature_psi(prof, [x.get(name) for x in new_X])
    ranked = sorted(feats.items(), key=lambda kv: -kv[1]["psi"])
    worst = ranked[0][1]["severity"] if ranked else "stable"
    return {"rows": len(new_X), "overall": worst, "features": dict(ranked),
            "shifted": [n for n, r in ranked if r["severity"] != "stable"]}


def decision_shift(ref_props: dict[str, float], decisions: Sequence[str]) -> dict[str, Any]:
    n = len(decisions)
    if n == 0:
        return {"psi": 0.0, "severity": "stable", "reference": ref_props, "new": {}}
    cats = sorted(set(ref_props) | set(decisions))
    new = {c: decisions.count(c) / n for c in cats}
    terms = psi_terms([ref_props.get(c, 0.0) for c in cats], [new[c] for c in cats])
    total = sum(terms)
    return {"psi": total, "severity": severity(total), "reference": ref_props, "new": new}
