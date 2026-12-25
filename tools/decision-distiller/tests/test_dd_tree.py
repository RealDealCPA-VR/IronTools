from __future__ import annotations

import math
import random

import pytest

from decision_distiller.tree import (
    CART,
    Node,
    TreeParams,
    class_weights,
    entropy,
    find_leaf,
    gini,
    impurity_importance,
    predict,
    prune,
    pruning_path,
    tree_stats,
)


def test_impurity_values():
    assert gini({"a": 5, "b": 5}) == pytest.approx(0.5)
    assert gini({"a": 10}) == 0.0
    assert gini({"a": 1, "b": 1, "c": 2}) == pytest.approx(1 - (0.0625 + 0.0625 + 0.25))
    assert entropy({"a": 5, "b": 5}) == pytest.approx(1.0)
    assert entropy({"a": 1, "b": 1, "c": 2}) == pytest.approx(1.5)
    assert gini({}) == 0.0 and entropy({"a": 0}) == 0.0


def _numeric_data(n=200, seed=1):
    rng = random.Random(seed)
    X, y = [], []
    for _ in range(n):
        a = rng.uniform(0, 100)
        X.append({"amount": a, "noise": rng.uniform(0, 1)})
        y.append("high" if a > 60 else "low")
    return X, y


def test_numeric_threshold_recovered():
    X, y = _numeric_data()
    root = CART([("amount", "numeric"), ("noise", "numeric")], TreeParams(max_depth=3)).fit(X, y)
    assert root.feature == "amount" and 55 < root.threshold < 65
    assert predict(root, X) == y
    assert tree_stats(root)["leaves"] == 2  # pure children stop growing


def test_categorical_subset_binary_and_multiclass():
    rng = random.Random(2)
    X, y = [], []
    for _ in range(300):
        c = rng.choice("abcdef")
        X.append({"cat": c})
        y.append("yes" if c in "ace" else "no")
    root = CART([("cat", "categorical")], TreeParams()).fit(X, y)
    assert root.kind == "categorical"
    assert {tuple(root.left_values), tuple(root.right_values)} == {("a", "c", "e"), ("b", "d", "f")}
    assert tree_stats(root)["leaves"] == 2
    # multiclass: three classes from five categories needs two subset splits
    X2, y2 = [], []
    for _ in range(300):
        c = rng.choice("vwxyz")
        X2.append({"cat": c})
        y2.append({"v": "p", "w": "p", "x": "q", "y": "r", "z": "r"}[c])
    root2 = CART([("cat", "categorical")], TreeParams()).fit(X2, y2)
    assert predict(root2, X2) == y2 and tree_stats(root2)["leaves"] == 3


def test_interaction_rule_recovered():
    rng = random.Random(3)
    X, y = [], []
    for _ in range(600):
        amount = rng.uniform(0, 10000)
        vendor = rng.choice(["new", "approved", "preferred"])
        X.append({"amount": amount, "vendor_status": vendor})
        y.append("require_approval" if amount > 5000 and vendor == "new" else "approve")
    root = CART([("amount", "numeric"), ("vendor_status", "categorical")], TreeParams()).fit(X, y)
    assert predict(root, X) == y
    leaf, path = find_leaf(root, {"amount": 7200.0, "vendor_status": "new"})
    assert leaf.prediction == "require_approval"
    feats = {p[0] for p in path}
    assert feats == {"amount", "vendor_status"}


def test_stopping_rules():
    X, y = _numeric_data(100)
    root = CART([("amount", "numeric")], TreeParams(max_depth=0)).fit(X, y)
    assert root.is_leaf
    root = CART([("amount", "numeric")], TreeParams(min_samples_split=1000)).fit(X, y)
    assert root.is_leaf
    root = CART([("amount", "numeric")], TreeParams(min_samples_leaf=60)).fit(X, y)
    assert root.is_leaf  # no split leaves 60 on each side of 100 rows
    root = CART([("noise", "numeric")], TreeParams(max_depth=10, min_samples_leaf=20)).fit(X, y)
    assert all(l.n >= 20 for l in root.leaves())


