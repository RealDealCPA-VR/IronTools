"""Verification engine: evaluate the check tree, aggregate evidence, decide a verdict."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .checks import CheckResult, Context, Judge, run_check, validate_objective
from .spec import Check, Group, Node, Objective, load_objective, parse_objective

ACHIEVED = "ACHIEVED"
NOT_ACHIEVED = "NOT_ACHIEVED"
PARTIAL = "PARTIAL"
INCONCLUSIVE = "INCONCLUSIVE"
VERDICTS = (ACHIEVED, NOT_ACHIEVED, PARTIAL, INCONCLUSIVE)
EXIT_CODES = {ACHIEVED: 0, NOT_ACHIEVED: 1, PARTIAL: 2, INCONCLUSIVE: 3}


@dataclass
class NodeResult:
    kind: str  # check | all | any | not
    status: str  # pass | fail | unknown
    score: float | None
    weight: float
    id: str = ""
    children: list["NodeResult"] = field(default_factory=list)
    check: CheckResult | None = None
    critical: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind, "status": self.status,
                             "score": None if self.score is None else round(self.score, 4), "weight": self.weight}
        if self.id:
            d["id"] = self.id
        if self.critical:
            d["critical"] = True
        if self.children:
            d["children"] = [c.to_dict() for c in self.children]
        return d


@dataclass
class VerificationResult:
    objective: str
    verdict: str
    confidence: float
    score: float
    coverage: float
    checks: list[CheckResult]
    tree: NodeResult
    root: str
    started_at: str
    duration_ms: float
    reasons: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.verdict]

    @property
    def counts(self) -> dict[str, int]:
        out = {"pass": 0, "fail": 0, "error": 0, "skipped": 0}
        for c in self.checks:
            out[c.status] = out.get(c.status, 0) + 1
        return out

    def failed(self) -> list[CheckResult]:
        return [c for c in self.checks if c.status == "fail"]

    def to_dict(self) -> dict[str, Any]:
        return {"objective": self.objective, "verdict": self.verdict, "confidence": self.confidence,
                "score": self.score, "coverage": self.coverage, "counts": self.counts, "reasons": self.reasons,
                "root": self.root, "started_at": self.started_at, "duration_ms": round(self.duration_ms, 1),
                "checks": [c.to_dict() for c in self.checks], "tree": self.tree.to_dict()}


def _evaluate(node: Node, ctx: Context, results: list[CheckResult]) -> NodeResult:
    if isinstance(node, Check):
        r = run_check(node, ctx)
        results.append(r)
        status = {"pass": "pass", "fail": "fail"}.get(r.status, "unknown")
        score = 1.0 if status == "pass" else 0.0 if status == "fail" else None
        return NodeResult("check", status, score, node.weight, node.id, check=r, critical=node.critical)
    assert isinstance(node, Group)
    kids = [_evaluate(c, ctx, results) for c in node.children]
    known = [k for k in kids if k.score is not None]
    if node.mode == "all":
        if any(k.status == "fail" for k in kids):
            status = "fail"
        elif all(k.status == "pass" for k in kids):
            status = "pass"
        else:
            status = "unknown"
        wsum = sum(k.weight for k in known)
        if wsum:
            score = sum(k.score * k.weight for k in known) / wsum  # type: ignore[operator]
        elif known:
            score = sum(k.score for k in known) / len(known)  # type: ignore[misc]
        else:
            score = None
    elif node.mode == "any":
        if any(k.status == "pass" for k in kids):
            status = "pass"
        elif all(k.status == "fail" for k in kids):
            status = "fail"
        else:
            status = "unknown"
        score = max((k.score for k in known), default=None)  # type: ignore[type-var]
    else:  # not
        k = kids[0]
        status = {"pass": "fail", "fail": "pass"}.get(k.status, "unknown")
        score = None if k.score is None else 1.0 - k.score
    return NodeResult(node.mode, status, score, node.weight, node.id, kids, critical=node.critical)


def _effective_weights(nr: NodeResult, factor: float = 1.0) -> list[tuple[CheckResult, float]]:
    if nr.check is not None:
        return [(nr.check, factor * nr.weight)]
    total = sum(c.weight for c in nr.children) or 1.0
    out: list[tuple[CheckResult, float]] = []
    for c in nr.children:
        out.extend(_effective_weights(c, factor * nr.weight * (c.weight / total) / (c.weight or 1.0)))
    return out


def _critical_failures(nr: NodeResult, negated: bool = False) -> list[str]:
    out: list[str] = []
    failed = (nr.status == "pass") if negated else (nr.status == "fail")
    if nr.critical and failed:
        out.append(nr.id or nr.kind)
    # A passing `any` (or failing `any` when negated) satisfied its disjunction, so failing alternatives did not cause failure.
    if nr.kind == "any" and not failed:
        return out
    for c in nr.children:
        out.extend(_critical_failures(c, negated ^ (nr.kind == "not")))
    return out


def _failing_leaves(nr: NodeResult, negated: bool = False) -> list[tuple[str, CheckResult]]:
    """Collect leaf checks responsible for failure, honoring `not` and skipping satisfied `any` branches."""
    failed = (nr.status == "pass") if negated else (nr.status == "fail")
    if not failed:
        return []
    if nr.check is not None:
        label = f"not({nr.check.id})" if negated else nr.check.id
        return [(label, nr.check)]
    out: list[tuple[str, CheckResult]] = []
    for c in nr.children:
        out.extend(_failing_leaves(c, negated ^ (nr.kind == "not")))
    return out


def decide(tree: NodeResult, results: list[CheckResult], partial_threshold: float) -> tuple[str, float, float, float, list[str]]:
    """Return (verdict, confidence, score, coverage, reasons)."""
    weighted = _effective_weights(tree)
    total_w = sum(w for _, w in weighted)
    if total_w == 0 and weighted:
        weighted = [(r, 1.0) for r, _ in weighted]
        total_w = float(len(weighted))
    total_w = total_w or 1.0
    known_w = sum(w for r, w in weighted if r.known)
    coverage = known_w / total_w
    quality = (sum(w * r.reliability * r.confidence for r, w in weighted if r.known) / known_w) if known_w else 0.0
    score = tree.score if tree.score is not None else 0.0
    reasons: list[str] = []
    criticals = _critical_failures(tree)
    unknown = [r for r in results if not r.known]
    if unknown:
        reasons.append(f"{len(unknown)} check(s) could not be evaluated: " + ", ".join(r.id for r in unknown[:5]))
    if tree.status == "pass":
        verdict = ACHIEVED
        confidence = quality * coverage
        reasons.insert(0, "all required checks passed")
    elif tree.status == "fail":
        failing = _failing_leaves(tree)
        failed = [label for label, _ in failing] or [r.id for r in results if r.status == "fail"]
        if criticals:
            verdict = NOT_ACHIEVED
            reasons.insert(0, f"critical check(s) failed: {', '.join(criticals)}")
        elif score >= partial_threshold and score > 0:
            verdict = PARTIAL
            reasons.insert(0, f"score {score:.2f} >= partial threshold {partial_threshold}; failed: {', '.join(failed[:5])}")
        else:
            verdict = NOT_ACHIEVED
            reasons.insert(0, f"failed: {', '.join(failed[:5])}")
        # a failure observed by a reliable check is strong evidence even if other checks errored
        decisive = [r for _, r in failing] or [r for r in results if r.status == "fail"]
        strength = max((r.reliability * r.confidence for r in decisive), default=quality)
        confidence = (strength * 0.6 + quality * 0.4) * (0.5 + 0.5 * coverage)
        if verdict == PARTIAL:
            confidence = quality * coverage
    else:
        verdict = INCONCLUSIVE
        confidence = quality * coverage * 0.5
        reasons.insert(0, "evidence is insufficient to decide (errors or skipped checks)")
    return verdict, round(confidence, 3), round(score, 4), round(coverage, 4), reasons


def verify(objective: Objective | str | Path | dict[str, Any], *, root: str | Path | None = None,
           allow_python: bool = False, judge: Judge | None = None, timeout: float = 60.0) -> VerificationResult:
    """Run every check of an objective and return the verdict with evidence."""
    if isinstance(objective, (str, Path)):
        obj = load_objective(objective, root=root)
    elif isinstance(objective, dict):
        obj = parse_objective(objective, root=root)
    else:
        obj = objective
        if root is not None:
            obj.root = Path(root).resolve()
    validate_objective(obj)
    ctx = Context(objective=obj, allow_python=allow_python, judge=judge, default_timeout=timeout)
    started = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    t0 = time.perf_counter()
    results: list[CheckResult] = []
    tree = _evaluate(obj.checks, ctx, results)
    verdict, confidence, score, coverage, reasons = decide(tree, results, obj.partial_threshold)
    return VerificationResult(objective=obj.objective, verdict=verdict, confidence=confidence, score=score,
                              coverage=coverage, checks=results, tree=tree, root=str(obj.root), started_at=started,
                              duration_ms=(time.perf_counter() - t0) * 1000, reasons=reasons)
