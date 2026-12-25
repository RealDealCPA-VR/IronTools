"""CART decision trees implemented from scratch.

- Criteria: ``gini`` or ``entropy`` on *weighted* class counts (sample weight x class weight).
- Numeric features: binary threshold splits ``x <= t`` (midpoints between distinct values).
- Categorical features: subset splits ``x in {a, b}``. For two classes the categories are
  ordered by class-1 proportion and only prefixes are scanned (optimal, Breiman et al.);
  with more classes all subsets are enumerated when there are at most 12 categories, else a
  greedy ordering is scanned.
- Missing values: the best split is searched on rows where the feature is present; rows
  with a missing value go to the child that gives the purer split (ties: the heavier child),
  and at prediction time missing values and unseen categories follow that same branch.
- Cost-complexity pruning: ``R(t) = W_t * impurity(t) / W_root``; the weakest-link sequence
  of alphas is produced by :func:`pruning_path` and :func:`prune` collapses a copy.
"""
from __future__ import annotations

import copy
import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Iterator, Sequence


def gini(counts: dict[str, float]) -> float:
    vals = [c for c in counts.values() if c > 0]
    total = sum(vals)
    if total <= 0:
        return 0.0
    return max(0.0, 1.0 - sum((c / total) ** 2 for c in vals))


def entropy(counts: dict[str, float]) -> float:
    vals = [c for c in counts.values() if c > 0]
    total = sum(vals)
    if total <= 0:
        return 0.0
    return max(0.0, -sum((c / total) * math.log2(c / total) for c in vals))


CRITERIA = {"gini": gini, "entropy": entropy}


@dataclass
class Node:
    id: int
    depth: int
    counts: dict[str, float]  # weighted class counts
    raw_counts: dict[str, int]  # unweighted class counts
    impurity: float
    feature: str | None = None
    kind: str | None = None  # numeric | categorical
    threshold: float | None = None  # numeric: go left when value <= threshold
    left_values: list[str] | None = None  # categorical: go left when value in this set
    right_values: list[str] | None = None
    missing_left: bool = True
    gain: float = 0.0
    left: "Node | None" = None
    right: "Node | None" = None

    @property
    def is_leaf(self) -> bool:
        return self.left is None

    @property
    def n(self) -> int:
        return sum(self.raw_counts.values())

    @property
    def weight(self) -> float:
        return sum(self.counts.values())

    @property
    def prediction(self) -> str:
        return max(sorted(self.counts), key=lambda c: self.counts[c])

    def goes_left(self, value: Any) -> bool:
        if value is None:
            return self.missing_left
        if self.kind == "numeric":
            if isinstance(value, bool):
                return self.missing_left
            try:
                fv = float(value)
            except (TypeError, ValueError):
                return self.missing_left
            if not math.isfinite(fv):
                return self.missing_left
            return fv <= float(self.threshold)  # type: ignore[arg-type]
        v = str(value)
        if v in (self.left_values or []):
            return True
        if v in (self.right_values or []):
            return False
        return self.missing_left  # unseen category

    def condition(self, left: bool) -> tuple[str, str, Any]:
        """(feature, operator, value) describing the branch."""
        if self.kind == "numeric":
            return (self.feature or "", "<=" if left else ">", self.threshold)
        vals = self.left_values if left else self.right_values
        return (self.feature or "", "in", list(vals or []))

    def leaves(self) -> Iterator["Node"]:
        if self.is_leaf:
            yield self
        else:
            yield from self.left.leaves()  # type: ignore[union-attr]
            yield from self.right.leaves()  # type: ignore[union-attr]

    def nodes(self) -> Iterator["Node"]:
        yield self
        if not self.is_leaf:
            yield from self.left.nodes()  # type: ignore[union-attr]
            yield from self.right.nodes()  # type: ignore[union-attr]

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "depth": self.depth, "counts": self.counts, "raw_counts": self.raw_counts,
                             "impurity": self.impurity, "prediction": self.prediction, "n": self.n}
        if not self.is_leaf:
            d.update(feature=self.feature, kind=self.kind, threshold=self.threshold, left_values=self.left_values,
                     right_values=self.right_values, missing_left=self.missing_left, gain=self.gain,
                     left=self.left.to_dict(), right=self.right.to_dict())  # type: ignore[union-attr]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Node":
        node = cls(id=d["id"], depth=d["depth"], counts={k: float(v) for k, v in d["counts"].items()},
                   raw_counts={k: int(v) for k, v in d["raw_counts"].items()}, impurity=d["impurity"])
        if "left" in d:
            node.feature, node.kind, node.threshold = d["feature"], d["kind"], d.get("threshold")
            node.left_values, node.right_values = d.get("left_values"), d.get("right_values")
            node.missing_left, node.gain = d.get("missing_left", True), d.get("gain", 0.0)
            node.left, node.right = cls.from_dict(d["left"]), cls.from_dict(d["right"])
        return node


