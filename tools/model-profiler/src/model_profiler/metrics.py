"""Aggregate per-item results into per-(model, category) metrics."""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from . import stats
from .store import ItemResult

ALL = "_all"


@dataclass
class CostRate:
    """Cost of running a model: per 1k input/output tokens and per hour of wall-clock compute."""

    per_1k_in: float = 0.0
    per_1k_out: float = 0.0
    per_hour: float = 0.0

    def cost(self, r: ItemResult) -> float:
        return (r.tokens_in / 1000.0 * self.per_1k_in + r.tokens_out / 1000.0 * self.per_1k_out
                + r.latency_ms / 3_600_000.0 * self.per_hour)


@dataclass
class CostModel:
    """Per-model cost rates with a default (e.g. electricity cost of a local GPU box)."""

    rates: dict[str, CostRate] = field(default_factory=dict)
    default: CostRate = field(default_factory=CostRate)

    def rate(self, model: str) -> CostRate:
        return self.rates.get(model, self.default)

    def cost(self, r: ItemResult) -> float:
        return self.rate(r.model).cost(r)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CostModel":
        default = CostRate(**data.get("default", {}))
        rates = {m: CostRate(**v) for m, v in data.get("models", {}).items()}
        return cls(rates, default)

    @classmethod
    def load(cls, path: str) -> "CostModel":
        with open(path, encoding="utf-8-sig") as fh:
            return cls.from_dict(json.load(fh))

    def to_dict(self) -> dict[str, Any]:
        return {"default": asdict(self.default), "models": {m: asdict(r) for m, r in self.rates.items()}}


@dataclass
class CategoryMetrics:
    model: str
    category: str
    n: int
    n_ok: int
    n_passed: int
    accuracy: float
    acc_low: float
    acc_high: float
    mean_score: float
    latency_p50_ms: float
    latency_p95_ms: float
    latency_mean_ms: float
    tokens_per_sec: float
    failure_rate: float
    total_cost: float
    cost_per_item: float
    cost_per_correct: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _metrics_for(model: str, category: str, rs: list[ItemResult], cost_model: CostModel | None,
                 seed: int, n_resamples: int) -> CategoryMetrics:
    n = len(rs)
    ok = [r for r in rs if r.ok]
    passed = [1.0 if r.passed else 0.0 for r in rs]
    ci = stats.bootstrap_ci(passed, seed=seed, n_resamples=n_resamples)
    lat = [r.latency_ms for r in ok]
    tps = [r.tokens_per_sec for r in ok if r.tokens_per_sec > 0]
    total_cost = sum(cost_model.cost(r) for r in rs) if cost_model else 0.0
    n_passed = int(sum(passed))
    return CategoryMetrics(
        model=model, category=category, n=n, n_ok=len(ok), n_passed=n_passed,
        accuracy=stats.mean(passed), acc_low=ci.low, acc_high=ci.high,
        mean_score=stats.mean([r.score for r in rs]),
        latency_p50_ms=stats.percentile(lat, 50), latency_p95_ms=stats.percentile(lat, 95),
        latency_mean_ms=stats.mean(lat), tokens_per_sec=stats.percentile(tps, 50),
        failure_rate=1 - len(ok) / n if n else 0.0, total_cost=total_cost,
        cost_per_item=total_cost / n if n else 0.0,
        cost_per_correct=(total_cost / n_passed) if n_passed else None)


def aggregate(results: Iterable[ItemResult], *, cost_model: CostModel | None = None, seed: int = 0,
              n_resamples: int = 1000) -> dict[tuple[str, str], CategoryMetrics]:
    """Metrics per (model, category) plus per (model, ``_all``)."""
    groups: dict[tuple[str, str], list[ItemResult]] = defaultdict(list)
    for r in results:
        groups[(r.model, r.category)].append(r)
        groups[(r.model, ALL)].append(r)
    return {key: _metrics_for(key[0], key[1], rs, cost_model, seed, n_resamples)
            for key, rs in sorted(groups.items())}


def models_of(metrics: dict[tuple[str, str], CategoryMetrics]) -> list[str]:
    return sorted({m for m, _ in metrics})


def categories_of(metrics: dict[tuple[str, str], CategoryMetrics]) -> list[str]:
    return sorted({c for _, c in metrics if c != ALL})


def compare_models(results: Iterable[ItemResult], model_a: str, model_b: str, *, category: str | None = None,
                   metric: str = "passed", seed: int = 0, n_resamples: int = 2000) -> dict[str, stats.PairedResult]:
    """Paired comparison of two models on the items both answered, per category and overall."""
    by_model: dict[str, dict[str, ItemResult]] = defaultdict(dict)
    for r in results:
        if r.model in (model_a, model_b) and (category is None or r.category == category):
            by_model[r.model][r.item_id] = r
    a, b = by_model.get(model_a, {}), by_model.get(model_b, {})
    if not a or not b:
        missing = model_a if not a else model_b
        raise KeyError(f"no results for model {missing!r}")
    shared = sorted(set(a) & set(b))

    def val(r: ItemResult) -> float:
        return float(r.passed) if metric == "passed" else float(r.score)

    per_cat: dict[str, tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    for item_id in shared:
        cat = a[item_id].category
        for key in (cat, ALL):
            per_cat[key][0].append(val(a[item_id]))
            per_cat[key][1].append(val(b[item_id]))
    return {cat: stats.compare_paired(xs, ys, seed=seed, n_resamples=n_resamples)
            for cat, (xs, ys) in sorted(per_cat.items())}