def test_missing_values_routed_to_purer_side():
    X, y = [], []
    for i in range(100):
        X.append({"po": "full" if i < 60 else ("partial" if i < 80 else None)})
        y.append("release" if i < 80 else "hold")
    root = CART([("po", "categorical")], TreeParams(min_samples_leaf=5)).fit(X, y)
    # present values are all 'release'; the split is only useful because missing rows (all 'hold')
    # are sent to the smaller 'partial' side instead of the heavier 'full' side
    assert root.feature == "po" and root.left_values == ["full"]
    assert root.missing_left is False
    # numeric: missing rows behave like the high values
    X2 = [{"v": float(i)} if i % 10 else {"v": None} for i in range(200)]
    y2 = ["b" if (x["v"] is None or x["v"] > 120) else "a" for x in X2]
    root2 = CART([("v", "numeric")], TreeParams()).fit(X2, y2)
    assert root2.missing_left is False
    assert predict(root2, [{"v": None}, {"v": 10.0}, {"v": 150.0}]) == ["b", "a", "b"]


def test_unseen_category_follows_missing_branch():
    X = [{"c": "a"}] * 30 + [{"c": "b"}] * 10
    y = ["x"] * 30 + ["y"] * 10
    root = CART([("c", "categorical")], TreeParams(min_samples_leaf=2)).fit(X, y)
    leaf, path = find_leaf(root, {"c": "zzz"})
    assert path[0][3] is True  # flagged as unseen
    assert leaf.prediction == ("x" if root.missing_left == (root.left_values == ["a"]) else "y")


def test_class_and_sample_weights():
    assert class_weights(["a", "a", "a", "b"], [1, 1, 1, 1], "balanced") == pytest.approx({"a": 4 / 6, "b": 2.0})
    assert class_weights(["a", "b"], [1, 1], {"b": 3}) == {"a": 1.0, "b": 3.0}
    with pytest.raises(ValueError):
        class_weights(["a"], [1], "weird")
    # a single feature-less leaf: weights decide the majority
    X = [{"f": 1.0}] * 10
    y = ["a"] * 7 + ["b"] * 3
    assert CART([("f", "numeric")]).fit(X, y).prediction == "a"
    assert CART([("f", "numeric")], TreeParams(class_weight={"b": 5})).fit(X, y).prediction == "b"
    assert CART([("f", "numeric")]).fit(X, y, [1] * 7 + [10] * 3).prediction == "b"


def test_entropy_criterion_and_bad_criterion():
    X, y = _numeric_data()
    root = CART([("amount", "numeric")], TreeParams(criterion="entropy")).fit(X, y)
    assert predict(root, X) == y
    with pytest.raises(ValueError):
        CART([("amount", "numeric")], TreeParams(criterion="mse"))
    with pytest.raises(ValueError):
        CART([("amount", "numeric")]).fit([], [])


def _noisy_tree():
    rng = random.Random(5)
    X, y = [], []
    for _ in range(400):
        a = rng.uniform(0, 100)
        X.append({"a": a, "b": rng.uniform(0, 100)})
        lab = "hi" if a > 50 else "lo"
        if rng.random() < 0.15:
            lab = "lo" if lab == "hi" else "hi"
        y.append(lab)
    return CART([("a", "numeric"), ("b", "numeric")], TreeParams(max_depth=8, min_samples_leaf=1,
                                                                  min_samples_split=2)).fit(X, y), X, y