@dataclass
class TreeParams:
    criterion: str = "gini"
    max_depth: int = 8
    min_samples_split: int = 10
    min_samples_leaf: int = 5
    min_impurity_decrease: float = 0.0
    class_weight: str | dict[str, float] | None = None  # None | "balanced" | {class: weight}
    max_categories_exhaustive: int = 12

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}  # type: ignore[attr-defined]


@dataclass
class _Split:
    feature: str
    kind: str
    gain: float
    threshold: float | None = None
    left_values: list[str] = field(default_factory=list)
    right_values: list[str] = field(default_factory=list)
    missing_left: bool = True


def class_weights(y: Sequence[str], w: Sequence[float], spec: str | dict[str, float] | None) -> dict[str, float]:
    classes = sorted(set(y))
    if spec is None:
        return {c: 1.0 for c in classes}
    if spec == "balanced":
        totals: dict[str, float] = {c: 0.0 for c in classes}
        for yi, wi in zip(y, w):
            totals[yi] += wi
        n = sum(totals.values())
        return {c: (n / (len(classes) * totals[c]) if totals[c] > 0 else 1.0) for c in classes}
    if isinstance(spec, dict):
        out: dict[str, float] = {}
        for c in classes:
            val = float(spec.get(c, 1.0))
            if not math.isfinite(val) or val < 0:
                raise ValueError(f"class weight for {c!r} must be finite and non-negative, got {val!r}")
            out[c] = val
        return out
    raise ValueError(f"class_weight must be None, 'balanced' or a dict, not {spec!r}")


