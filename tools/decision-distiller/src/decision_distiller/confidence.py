"""Leaf confidence, escalation policy and coverage-vs-accuracy analysis.

A leaf that saw 3 of 3 approvals is not as trustworthy as one that saw 300 of 310. The
confidence of a prediction is therefore the **Wilson score lower bound** of the predicted
class's share in its leaf (raw counts), which shrinks towards 0 for small leaves. Reported
class probabilities use **Laplace smoothing** ``(count + 1) / (n + K)``.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Sequence

ESCALATE = "ESCALATE_TO_HUMAN"


def z_for(confidence: float) -> float:
    """Two-sided normal quantile, e.g. 0.95 -> 1.96 (bisection on erf, stdlib only)."""
    if not math.isfinite(confidence) or not (0.0 < confidence < 1.0):
        raise ValueError(f"confidence level must be strictly between 0 and 1, got {confidence!r}")
    target = 1 - (1 - confidence) / 2
    lo, hi = 0.0, 10.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if 0.5 * (1 + math.erf(mid / math.sqrt(2))) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def wilson_interval(successes: float, n: float, confidence: float = 0.95) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    z = z_for(confidence)
    p = max(0.0, min(1.0, successes / n))
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(max(0.0, p * (1 - p) / n + z * z / (4 * n * n))) / denom
    lo = 0.0 if successes <= 0 else max(0.0, centre - half)  # exact at the extremes,
    hi = 1.0 if successes >= n else min(1.0, centre + half)  # not 1e-17 round-off
    return lo, hi


def wilson_lower(successes: float, n: float, confidence: float = 0.95) -> float:
    return wilson_interval(successes, n, confidence)[0]


def laplace(counts: dict[str, float], classes: Sequence[str] | None = None) -> dict[str, float]:
    classes = list(classes or counts)
    n = sum(counts.get(c, 0.0) for c in classes)
    k = len(classes)
    return {c: (counts.get(c, 0.0) + 1.0) / (n + k) for c in classes}


def leaf_confidence(raw_counts: dict[str, int], predicted: str, level: float = 0.95) -> float:
    n = sum(raw_counts.values())
    return wilson_lower(raw_counts.get(predicted, 0), n, level)


def apply_threshold(decision: str, confidence: float, threshold: float) -> str:
    return decision if confidence >= threshold else ESCALATE


@dataclass
class CurvePoint:
    threshold: float
    coverage: float  # share of cases decided automatically
    accuracy: float | None  # accuracy on the automated share
    automated: int
    escalated: int

    def to_dict(self) -> dict[str, float | int | None]:
        return asdict(self)


def coverage_curve(confidences: Sequence[float], correct: Sequence[bool],
                   thresholds: Sequence[float] | None = None) -> list[CurvePoint]:
    """Coverage and automated-accuracy for each threshold (default 0.00, 0.05, ..., 0.95 + observed values)."""
    if thresholds is None:
        grid = {round(i / 20, 2) for i in range(20)}
        grid |= {round(c, 6) for c in confidences}
        thresholds = sorted(grid)
    n = len(confidences)
    out = []
    for t in thresholds:
        auto = [ok for c, ok in zip(confidences, correct) if c >= t]
        out.append(CurvePoint(threshold=t, coverage=len(auto) / n if n else 0.0,
                              accuracy=(sum(auto) / len(auto)) if auto else None,
                              automated=len(auto), escalated=n - len(auto)))
    return out


def recommend_threshold(curve: Sequence[CurvePoint], target_accuracy: float, min_automated: int = 1) -> CurvePoint | None:
    """The lowest threshold (= highest coverage) whose automated accuracy meets the target."""
    ok = [p for p in curve if p.accuracy is not None and p.accuracy >= target_accuracy and p.automated >= min_automated]
    if not ok:
        return None
    return max(ok, key=lambda p: (p.coverage, -p.threshold))