def test_pruning_path_and_prune():
    root, X, y = _noisy_tree()
    full = tree_stats(root)["leaves"]
    path = pruning_path(root)
    alphas = [a for a, _ in path]
    leaves = [n for _, n in path]
    assert alphas == sorted(alphas) and leaves[0] == full and leaves[-1] == 1
    assert all(leaves[i] > leaves[i + 1] for i in range(len(leaves) - 1))
    assert tree_stats(prune(root, 0.0))["leaves"] == full
    assert prune(root, 10.0).is_leaf
    mid = prune(root, alphas[len(alphas) // 2])
    assert 1 <= tree_stats(mid)["leaves"] < full
    # pruning returns a copy; the original is untouched
    assert tree_stats(root)["leaves"] == full
    # a heavily pruned tree still splits on the informative feature
    small = prune(root, alphas[-2])
    assert small.feature == "a" and tree_stats(small)["leaves"] == 2


def test_alpha_formula_on_hand_built_tree():
    # root: 10 a / 10 b (gini 0.5); split into (10 a, 2 b) and (0 a, 8 b)
    leaf_l = Node(1, 1, {"a": 10.0, "b": 2.0}, {"a": 10, "b": 2}, gini({"a": 10, "b": 2}))
    leaf_r = Node(2, 1, {"a": 0.0, "b": 8.0}, {"a": 0, "b": 8}, 0.0)
    root = Node(0, 0, {"a": 10.0, "b": 10.0}, {"a": 10, "b": 10}, 0.5, feature="x", kind="numeric", threshold=1.0,
                left=leaf_l, right=leaf_r)
    # R(t) = 20*0.5/20 = 0.5; R(T_t) = 12*gini/20 ; alpha = R(t) - R(T_t) over (2 - 1)
    expected = 0.5 - 12 * gini({"a": 10, "b": 2}) / 20
    path = pruning_path(root)
    assert path[1][0] == pytest.approx(expected) and path[1][1] == 1
    assert not prune(root, expected * 0.99).is_leaf and prune(root, expected * 1.01).is_leaf


def test_node_serialisation_and_importance():
    root, X, y = _noisy_tree()
    clone = Node.from_dict(root.to_dict())
    assert predict(clone, X) == predict(root, X)
    imp = impurity_importance(root)
    assert set(imp) <= {"a", "b"} and math.isclose(sum(imp.values()), 1.0)
    assert imp["a"] > imp.get("b", 0)


def test_numerical_stability_and_edge_splits():
    # negative floating-point cancellation never yields negative impurity
    assert gini({"a": 1.0, "b": -1e-16}) == 0.0
    assert entropy({"a": 1.0, "b": -1e-16}) == 0.0
    # adjacent IEEE-754 floats still split cleanly
    lo = math.nextafter(1.0, 2.0)
    hi = math.nextafter(lo, 2.0)
    X_adj = [{"v": lo}] * 6 + [{"v": hi}] * 6
    y_adj = ["a"] * 6 + ["b"] * 6
    root_adj = CART([("v", "numeric")], TreeParams(min_samples_leaf=5)).fit(X_adj, y_adj)
    assert not root_adj.is_leaf and predict(root_adj, X_adj) == y_adj
    # huge floats do not overflow midpoint to inf
    X_big = [{"v": 1e308}] * 6 + [{"v": 1.5e308}] * 6
    root_big = CART([("v", "numeric")], TreeParams(min_samples_leaf=5)).fit(X_big, y_adj)
    assert not root_big.is_leaf and math.isfinite(root_big.threshold) and predict(root_big, X_big) == y_adj
    # scale-invariant splitting under tiny sample weights and normalized min_impurity_decrease
    X_w = [{"x": 1.0}] * 10 + [{"x": 10.0}] * 10
    y_w = ["a"] * 10 + ["b"] * 10
    r_tiny = CART([("x", "numeric")], TreeParams(min_samples_leaf=5)).fit(X_w, y_w, w=[1e-13] * 20)
    assert not r_tiny.is_leaf and predict(r_tiny, X_w) == y_w
    r_mid = CART([("x", "numeric")], TreeParams(min_samples_leaf=5, min_impurity_decrease=0.6)).fit(X_w, y_w)
    assert r_mid.is_leaf  # max gini decrease on 50/50 split is 0.5 < 0.6
    # NaN / inf / bool / garbage on numeric node route via missing_left and flag unseen
    for bad in (float("nan"), float("inf"), True, "not-a-num"):
        leaf, path = find_leaf(root_adj, {"v": bad})
        assert path[0][3] is True and leaf is (root_adj.left if root_adj.missing_left else root_adj.right)


def test_tree_validation_errors():
    with pytest.raises(ValueError):
        CART([("x", "numeric")], TreeParams(max_depth=-1))
    with pytest.raises(ValueError):
        CART([("x", "numeric")], TreeParams(min_samples_split=1))
    with pytest.raises(ValueError):
        CART([("x", "numeric")], TreeParams(min_samples_leaf=0))
    with pytest.raises(ValueError):
        CART([("x", "numeric")], TreeParams(min_impurity_decrease=-0.1))
    with pytest.raises(ValueError):
        CART([("x", "numeric")]).fit([{"x": 1.0}], ["a", "b"])
    with pytest.raises(ValueError):
        CART([("x", "numeric")]).fit([{"x": 1.0}], ["a"], w=[1.0, 2.0])
    with pytest.raises(ValueError):
        CART([("x", "numeric")]).fit([{"x": 1.0}], ["a"], w=[-1.0])
    with pytest.raises(ValueError):
        CART([("x", "numeric")]).fit([{"x": 1.0}], ["a"], w=[0.0])
    with pytest.raises(ValueError):
        class_weights(["a", "b"], [1.0, 1.0], {"a": -2.0})
    # zero-weight class under balanced does not divide by zero
    cw = class_weights(["a", "b"], [1.0, 0.0], "balanced")
    assert cw["a"] > 0 and cw["b"] == 1.0