class CART:
    """Grow a classification tree on encoded rows ``X`` (dicts), labels ``y`` and weights ``w``."""

    def __init__(self, features: list[tuple[str, str]], params: TreeParams | None = None) -> None:
        self.features = features  # [(name, kind)]
        self.params = params or TreeParams()
        if self.params.criterion not in CRITERIA:
            raise ValueError(f"criterion must be gini or entropy, not {self.params.criterion!r}")
        if self.params.max_depth < 0:
            raise ValueError(f"max_depth must be >= 0, got {self.params.max_depth!r}")
        if self.params.min_samples_split < 2:
            raise ValueError(f"min_samples_split must be >= 2, got {self.params.min_samples_split!r}")
        if self.params.min_samples_leaf < 1:
            raise ValueError(f"min_samples_leaf must be >= 1, got {self.params.min_samples_leaf!r}")
        if self.params.min_impurity_decrease < 0 or not math.isfinite(self.params.min_impurity_decrease):
            raise ValueError(f"min_impurity_decrease must be finite and >= 0, got {self.params.min_impurity_decrease!r}")
        if self.params.max_categories_exhaustive < 2:
            raise ValueError(f"max_categories_exhaustive must be >= 2, got {self.params.max_categories_exhaustive!r}")
        self.impurity = CRITERIA[self.params.criterion]
        self._next_id = 0
        self.cw: dict[str, float] = {}
        self._w_root = 1.0

    def fit(self, X: Sequence[dict[str, Any]], y: Sequence[str], w: Sequence[float] | None = None) -> Node:
        if not y:
            raise ValueError("cannot fit a tree on zero rows")
        if len(X) != len(y):
            raise ValueError(f"X and y length mismatch: {len(X)} vs {len(y)}")
        w = list(w) if w is not None else [1.0] * len(y)
        if len(w) != len(y):
            raise ValueError(f"w and y length mismatch: {len(w)} vs {len(y)}")
        if any(not math.isfinite(wi) or wi < 0 for wi in w):
            raise ValueError("sample weights must be finite and non-negative")
        self.cw = class_weights(y, w, self.params.class_weight)
        self.classes = sorted(set(y))
        self._X, self._y = X, y
        self._sw = [wi * self.cw[yi] for wi, yi in zip(w, y)]
        self._w_root = sum(self._sw)
        if self._w_root <= 0:
            raise ValueError("total sample weight must be positive")
        self._next_id = 0
        return self._grow(list(range(len(y))), 0)

    # ------------------------------------------------------------------ helpers
    def _counts(self, idx: Sequence[int]) -> tuple[dict[str, float], dict[str, int]]:
        c = {k: 0.0 for k in self.classes}
        r = {k: 0 for k in self.classes}
        for i in idx:
            c[self._y[i]] += self._sw[i]
            r[self._y[i]] += 1
        return c, r

    def _grow(self, idx: list[int], depth: int) -> Node:
        counts, raw = self._counts(idx)
        node = Node(id=self._next_id, depth=depth, counts=counts, raw_counts=raw, impurity=self.impurity(counts))
        self._next_id += 1
        p = self.params
        if depth >= p.max_depth or len(idx) < p.min_samples_split or node.impurity <= 1e-12:
            return node
        best: _Split | None = None
        w_parent = node.weight
        tol = 1e-12 * w_parent
        for name, kind in self.features:
            split = self._best_split(idx, name, kind, counts, node.impurity)
            if split and (best is None or split.gain > best.gain + tol):
                best = split
        if best is None or best.gain / self._w_root <= p.min_impurity_decrease + 1e-12:
            return node
        left, right = [], []
        for i in idx:
            v = self._X[i].get(best.feature)
            if v is None:
                (left if best.missing_left else right).append(i)
            elif best.kind == "numeric":
                (left if v <= best.threshold else right).append(i)  # type: ignore[operator]
            else:
                (left if str(v) in best.left_values else right).append(i)
        if len(left) < p.min_samples_leaf or len(right) < p.min_samples_leaf:
            return node
        node.feature, node.kind, node.threshold = best.feature, best.kind, best.threshold
        node.left_values = best.left_values if best.kind == "categorical" else None
        node.right_values = best.right_values if best.kind == "categorical" else None
        node.missing_left, node.gain = best.missing_left, best.gain
        node.left = self._grow(left, depth + 1)
        node.right = self._grow(right, depth + 1)
        return node

    def _score(self, lc: dict[str, float], rc: dict[str, float]) -> float:
        wl, wr = sum(lc.values()), sum(rc.values())
        return wl * self.impurity(lc) + wr * self.impurity(rc)

    def _finalize(self, split: _Split, idx: list[int], parent: dict[str, float], parent_imp: float,
                  lc: dict[str, float], rc: dict[str, float], n_left: int, n_right: int) -> _Split | None:
        """Send rows with a missing value to whichever side gives the purer split (ties: the heavier
        side) and compute the gain over all rows, missing ones included."""
        miss = [i for i in idx if self._X[i].get(split.feature) is None]
        heavier_left = sum(lc.values()) >= sum(rc.values())
        if not miss:
            split.missing_left = heavier_left
            split.gain = sum(parent.values()) * parent_imp - self._score(lc, rc)
            return split
        mc = {k: 0.0 for k in self.classes}
        for i in miss:
            mc[self._y[i]] += self._sw[i]
        options = []
        for to_left in (heavier_left, not heavier_left):
            nl = n_left + (len(miss) if to_left else 0)
            nr = n_right + (0 if to_left else len(miss))
            if nl < self.params.min_samples_leaf or nr < self.params.min_samples_leaf:
                continue
            l2 = {k: lc[k] + (mc[k] if to_left else 0.0) for k in self.classes}
            r2 = {k: rc[k] + (0.0 if to_left else mc[k]) for k in self.classes}
            options.append((self._score(l2, r2), to_left))
        if not options:
            return None
        best_score = min(o[0] for o in options)
        w_parent = sum(parent.values())
        split.missing_left = next(t for s, t in options if s <= best_score + 1e-12 * w_parent)
        split.gain = w_parent * parent_imp - best_score
        return split

    def _best_split(self, idx: list[int], name: str, kind: str, parent: dict[str, float],
                    parent_imp: float) -> _Split | None:
        present = [i for i in idx if self._X[i].get(name) is not None]
        if len(present) < 2 * self.params.min_samples_leaf:
            return None
        if kind == "numeric":
            return self._numeric(idx, present, name, parent, parent_imp)
        return self._categorical(idx, present, name, parent, parent_imp)

    def _numeric(self, idx: list[int], present: list[int], name: str, parent: dict[str, float],
                 parent_imp: float) -> _Split | None:
        order = sorted(present, key=lambda i: self._X[i][name])
        total, _ = self._counts(order)
        tol = 1e-12 * sum(total.values())
        left = {k: 0.0 for k in self.classes}
        right = dict(total)
        best_score, best_pos = math.inf, -1
        msl = self.params.min_samples_leaf
        n = len(order)
        for pos in range(n - 1):
            i = order[pos]
            yi = self._y[i]
            wi = self._sw[i]
            left[yi] += wi
            right[yi] = max(0.0, right[yi] - wi)
            v, nxt = self._X[i][name], self._X[order[pos + 1]][name]
            if v == nxt or pos + 1 < msl or n - pos - 1 < msl:
                continue
            s = self._score(left, right)
            if s < best_score - tol:
                best_score, best_pos = s, pos
        if best_pos < 0:
            return None
        lo, hi = self._X[order[best_pos]][name], self._X[order[best_pos + 1]][name]
        threshold = lo + (hi - lo) / 2.0
        if threshold >= hi:
            threshold = lo
        lc, _ = self._counts(order[: best_pos + 1])
        rc, _ = self._counts(order[best_pos + 1:])
        split = _Split(name, "numeric", 0.0, threshold=threshold)
        return self._finalize(split, idx, parent, parent_imp, lc, rc, best_pos + 1, n - best_pos - 1)

    def _categorical(self, idx: list[int], present: list[int], name: str, parent: dict[str, float],
                     parent_imp: float) -> _Split | None:
        per: dict[str, dict[str, float]] = {}
        nraw: dict[str, int] = {}
        for i in present:
            v = str(self._X[i][name])
            per.setdefault(v, {k: 0.0 for k in self.classes})[self._y[i]] += self._sw[i]
            nraw[v] = nraw.get(v, 0) + 1
        cats = sorted(per)
        if len(cats) < 2:
            return None
        total = {k: sum(per[c][k] for c in cats) for k in self.classes}
        msl = self.params.min_samples_leaf

        def evaluate(left_set: Sequence[str]) -> tuple[float, dict[str, float], dict[str, float], int, int]:
            lc = {k: sum(per[c][k] for c in left_set) for k in self.classes}
            rc = {k: max(0.0, total[k] - lc[k]) for k in self.classes}
            nl = sum(nraw[c] for c in left_set)
            return self._score(lc, rc), lc, rc, nl, len(present) - nl

        active = [k for k in self.classes if total[k] > 0]
        candidates: list[tuple[str, ...]] = []
        if len(active) == 2:
            pos_cls = active[1]
            ordered = sorted(cats, key=lambda c: (per[c][pos_cls] / (sum(per[c].values()) or 1), c))
            candidates = [tuple(ordered[: k]) for k in range(1, len(ordered))]
        elif len(cats) <= self.params.max_categories_exhaustive:
            rest = cats[1:]
            for r in range(0, len(rest) + 1):
                for combo in itertools.combinations(rest, r):
                    left_set = (cats[0],) + combo
                    if len(left_set) < len(cats):
                        candidates.append(left_set)
        else:
            maj = max(total, key=lambda k: total[k])
            ordered = sorted(cats, key=lambda c: (per[c][maj] / (sum(per[c].values()) or 1), c))
            candidates = [tuple(ordered[: k]) for k in range(1, len(ordered))]
        best = None
        tol = 1e-12 * sum(total.values())
        for left_set in candidates:
            s, lc, rc, nl, nr = evaluate(left_set)
            if nl < msl or nr < msl:
                continue
            if best is None or s < best[0] - tol:
                best = (s, left_set, lc, rc, nl, nr)
        if best is None:
            return None
        _, left_set, lc, rc, nl, nr = best
        left_vals = sorted(left_set)
        right_vals = sorted(c for c in cats if c not in left_set)
        split = _Split(name, "categorical", 0.0, left_values=left_vals, right_values=right_vals)
        return self._finalize(split, idx, parent, parent_imp, lc, rc, nl, nr)


