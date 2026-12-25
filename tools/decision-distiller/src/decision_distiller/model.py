"""DecisionModel: schema + pruned tree + confidence threshold, with train/predict/explain/save/load."""
from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .confidence import ESCALATE, coverage_curve, laplace, leaf_confidence, recommend_threshold
from .data import Dataset, Schema
from .drift import profile_feature
from .evaluate import cross_validate, features_of, fit_tree, permutation_importance, select_alpha
from .tree import Node, TreeParams, find_leaf, impurity_importance, prune, tree_stats


def fmt_value(v: Any) -> str:
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e15:
            return f"{int(v)}"
        return f"{v:.4g}" if abs(v) < 1e4 else f"{v:.2f}"
    return str(v)


def fmt_condition(feature: str, op: str, value: Any) -> str:
    if op == "in":
        vals = list(value)
        if len(vals) == 1:
            return f"{feature} = {vals[0]}"
        return f"{feature} in {{{', '.join(vals)}}}"
    return f"{feature} {op} {fmt_value(value)}"


@dataclass
class Prediction:
    decision: str  # final decision after the threshold policy (may be ESCALATE_TO_HUMAN)
    suggested: str  # the tree's decision before the threshold policy
    confidence: float
    threshold: float
    probabilities: dict[str, float]
    path: list[str]
    leaf_id: int
    leaf_n: int
    leaf_counts: dict[str, int]
    escalated: bool
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DecisionModel:
    def __init__(self, schema: Schema, root: Node, *, classes: list[str], threshold: float = 0.0,
                 params: TreeParams | None = None, alpha: float = 0.0, level: float = 0.95,
                 metrics: dict[str, Any] | None = None, meta: dict[str, Any] | None = None) -> None:
        self.schema = schema
        self.root = root
        self.classes = classes
        self.threshold = threshold
        self.params = params or TreeParams()
        self.alpha = alpha
        self.level = level
        self.metrics = metrics or {}
        self.meta = meta or {}
        self.reference: dict[str, Any] = {}

    # ------------------------------------------------------------------ training
    @classmethod
    def train(cls, ds: Dataset, params: TreeParams | None = None, *, prune_mode: str | float = "cv", folds: int = 5,
              seed: int = 0, target_accuracy: float | None = 0.95, threshold: float | None = None,
              one_se: bool = True, level: float = 0.95, permutation_repeats: int = 3) -> "DecisionModel":
        if len(ds) < 4:
            raise ValueError(f"need at least 4 labelled rows, got {len(ds)}")
        if folds < 2:
            raise ValueError(f"folds must be >= 2, got {folds!r}")
        if threshold is not None and not math.isfinite(float(threshold)):
            raise ValueError(f"threshold must be finite, got {threshold!r}")
        params = params or TreeParams()
        start = time.perf_counter()
        full = fit_tree(ds, params)
        alpha_info: dict[str, Any] | None = None
        if prune_mode == "cv":
            choice = select_alpha(ds, params, folds=folds, seed=seed, one_se=one_se, full_tree=full)
            alpha = choice.alpha
            alpha_info = choice.to_dict()
        elif prune_mode in ("none", None, 0, 0.0):
            alpha = 0.0
        else:
            alpha = float(prune_mode)
            if not math.isfinite(alpha) or alpha < 0:
                raise ValueError(f"prune alpha must be finite and >= 0, got {prune_mode!r}")
        root = prune(full, alpha) if alpha > 0 else full
        cv = cross_validate(ds, params, folds=folds, seed=seed, alpha=alpha, level=level)
        target_met = None
        effective_target = None if threshold is not None else target_accuracy
        if threshold is None:
            if target_accuracy is not None:
                rec = recommend_threshold(cv.curve, target_accuracy)
                target_met = rec is not None
                if rec is None:  # unreachable: the most accurate slice that still automates >= 10% of cases
                    pts = [p for p in cv.curve if p.accuracy is not None and p.coverage >= 0.10] or \
                          [p for p in cv.curve if p.accuracy is not None]
                    rec = max(pts, key=lambda p: (p.accuracy, p.coverage, -p.threshold))
                threshold = rec.threshold
            else:
                threshold = 0.0
        correct = [p == t for p, t in zip(cv.predictions, ds.y)]
        at = coverage_curve(cv.confidences, correct, thresholds=[float(threshold)])[0]
        model = cls(ds.schema, root, classes=ds.classes, threshold=float(threshold), params=params, alpha=alpha,
                    level=level)
        feats = [f.name for f in ds.schema.features]
        perm = permutation_importance(lambda x: find_leaf(root, x)[0].prediction, ds.X, ds.y, feats,
                                      repeats=permutation_repeats, seed=seed)
        model.metrics = {
            "rows": len(ds), "dropped_unlabelled": ds.dropped, "classes": {c: ds.y.count(c) for c in ds.classes},
            "cv": cv.to_dict(), "alpha_selection": alpha_info, "tree": tree_stats(root), "full_tree": tree_stats(full),
            "threshold": {"value": float(threshold), "target_accuracy": effective_target, "target_met": target_met,
                          "coverage": at.coverage, "automated_accuracy": at.accuracy},
            "importance": {"impurity": impurity_importance(root), "permutation": perm},
            "train_seconds": round(time.perf_counter() - start, 3),
        }
        model.reference = {"features": {f.name: profile_feature([x.get(f.name) for x in ds.X], f.kind)
                                        for f in ds.schema.features},
                           "decisions": {c: ds.y.count(c) / len(ds) for c in ds.classes}}
        model.meta = {"trained_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "seed": seed, "folds": folds,
                      "tool_version": __version__}
        return model

    # ------------------------------------------------------------------ prediction
    def predict_encoded(self, x: dict[str, Any], threshold: float | None = None) -> Prediction:
        t = self.threshold if threshold is None else threshold
        leaf, path = find_leaf(self.root, x)
        suggested = leaf.prediction
        conf = round(leaf_confidence(leaf.raw_counts, suggested, self.level), 6)
        notes = []
        steps = []
        for f, op, val, unseen in path:
            cond = fmt_condition(f, op, val)
            if unseen:
                got = x.get(f)
                notes.append(f"{f} is {'missing' if got is None else f'unseen value {got!r}'}; followed the default branch")
                cond += " (by default)"
            steps.append(cond)
        escalated = conf < t
        return Prediction(decision=ESCALATE if escalated else suggested, suggested=suggested, confidence=conf,
                          threshold=t, probabilities=laplace({c: float(leaf.raw_counts.get(c, 0)) for c in self.classes},
                                                             self.classes),
                          path=steps, leaf_id=leaf.id, leaf_n=leaf.n, leaf_counts=dict(leaf.raw_counts),
                          escalated=escalated, notes=notes)

    def predict(self, record: dict[str, Any], threshold: float | None = None) -> Prediction:
        return self.predict_encoded(self.schema.encode(record), threshold)

    def predict_many(self, records: Sequence[dict[str, Any]], threshold: float | None = None) -> list[Prediction]:
        return [self.predict(r, threshold) for r in records]

    def explain(self, record: dict[str, Any], threshold: float | None = None) -> str:
        p = self.predict(record, threshold)
        lines = [f"Decision: {p.decision}"]
        if p.escalated:
            lines.append(f"  (tree suggests {p.suggested}, but confidence {p.confidence:.3f} < threshold {p.threshold:.3f})")
        lines.append(f"Confidence: {p.confidence:.3f} (Wilson {self.level:.0%} lower bound; leaf saw "
                     + ", ".join(f"{c}={n}" for c, n in sorted(p.leaf_counts.items()) if n) + f", n={p.leaf_n})")
        lines.append("Because:")
        lines += [f"  - {s}" for s in p.path] or ["  - (no conditions: root leaf)"]
        for n in p.notes:
            lines.append(f"Note: {n}")
        probs = ", ".join(f"{c} {v:.2f}" for c, v in sorted(p.probabilities.items(), key=lambda kv: -kv[1]))
        lines.append(f"Smoothed probabilities: {probs}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        return {"version": 1, "tool": "irontools-decision-distiller", "label": self.schema.label, "classes": self.classes,
                "threshold": self.threshold, "confidence_level": self.level, "alpha": self.alpha,
                "params": self.params.to_dict(), "schema": self.schema.to_dict(), "tree": self.root.to_dict(),
                "metrics": self.metrics, "meta": self.meta, "reference": self.reference}

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "DecisionModel":
        params = TreeParams(**{k: v for k, v in d.get("params", {}).items() if k in TreeParams.__dataclass_fields__})
        model = cls(Schema.from_dict(d["schema"]), Node.from_dict(d["tree"]), classes=d["classes"],
                    threshold=d.get("threshold", 0.0), params=params, alpha=d.get("alpha", 0.0),
                    level=d.get("confidence_level", 0.95), metrics=d.get("metrics", {}), meta=d.get("meta", {}))
        model.reference = d.get("reference", {})
        return model

    @classmethod
    def load(cls, path: str | Path) -> "DecisionModel":
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"model file not found: {p}")
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not all(k in data for k in ("tree", "schema", "classes")):
            raise ValueError(f"{p} is not a decision-distiller model")
        return cls.from_dict(data)

    @property
    def feature_names(self) -> list[str]:
        return [f.name for f in self.schema.features]

    def features(self) -> list[tuple[str, str]]:
        return [(f.name, f.kind) for f in self.schema.features]


__all__ = ["DecisionModel", "Prediction", "fmt_condition", "fmt_value", "features_of"]
