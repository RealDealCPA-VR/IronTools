"""Stratified cross-validation, alpha selection, confusion matrices and feature importance."""
from __future__ import annotations

import math
import random
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Sequence

from .confidence import CurvePoint, coverage_curve, laplace, leaf_confidence
from .data import Dataset
from .tree import CART, Node, TreeParams, find_leaf, prune, pruning_path


def stratified_kfold(y: Sequence[str], k: int, seed: int = 0) -> list[list[int]]:
    """Test-index lists for k folds; every class is spread evenly over the folds."""
    if k < 2:
        raise ValueError("need at least 2 folds")
    if k > len(y):
        raise ValueError(f"cannot split {len(y)} rows into {k} folds")
    rng = random.Random(seed)
    by_class: dict[str, list[int]] = {}
    for i, label in enumerate(y):
        by_class.setdefault(label, []).append(i)
    folds: list[list[int]] = [[] for _ in range(k)]
    offset = 0
    for label in sorted(by_class):
        idx = by_class[label]
        rng.shuffle(idx)
        for j, i in enumerate(idx):
            folds[(j + offset) % k].append(i)
        offset += len(idx)
    return [sorted(f) for f in folds]


def features_of(ds: Dataset) -> list[tuple[str, str]]:
    return [(f.name, f.kind) for f in ds.schema.features]


def fit_tree(ds: Dataset, params: TreeParams, idx: Sequence[int] | None = None) -> Node:
    sel = list(range(len(ds))) if idx is None else list(idx)
    return CART(features_of(ds), params).fit([ds.X[i] for i in sel], [ds.y[i] for i in sel], [ds.w[i] for i in sel])


def confusion_matrix(y_true: Sequence[str], y_pred: Sequence[str], classes: Sequence[str]) -> dict[str, dict[str, int]]:
    labels = list(classes) + sorted({p for p in y_pred if p not in classes})
    cm = {t: {p: 0 for p in labels} for t in classes}
    for t, p in zip(y_true, y_pred):
        cm.setdefault(t, {q: 0 for q in labels})
        cm[t][p] = cm[t].get(p, 0) + 1
    return cm


def class_report(y_true: Sequence[str], y_pred: Sequence[str], classes: Sequence[str]) -> dict[str, Any]:
    rep: dict[str, Any] = {}
    for c in classes:
        tp = sum(1 for t, p in zip(y_true, y_pred) if t == c and p == c)
        fp = sum(1 for t, p in zip(y_true, y_pred) if t != c and p == c)
        fn = sum(1 for t, p in zip(y_true, y_pred) if t == c and p != c)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        rep[c] = {"precision": prec, "recall": rec, "f1": f1, "support": tp + fn}
    n = len(y_true)
    acc = sum(1 for t, p in zip(y_true, y_pred) if t == p) / n if n else 0.0
    rep["_accuracy"] = acc
    rep["_macro_f1"] = sum(rep[c]["f1"] for c in classes) / len(classes) if classes else 0.0
    return rep


def weighted_accuracy(root: Node, ds: Dataset, idx: Sequence[int]) -> float:
    tot = sum(ds.w[i] for i in idx)
    ok = sum(ds.w[i] for i in idx if find_leaf(root, ds.X[i])[0].prediction == ds.y[i])
    return ok / tot if tot else 0.0


@dataclass
class AlphaChoice:
    alpha: float
    leaves: int
    table: list[dict[str, float]] = field(default_factory=list)  # alpha, mean accuracy, se, leaves

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _effective_folds(ds: Dataset, folds: int) -> int:
    if folds < 2:
        raise ValueError(f"folds must be >= 2, got {folds!r}")
    if len(ds) < 2:
        raise ValueError(f"need at least 2 rows for cross-validation, got {len(ds)}")
    classes = set(ds.y)
    k = min(folds, len(ds))
    if len(classes) > 1:
        k = min(k, min(ds.y.count(c) for c in classes))
    return max(2, min(k, len(ds)))