# --------------------------------------------------------------------------- prediction


def find_leaf(root: Node, x: dict[str, Any]) -> tuple[Node, list[tuple[str, str, Any, bool]]]:
    """Return the leaf for *x* and the path as (feature, op, value, via_missing) tuples."""
    node = root
    path = []
    while not node.is_leaf:
        v = x.get(node.feature or "")
        left = node.goes_left(v)
        if v is None:
            unseen = True
        elif node.kind == "numeric":
            if isinstance(v, bool):
                unseen = True
            else:
                try:
                    unseen = not math.isfinite(float(v))
                except (TypeError, ValueError):
                    unseen = True
        else:
            unseen = str(v) not in (node.left_values or []) + (node.right_values or [])
        f, op, val = node.condition(left)
        path.append((f, op, val, unseen))
        node = node.left if left else node.right  # type: ignore[assignment]
    return node, path


def predict(root: Node, X: Sequence[dict[str, Any]]) -> list[str]:
    return [find_leaf(root, x)[0].prediction for x in X]


# --------------------------------------------------------------------------- pruning


def _subtree_stats(node: Node, w_root: float) -> tuple[float, int]:
    """(R(T_t), number of leaves) for the subtree rooted at node."""
    if node.is_leaf:
        return node.weight * node.impurity / w_root, 1
    rl, nl = _subtree_stats(node.left, w_root)  # type: ignore[arg-type]
    rr, nr = _subtree_stats(node.right, w_root)  # type: ignore[arg-type]
    return rl + rr, nl + nr


