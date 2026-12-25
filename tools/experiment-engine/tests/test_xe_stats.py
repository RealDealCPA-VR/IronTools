from __future__ import annotations

import math

import pytest

from experiment_engine.stats import (
    bootstrap_ci,
    cliffs_delta,
    compare_samples,
    describe,
    effect_magnitude,
    geometric_mean,
    iqr,
    mann_whitney_u,
    median,
    outliers_mad,
    outliers_tukey,
    quantile,
    stdev,
)


def test_quantiles():
    xs = [1, 2, 3, 4, 5]
    assert median(xs) == 3 and quantile(xs, 0.25) == 2 and iqr(xs) == 2
    assert median([1, 2, 3, 4]) == 2.5
    assert math.isnan(median([]))
    assert stdev([1, 1, 1]) == 0
    assert geometric_mean([1, 4]) == pytest.approx(2.0)


def test_mann_whitney_hand_computed():
    r = mann_whitney_u([1, 2, 3], [4, 5, 6])
    assert r.u == 0
    # mu = 4.5, var = 5.25, continuity-corrected z = -4 / sqrt(5.25)
    assert r.z == pytest.approx(-4 / math.sqrt(5.25))
    assert r.p_value == pytest.approx(0.0809, abs=1e-4)


def test_mann_whitney_symmetry_and_ties():
    a, b = [1, 1, 2, 5, 7], [1, 2, 3, 3, 9, 10]
    ab, ba = mann_whitney_u(a, b), mann_whitney_u(b, a)
    assert ab.u + ba.u == len(a) * len(b)
    assert ab.p_value == pytest.approx(ba.p_value)
    same = mann_whitney_u([2, 2, 2], [2, 2, 2])
    assert same.p_value == 1.0
    assert mann_whitney_u([], [1]).p_value == 1.0


def test_mann_whitney_large_separation_is_significant():
    a = [1.0 + i * 0.01 for i in range(30)]
    b = [2.0 + i * 0.01 for i in range(30)]
    assert mann_whitney_u(a, b).p_value < 1e-9


def test_cliffs_delta():
    assert cliffs_delta([1, 2, 3], [4, 5, 6]) == -1.0
    assert cliffs_delta([4, 5, 6], [1, 2, 3]) == 1.0
    assert cliffs_delta([1, 2, 3, 4], [2, 3]) == 0.0
    assert cliffs_delta([1, 2], [1, 2]) == 0.0
    assert cliffs_delta([], [1]) == 0.0
    assert [effect_magnitude(d) for d in (0.1, -0.2, 0.4, -0.9)] == ["negligible", "small", "medium", "large"]


def test_outliers():
    xs = [10, 11, 10, 12, 11, 10, 95]
    assert outliers_tukey(xs) == [6]
    assert outliers_mad(xs) == [6]
    assert outliers_tukey([1, 2, 3]) == []
    assert outliers_mad([5, 5, 5, 5]) == []
    assert outliers_mad([5, 5, 5, 5, 5, 6]) == [5]  # MAD = 0 falls back to mean absolute deviation


def test_describe_and_bootstrap():
    d = describe([1, 2, 3, 4, 100], seed=1)
    assert d.n == 5 and d.median == 3 and d.outliers == 1
    assert d.ci_low <= 3 <= d.ci_high
    assert describe([]).n == 0
    assert bootstrap_ci([7, 7, 7]) == (7, 7)
    assert bootstrap_ci([1, 2, 3, 4], seed=3) == bootstrap_ci([1, 2, 3, 4], seed=3)


def test_compare_samples():
    fast, slow = [1.0, 1.1, 0.9, 1.05, 0.95] * 4, [2.0, 2.1, 1.9, 2.05, 1.95] * 4
    c = compare_samples(fast, slow, goal="min")
    assert c.significant and c.a_better and c.delta == -1.0 and c.ratio == pytest.approx(0.5, rel=0.05)
    m = compare_samples(fast, slow, goal="max")
    assert m.significant and not m.a_better
    noise = compare_samples([1, 2, 3, 4], [1.5, 2.5, 3.5, 4.5])
    assert not noise.significant
