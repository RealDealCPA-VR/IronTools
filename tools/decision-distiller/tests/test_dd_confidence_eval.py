from __future__ import annotations

import random

import pytest

from decision_distiller.confidence import (
    ESCALATE,
    apply_threshold,
    coverage_curve,
    laplace,
    leaf_confidence,
    recommend_threshold,
    wilson_interval,
    wilson_lower,
    z_for,
)
from decision_distiller.data import build_dataset
from decision_distiller.evaluate import (
    class_report,
    confusion_matrix,
    cross_validate,
    permutation_importance,
    select_alpha,
    stratified_kfold,
)
from decision_distiller.tree import TreeParams


def test_z_and_wilson_hand_values():
    assert z_for(0.95) == pytest.approx(1.959964, abs=1e-5)
    assert z_for(0.90) == pytest.approx(1.644854, abs=1e-5)
    lo, hi = wilson_interval(8, 10)  # textbook: (0.4902, 0.9433)
    assert lo == pytest.approx(0.4902, abs=1e-3) and hi == pytest.approx(0.9433, abs=1e-3)
    assert wilson_lower(0, 10) == 0.0
    assert wilson_interval(0, 0) == (0.0, 1.0)
    # same proportion, more evidence -> higher lower bound
    assert wilson_lower(3, 3) < wilson_lower(30, 30) < wilson_lower(300, 300) < 1.0
    assert wilson_lower(95, 100, 0.99) < wilson_lower(95, 100, 0.95)


def test_laplace_and_leaf_confidence():
    p = laplace({"a": 3, "b": 0}, ["a", "b", "c"])
    assert p == pytest.approx({"a": 4 / 6, "b": 1 / 6, "c": 1 / 6})
    assert sum(p.values()) == pytest.approx(1.0)
    assert leaf_confidence({"a": 8, "b": 2}, "a") == pytest.approx(wilson_lower(8, 10))
    assert apply_threshold("approve", 0.7, 0.8) == ESCALATE
    assert apply_threshold("approve", 0.8, 0.8) == "approve"


def test_coverage_curve_and_recommendation():
    confs = [0.95, 0.9, 0.85, 0.6, 0.5, 0.3]
    correct = [True, True, True, False, True, False]
    curve = coverage_curve(confs, correct, thresholds=[0.0, 0.5, 0.8, 0.95, 0.99])
    by_t = {p.threshold: p for p in curve}
    assert by_t[0.0].coverage == 1.0 and by_t[0.0].accuracy == pytest.approx(4 / 6)
    assert by_t[0.5].automated == 5 and by_t[0.5].accuracy == pytest.approx(4 / 5)
    assert by_t[0.8].accuracy == 1.0 and by_t[0.8].coverage == 0.5
    assert by_t[0.99].accuracy is None and by_t[0.99].escalated == 6
    rec = recommend_threshold(curve, 0.95)
    assert rec.threshold == 0.8  # highest coverage reaching 95%
    assert recommend_threshold(curve, 0.75).threshold == 0.5
    assert recommend_threshold(curve, 1.01) is None
    default = coverage_curve(confs, correct)
    assert any(abs(p.threshold - 0.85) < 1e-9 for p in default)  # observed values are candidates


def test_stratified_kfold():
    y = ["a"] * 50 + ["b"] * 10
    folds = stratified_kfold(y, 5, seed=1)
    assert sorted(i for f in folds for i in f) == list(range(60))
    for f in folds:
        assert sum(1 for i in f if y[i] == "b") == 2 and len(f) == 12
    assert stratified_kfold(y, 5, seed=1) == folds  # deterministic
    with pytest.raises(ValueError):
        stratified_kfold(y, 1)


def test_confusion_and_report():
    t = ["a", "a", "b", "b", "b"]
    p = ["a", "b", "b", "b", "a"]
    cm = confusion_matrix(t, p, ["a", "b"])
    assert cm == {"a": {"a": 1, "b": 1}, "b": {"a": 1, "b": 2}}
    rep = class_report(t, p, ["a", "b"])
    assert rep["a"]["precision"] == pytest.approx(0.5) and rep["b"]["recall"] == pytest.approx(2 / 3)
    assert rep["_accuracy"] == pytest.approx(0.6)
    cm2 = confusion_matrix(["a"], ["ESCALATE"], ["a"])
    assert cm2["a"]["ESCALATE"] == 1


def _noisy_ds(n=400, noise=0.15, seed=0):
    rng = random.Random(seed)
    rows = []
    for _ in range(n):
        a = rng.uniform(0, 100)
        lab = "hi" if a > 50 else "lo"
        if rng.random() < noise:
            lab = "lo" if lab == "hi" else "hi"
        rows.append({"a": round(a, 2), "junk": round(rng.uniform(0, 100), 2), "cat": rng.choice("xyz"), "y": lab})
    return build_dataset(rows, "y")


def test_cv_alpha_selects_small_tree_on_noise():
    ds = _noisy_ds()
    params = TreeParams(max_depth=8, min_samples_leaf=1, min_samples_split=2)
    choice = select_alpha(ds, params, folds=5, seed=0)
    assert choice.alpha > 0 and choice.leaves <= 4
    cv_pruned = cross_validate(ds, params, folds=5, alpha=choice.alpha)
    cv_full = cross_validate(ds, params, folds=5, alpha=0.0)
    assert cv_pruned.accuracy > cv_full.accuracy
    assert 0.75 < cv_pruned.accuracy < 0.95
    assert len(cv_pruned.predictions) == len(ds) and all(0 <= c <= 1 for c in cv_pruned.confidences)
    assert sum(sum(r.values()) for r in cv_pruned.confusion.values()) == len(ds)


def test_permutation_importance():
    ds = _noisy_ds(noise=0.0)
    fn = lambda x: "hi" if x["a"] > 50 else "lo"  # noqa: E731
    imp = permutation_importance(fn, ds.X, ds.y, ["a", "junk", "cat"], repeats=3, seed=1)
    assert imp["a"] > 0.3 and imp["junk"] == 0 and imp["cat"] == 0
    assert list(imp)[0] == "a"
    assert permutation_importance(fn, [], [], ["a"]) == {}


def test_confidence_and_cv_edge_cases():
    for bad in (0.0, 1.0, -0.5, 1.5, float("nan")):
        with pytest.raises(ValueError):
            z_for(bad)
    with pytest.raises(ValueError):
        stratified_kfold(["a", "b", "a"], 5)
    # Single-class 4-row dataset with folds=5 clamps to 4 folds (no empty 0.0 fold) and alpha=0.0
    ds = build_dataset([{"x": i, "y": "only"} for i in range(4)], "y")
    choice = select_alpha(ds, TreeParams(), folds=5, seed=0)
    assert choice.alpha == 0.0 and choice.leaves == 1
    cv = cross_validate(ds, TreeParams(), folds=5, seed=0)
    assert cv.folds == 4 and cv.accuracy == 1.0 and all(a == 1.0 for a in cv.fold_accuracies)
    with pytest.raises(ValueError):
        cross_validate(ds, TreeParams(), folds=1)
    with pytest.raises(ValueError):
        select_alpha(ds, TreeParams(), folds=1)