def _weakest_links(root: Node, w_root: float) -> tuple[float, list[Node]]:
    best = math.inf
    nodes: list[Node] = []
    for node in root.nodes():
        if node.is_leaf:
            continue
        r_t = node.weight * node.impurity / w_root
        r_tt, leaves = _subtree_stats(node, w_root)
        g = (r_t - r_tt) / (leaves - 1)
        if g < best - 1e-15:
            best, nodes = g, [node]
        elif abs(g - best) <= 1e-15:
            nodes.append(node)
    return best, nodes


def _collapse(node: Node) -> None:
    node.left = node.right = None
    node.feature = node.kind = None
    node.threshold = None
    node.left_values = node.right_values = None
    node.gain = 0.0


def pruning_path(root: Node) -> list[tuple[float, int]]:
    """Weakest-link sequence: [(alpha, leaves of the optimal subtree for alpha >= that value)]."""
    tree = copy.deepcopy(root)
    w_root = tree.weight or 1.0
    path = [(0.0, sum(1 for _ in tree.leaves()))]
    while not tree.is_leaf:
        alpha, nodes = _weakest_links(tree, w_root)
        for n in nodes:
            _collapse(n)
        path.append((max(0.0, alpha), sum(1 for _ in tree.leaves())))
    return path


def prune(root: Node, alpha: float) -> Node:
    """Copy of *root* pruned with complexity parameter *alpha*."""
    tree = copy.deepcopy(root)
    w_root = tree.weight or 1.0
    while not tree.is_leaf:
        g, nodes = _weakest_links(tree, w_root)
        if g > alpha + 1e-15:
            break
        for n in nodes:
            _collapse(n)
    return tree


def tree_stats(root: Node) -> dict[str, int]:
    leaves = list(root.leaves())
    return {"nodes": sum(1 for _ in root.nodes()), "leaves": len(leaves), "depth": max(l.depth for l in leaves)}


def impurity_importance(root: Node) -> dict[str, float]:
    """Total weighted impurity decrease per feature, normalised to sum to 1."""
    imp: dict[str, float] = {}
    for node in root.nodes():
        if not node.is_leaf and node.feature:
            imp[node.feature] = imp.get(node.feature, 0.0) + max(0.0, node.gain)
    total = sum(imp.values())
    return {k: v / total for k, v in sorted(imp.items(), key=lambda kv: -kv[1])} if total > 0 else {}