def select_alpha(ds: Dataset, params: TreeParams, *, folds: int = 5, seed: int = 0, one_se: bool = True,
                 full_tree: Node | None = None) -> AlphaChoice:
    """Breiman's CV procedure: candidate alphas are geometric means of the full-data path."""
    k = _effective_folds(ds, folds)
    full = full_tree or fit_tree(ds, params)
    path = pruning_path(full)
    if len(path) == 1:
        cands = [0.0]
    else:
        alphas = [a for a, _ in path]
        cands = [0.0] + [math.sqrt(alphas[i] * alphas[i + 1]) for i in range(1, len(alphas) - 1)] + [alphas[-1] * 1.01 + 1e-12]
        cands = sorted(set(cands))
    fold_idx = stratified_kfold(ds.y, k, seed)
    scores: dict[float, list[float]] = {a: [] for a in cands}
    for f in range(k):
        test = fold_idx[f]
        train = [i for g in range(k) if g != f for i in fold_idx[g]]
        tree = fit_tree(ds, params, train)
        cur = tree
        for a in cands:
            if a > 0:
                cur = prune(cur, a)
            scores[a].append(weighted_accuracy(cur, ds, test))
    table = []
    for a in cands:
        xs = scores[a]
        m = sum(xs) / len(xs)
        se = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1) / len(xs)) if len(xs) > 1 else 0.0
        leaves = next((n for al, n in reversed(path) if al <= a + 1e-15), path[0][1])
        table.append({"alpha": a, "accuracy": m, "se": se, "leaves": leaves})
    best = max(table, key=lambda r: (r["accuracy"], r["alpha"]))
    chosen = best
    if one_se:
        ok = [r for r in table if r["accuracy"] >= best["accuracy"] - best["se"]]
        chosen = max(ok, key=lambda r: r["alpha"])
    return AlphaChoice(alpha=chosen["alpha"], leaves=int(chosen["leaves"]), table=table)


@dataclass
class CVResult:
    folds: int
    accuracy: float
    fold_accuracies: list[float]
    predictions: list[str]
    confidences: list[float]
    confusion: dict[str, dict[str, int]]
    report: dict[str, Any]
    curve: list[CurvePoint]

    def to_dict(self, include_rows: bool = False) -> dict[str, Any]:
        d = {"folds": self.folds, "accuracy": self.accuracy, "fold_accuracies": self.fold_accuracies,
             "confusion": self.confusion, "report": self.report, "curve": [p.to_dict() for p in self.curve]}
        if include_rows:
            d["predictions"], d["confidences"] = self.predictions, self.confidences
        return d


def cross_validate(ds: Dataset, params: TreeParams, *, folds: int = 5, seed: int = 0, alpha: float = 0.0,
                   level: float = 0.95) -> CVResult:
    """Out-of-fold predictions and confidences with a fixed pruning alpha."""
    k = _effective_folds(ds, folds)
    classes = ds.classes
    fold_idx = stratified_kfold(ds.y, k, seed)
    preds: list[str] = [""] * len(ds)
    confs: list[float] = [0.0] * len(ds)
    accs = []
    for f in range(k):
        test = fold_idx[f]
        train = [i for g in range(k) if g != f for i in fold_idx[g]]
        tree = prune(fit_tree(ds, params, train), alpha) if alpha > 0 else fit_tree(ds, params, train)
        for i in test:
            leaf, _ = find_leaf(tree, ds.X[i])
            preds[i] = leaf.prediction
            confs[i] = round(leaf_confidence(leaf.raw_counts, leaf.prediction, level), 6)
        accs.append(sum(1 for i in test if preds[i] == ds.y[i]) / len(test) if test else 0.0)
    correct = [p == t for p, t in zip(preds, ds.y)]
    return CVResult(folds=k, accuracy=sum(correct) / len(correct), fold_accuracies=accs, predictions=preds,
                    confidences=confs, confusion=confusion_matrix(ds.y, preds, classes),
                    report=class_report(ds.y, preds, classes), curve=coverage_curve(confs, correct))


def permutation_importance(predict_fn: Callable[[dict[str, Any]], str], X: Sequence[dict[str, Any]],
                           y: Sequence[str], features: Sequence[str], *, repeats: int = 3,
                           seed: int = 0) -> dict[str, float]:
    """Mean accuracy drop when one feature's values are shuffled across rows."""
    if not X:
        return {}
    base = sum(1 for x, t in zip(X, y) if predict_fn(x) == t) / len(X)
    rng = random.Random(seed)
    out: dict[str, float] = {}
    for f in features:
        drops = []
        col = [x.get(f) for x in X]
        for _ in range(repeats):
            shuffled = col[:]
            rng.shuffle(shuffled)
            acc = sum(1 for x, v, t in zip(X, shuffled, y) if predict_fn({**x, f: v}) == t) / len(X)
            drops.append(base - acc)
        out[f] = sum(drops) / len(drops)
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def leaf_probabilities(leaf: Node, classes: Sequence[str]) -> dict[str, float]:
    return laplace({c: float(leaf.raw_counts.get(c, 0)) for c in classes}, classes)
