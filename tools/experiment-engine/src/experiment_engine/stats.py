"""Standard-library statistics for comparing samples of measurements."""
from __future__ import annotations

import bisect
import math
import random
from dataclasses import asdict, dataclass
from typing import Callable, Sequence


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else math.nan


def quantile(xs: Sequence[float], q: float) -> float:
    """Linear-interpolated quantile, ``q`` in [0, 1]."""
    if not xs:
        return math.nan
    s = sorted(xs)
    pos = (len(s) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def median(xs: Sequence[float]) -> float:
    return quantile(xs, 0.5)


def stdev(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def iqr(xs: Sequence[float]) -> float:
    return quantile(xs, 0.75) - quantile(xs, 0.25) if xs else math.nan


def geometric_mean(xs: Sequence[float]) -> float:
    pos = [x for x in xs if x > 0]
    if not pos:
        return math.nan
    return math.exp(sum(math.log(x) for x in pos) / len(pos))


def bootstrap_ci(xs: Sequence[float], *, stat: Callable[[Sequence[float]], float] = median,
                 n_resamples: int = 1000, confidence: float = 0.95, seed: int = 0) -> tuple[float, float]:
    if not xs:
        return (math.nan, math.nan)
    if len(set(xs)) == 1:
        return (xs[0], xs[0])
    rng = random.Random(seed)
    n = len(xs)
    data = list(xs)
    boots = sorted(stat([data[rng.randrange(n)] for _ in range(n)]) for _ in range(n_resamples))
    a = (1 - confidence) / 2
    return quantile(boots, a), quantile(boots, 1 - a)


def outliers_tukey(xs: Sequence[float], k: float = 1.5) -> list[int]:
    """Indices of values outside [Q1 - k*IQR, Q3 + k*IQR]."""
    if len(xs) < 4:
        return []
    q1, q3 = quantile(xs, 0.25), quantile(xs, 0.75)
    lo, hi = q1 - k * (q3 - q1), q3 + k * (q3 - q1)
    return [i for i, x in enumerate(xs) if x < lo or x > hi]


def outliers_mad(xs: Sequence[float], threshold: float = 3.5) -> list[int]:
    """Indices whose modified z-score (Iglewicz & Hoaglin) exceeds *threshold*."""
    if len(xs) < 3:
        return []
    med = median(xs)
    mad = median([abs(x - med) for x in xs])
    if mad == 0:  # fall back to the mean absolute deviation (scaled to match MAD)
        meanad = mean([abs(x - med) for x in xs])
        if meanad == 0:
            return []
        return [i for i, x in enumerate(xs) if abs((x - med) / (1.253314 * meanad)) > threshold]
    return [i for i, x in enumerate(xs) if abs(0.6745 * (x - med) / mad) > threshold]


@dataclass
class Description:
    n: int
    mean: float
    median: float
    stdev: float
    min: float
    max: float
    q1: float
    q3: float
    iqr: float
    ci_low: float
    ci_high: float
    outliers: int

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


def describe(xs: Sequence[float], *, seed: int = 0, n_resamples: int = 1000) -> Description:
    xs = [float(x) for x in xs if x is not None and math.isfinite(float(x))]
    if not xs:
        nan = math.nan
        return Description(0, nan, nan, nan, nan, nan, nan, nan, nan, nan, nan, 0)
    lo, hi = bootstrap_ci(xs, seed=seed, n_resamples=n_resamples)
    return Description(n=len(xs), mean=mean(xs), median=median(xs), stdev=stdev(xs), min=min(xs), max=max(xs),
                       q1=quantile(xs, 0.25), q3=quantile(xs, 0.75), iqr=iqr(xs), ci_low=lo, ci_high=hi,
                       outliers=len(outliers_tukey(xs)))


def _norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2))


@dataclass
class MannWhitney:
    u: float  # U statistic for sample a
    z: float
    p_value: float  # two-sided
    n_a: int
    n_b: int


def mann_whitney_u(a: Sequence[float], b: Sequence[float], *, continuity: bool = True) -> MannWhitney:
    """Two-sided Mann-Whitney U test, normal approximation with tie correction."""
    n1, n2 = len(a), len(b)
    if n1 == 0 or n2 == 0:
        return MannWhitney(math.nan, 0.0, 1.0, n1, n2)
    combined = sorted([(x, 0) for x in a] + [(x, 1) for x in b], key=lambda t: t[0])
    ranks = [0.0] * len(combined)
    tie_term = 0.0
    i = 0
    while i < len(combined):
        j = i
        while j + 1 < len(combined) and combined[j + 1][0] == combined[i][0]:
            j += 1
        r = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[k] = r
        t = j - i + 1
        tie_term += t ** 3 - t
        i = j + 1
    r1 = sum(r for r, (_, g) in zip(ranks, combined) if g == 0)
    u1 = r1 - n1 * (n1 + 1) / 2
    mu = n1 * n2 / 2
    n = n1 + n2
    var = n1 * n2 / 12 * ((n + 1) - tie_term / (n * (n - 1))) if n > 1 else 0.0
    if var <= 0:
        return MannWhitney(u1, 0.0, 1.0, n1, n2)
    diff = u1 - mu
    if continuity and diff != 0:
        diff -= math.copysign(0.5, diff)
    z = diff / math.sqrt(var)
    return MannWhitney(u1, z, min(1.0, 2 * _norm_sf(abs(z))), n1, n2)


def cliffs_delta(a: Sequence[float], b: Sequence[float]) -> float:
    """P(a > b) - P(a < b), in [-1, 1]. O((n+m) log m)."""
    if not a or not b:
        return 0.0
    sb = sorted(b)
    m = len(sb)
    total = 0
    for x in a:
        lt = bisect.bisect_left(sb, x)  # b values < x
        gt = m - bisect.bisect_right(sb, x)  # b values > x
        total += lt - gt
    return total / (len(a) * m)


def effect_magnitude(delta: float) -> str:
    d = abs(delta)
    if d < 0.147:
        return "negligible"
    if d < 0.33:
        return "small"
    if d < 0.474:
        return "medium"
    return "large"


@dataclass
class Comparison:
    """How sample *a* compares with sample *b* for a metric where ``goal`` is min or max."""

    p_value: float
    delta: float
    magnitude: str
    median_a: float
    median_b: float
    ratio: float  # median_a / median_b
    a_better: bool
    significant: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def compare_samples(a: Sequence[float], b: Sequence[float], *, goal: str = "min", alpha: float = 0.05,
                    min_effect: float = 0.147) -> Comparison:
    mw = mann_whitney_u(a, b)
    d = cliffs_delta(a, b)
    ma, mb = median(a) if a else math.nan, median(b) if b else math.nan
    ratio = ma / mb if mb and not math.isnan(mb) else math.nan
    a_better = (ma < mb) if goal == "min" else (ma > mb)
    # Require Cliff's delta direction to agree with median direction when medians differ
    direction_agrees = (d < 0) if (ma < mb) else ((d > 0) if (ma > mb) else True)
    significant = mw.p_value < alpha and abs(d) >= min_effect and direction_agrees
    return Comparison(mw.p_value, d, effect_magnitude(d), ma, mb, ratio, a_better, significant)
