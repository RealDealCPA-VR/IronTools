"""Small, dependency-free statistics toolkit used by metrics, compare and routing."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable, Sequence


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def percentile(xs: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile (``q`` in [0, 100]), same as numpy's default."""
    if not 0 <= q <= 100:
        raise ValueError(f"percentile q must be in [0, 100], got {q}")
    if not xs:
        return 0.0
    s = sorted(xs)
    if len(s) == 1:
        return float(s[0])
    pos = (len(s) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return float(s[lo] + (s[hi] - s[lo]) * frac)


def stdev(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


@dataclass
class Interval:
    estimate: float
    low: float
    high: float

    def to_dict(self) -> dict[str, float]:
        return {"estimate": self.estimate, "low": self.low, "high": self.high}


def bootstrap_ci(xs: Sequence[float], *, stat: Callable[[Sequence[float]], float] = mean,
                 n_resamples: int = 2000, confidence: float = 0.95, seed: int = 0) -> Interval:
    """Percentile bootstrap confidence interval for ``stat(xs)``."""
    if not xs:
        return Interval(0.0, 0.0, 0.0)
    est = stat(xs)
    if len(xs) == 1 or len(set(xs)) == 1:
        return Interval(est, est, est)
    rng = random.Random(seed)
    n = len(xs)
    data = list(xs)
    samples = sorted(stat([data[rng.randrange(n)] for _ in range(n)]) for _ in range(n_resamples))
    alpha = (1 - confidence) / 2
    return Interval(est, percentile(samples, 100 * alpha), percentile(samples, 100 * (1 - alpha)))


def wilson_interval(successes: int, n: int, confidence: float = 0.95) -> Interval:
    """Wilson score interval for a binomial proportion (useful for tiny samples)."""
    if n < 0 or successes < 0 or successes > n:
        raise ValueError(f"invalid counts: successes={successes}, n={n}")
    if n == 0:
        return Interval(0.0, 0.0, 0.0)
    z = _z_for(confidence)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return Interval(p, max(0.0, centre - half), min(1.0, centre + half))


def _z_for(confidence: float) -> float:
    # inverse normal CDF via bisection on erf (stdlib only)
    target = 1 - (1 - confidence) / 2
    lo, hi = 0.0, 10.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if 0.5 * (1 + math.erf(mid / math.sqrt(2))) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


@dataclass
class PairedResult:
    n: int
    mean_a: float
    mean_b: float
    diff: float  # mean_a - mean_b
    ci_low: float
    ci_high: float
    p_bootstrap: float
    wins_a: int
    wins_b: int
    ties: int
    p_sign: float

    @property
    def significant(self) -> bool:
        return self.n >= 2 and (self.ci_low > 0 or self.ci_high < 0)

    def verdict(self, name_a: str = "A", name_b: str = "B", alpha: float = 0.05) -> str:
        if self.n == 0:
            return "no shared items"
        if self.significant and self.p_sign < alpha:
            return f"{name_a if self.diff > 0 else name_b} is significantly better"
        if self.significant:
            return f"{name_a if self.diff > 0 else name_b} is better (bootstrap CI excludes 0; sign test p={self.p_sign:.3f})"
        return "no significant difference"

    def to_dict(self) -> dict[str, float | int | bool]:
        return {"n": self.n, "mean_a": self.mean_a, "mean_b": self.mean_b, "diff": self.diff,
                "ci_low": self.ci_low, "ci_high": self.ci_high, "p_bootstrap": self.p_bootstrap,
                "wins_a": self.wins_a, "wins_b": self.wins_b, "ties": self.ties, "p_sign": self.p_sign,
                "significant": self.significant}


def paired_bootstrap(a: Sequence[float], b: Sequence[float], *, n_resamples: int = 2000,
                     confidence: float = 0.95, seed: int = 0) -> tuple[float, float, float, float]:
    """Paired bootstrap of ``mean(a - b)``. Returns (diff, ci_low, ci_high, two-sided p)."""
    if len(a) != len(b):
        raise ValueError("paired samples must have equal length")
    if not a:
        return 0.0, 0.0, 0.0, 1.0
    d = [x - y for x, y in zip(a, b)]
    obs = mean(d)
    if len(d) == 1:
        return obs, obs, obs, 1.0
    if all(v == d[0] for v in d):
        return obs, obs, obs, (1.0 if obs == 0 else 0.0)
    rng = random.Random(seed)
    n = len(d)
    boots = sorted(mean([d[rng.randrange(n)] for _ in range(n)]) for _ in range(n_resamples))
    alpha = (1 - confidence) / 2
    # p-value: how often the centred bootstrap distribution is at least as extreme as observed
    centred = [x - obs for x in boots]
    extreme = sum(1 for x in centred if abs(x) >= abs(obs) - 1e-12)
    p = (extreme + 1) / (n_resamples + 1)
    return obs, percentile(boots, 100 * alpha), percentile(boots, 100 * (1 - alpha)), min(1.0, p)


def sign_test(a: Sequence[float], b: Sequence[float]) -> tuple[int, int, int, float]:
    """Exact two-sided sign test. Returns (wins_a, wins_b, ties, p-value). Ties are dropped."""
    if len(a) != len(b):
        raise ValueError("paired samples must have equal length")
    wins_a = sum(1 for x, y in zip(a, b) if x > y)
    wins_b = sum(1 for x, y in zip(a, b) if y > x)
    ties = len(a) - wins_a - wins_b
    n = wins_a + wins_b
    if n == 0:
        return wins_a, wins_b, ties, 1.0
    k = min(wins_a, wins_b)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return wins_a, wins_b, ties, min(1.0, 2 * tail)


def compare_paired(a: Sequence[float], b: Sequence[float], *, seed: int = 0,
                   n_resamples: int = 2000) -> PairedResult:
    diff, lo, hi, p = paired_bootstrap(a, b, seed=seed, n_resamples=n_resamples)
    wa, wb, ties, ps = sign_test(a, b)
    return PairedResult(n=len(a), mean_a=mean(a), mean_b=mean(b), diff=diff, ci_low=lo, ci_high=hi,
                        p_bootstrap=p, wins_a=wa, wins_b=wb, ties=ties, p_sign=ps)
