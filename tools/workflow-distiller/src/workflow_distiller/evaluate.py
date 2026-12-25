"""Verification of candidates against every observed example, plus confidence scoring."""
from __future__ import annotations

import json
from typing import Any

from . import runtime as rt
from .runtime import NORMALIZERS, normalize  # noqa: F401 - re-exported
from .synthesizers import Candidate, SiteData

MAX_FAILURES = 3


def agrees(predicted: str | None, actual: str, mode: str = "strip") -> bool:
    return predicted is not None and normalize(predicted, mode) == normalize(actual, mode)


def support(n: int) -> float:
    """How much n agreeing examples should be trusted (1 → 0.5, 4 → 0.8, 9 → 0.9)."""
    return n / (n + 1) if n > 0 else 0.0


def evaluate(cand: Candidate, site: SiteData, mode: str = "strip") -> Candidate:
    correct = abstained = 0
    failures: list[dict[str, Any]] = []
    for prompt, slots, resp in site.examples:
        out = rt.apply(cand.spec, prompt, slots)
        if out is None:
            abstained += 1
        elif agrees(out, resp, mode):
            correct += 1
            continue
        if len(failures) < MAX_FAILURES:
            failures.append({"expected": rt_short(resp), "got": None if out is None else rt_short(out),
                             "slots": {k: rt_short(v, 60) for k, v in slots.items()}})
    n = site.n
    cand.correct = correct
    cand.abstained = abstained
    cand.accuracy = correct / n if n else 0.0
    cand.failures = failures
    generalisation = cand.loo if cand.loo is not None else 1.0
    if cand.loo is not None and cand.baseline is not None:
        # credit only what the rules add over always answering the majority label (kappa-style)
        generalisation = max(0.0, (cand.loo - cand.baseline) / (1 - cand.baseline)) if cand.baseline < 1 else 0.0
    cand.confidence = cand.accuracy * cand.prior * support(n) * generalisation
    return cand


def rt_short(text: str, n: int = 120) -> str:
    text = text.replace("\n", "\\n")
    return text if len(text) <= n else text[: n - 3] + "..."


def rank(cands: list[Candidate]) -> list[Candidate]:
    """Best first: accuracy, then confidence, then simplicity; de-duplicated by spec."""
    seen: set[str] = set()
    out = []
    for c in sorted(cands, key=lambda c: (-c.accuracy, -c.confidence, c.complexity)):
        try:
            key = json.dumps(c.spec, sort_keys=True, ensure_ascii=False)
        except TypeError:
            key = repr(sorted(c.spec.items(), key=lambda kv: kv[0]))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out
