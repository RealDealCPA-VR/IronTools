from __future__ import annotations

import math

import pytest

from model_profiler.stats import (
    bootstrap_ci,
    compare_paired,
    mean,
    paired_bootstrap,
    percentile,
    sign_test,
    stdev,
    wilson_interval,
)


def test_percentile_matches_linear_interpolation():
    xs = [1, 2, 3, 4]
    assert percentile(xs, 50) == 2.5
    assert percentile(xs, 0) == 1 and percentile(xs, 100) == 4
    assert percentile(xs, 95) == pytest.approx(3.85)
    assert percentile([], 50) == 0.0 and percentile([7], 90) == 7


def test_mean_stdev():
    assert mean([1, 2, 3]) == 2 and mean([]) == 0
    assert stdev([2, 4, 4, 4, 5, 5, 7, 9]) == pytest.approx(2.138089935)
    assert stdev([1]) == 0


def test_bootstrap_ci_properties():
    xs = [1.0] * 30 + [0.0] * 10
    ci = bootstrap_ci(xs, seed=1)
    assert ci.estimate == 0.75
    assert ci.low < 0.75 < ci.high
    assert 0.55 < ci.low and ci.high < 0.9
    assert bootstrap_ci(xs, seed=1).low == ci.low  # deterministic
    const = bootstrap_ci([1.0, 1.0, 1.0])
    assert const.low == const.high == 1.0
    assert bootstrap_ci([]).estimate == 0.0


def test_wilson_interval():
    iv = wilson_interval(8, 10)
    assert iv.estimate == 0.8
    assert iv.low == pytest.approx(0.4902, abs=1e-3) and iv.high == pytest.approx(0.9433, abs=1e-3)
    assert wilson_interval(0, 0).high == 0


def test_sign_test_exact_values():
    # 9 wins vs 1 loss: two-sided p = 2 * (1 + 10) / 1024
    wa, wb, ties, p = sign_test([1] * 9 + [0] + [1, 1], [0] * 9 + [1] + [1, 1])
    assert (wa, wb, ties) == (9, 1, 2)
    assert p == pytest.approx(22 / 1024)
    assert sign_test([1, 0], [1, 0])[3] == 1.0
    assert sign_test([1, 0], [0, 1])[3] == 1.0


def test_paired_bootstrap():
    a = [1.0] * 18 + [0.0] * 2
    b = [0.0] * 14 + [1.0] * 6
    diff, lo, hi, p = paired_bootstrap(a, b, seed=3)
    assert diff == pytest.approx(0.6)
    assert lo > 0 and hi <= 1.0 and p < 0.01
    same = paired_bootstrap([1, 0, 1], [1, 0, 1])
    assert same == (0.0, 0.0, 0.0, 1.0)
    with pytest.raises(ValueError):
        paired_bootstrap([1], [1, 2])
    assert paired_bootstrap([], [])[3] == 1.0


def test_compare_paired_verdicts():
    strong = compare_paired([1.0] * 20, [0.0] * 20)
    assert strong.significant and strong.p_sign < 1e-5
    assert "A is significantly better" == strong.verdict()
    weak = compare_paired([1, 0, 1, 0, 1], [0, 1, 1, 0, 0])
    assert not weak.significant and weak.verdict() == "no significant difference"
    b_better = compare_paired([0.0] * 12, [1.0] * 12)
    assert b_better.verdict("x", "y") == "y is significantly better"
    assert compare_paired([], []).verdict() == "no shared items"
    assert set(strong.to_dict()) >= {"diff", "ci_low", "ci_high", "p_sign", "significant"}
