"""Orchestration: traces → call-sites → candidates → decisions → :class:`Plan`."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from . import runtime as rt
from .evaluate import NORMALIZERS, evaluate, rank
from .pricing import Savings, Usage, load_prices, site_savings
from .synthesizers import SYNTHESIZERS, Candidate, SiteData, propose
from .templates import CallSite, Template, cluster
from .trace import LLMExample, TraceInfo, collect

PLAN_VERSION = 1
MIN_FIXED_CHARS = 8


@dataclass
class Settings:
    threshold: float = 1.0
    min_confidence: float = 0.5
    min_examples: int = 2
    normalize: str = "strip"
    synthesizers: list[str] | None = None
    max_candidates: int = 5

    def __post_init__(self) -> None:
        if not (0.0 <= self.threshold <= 1.0):
            raise ValueError(f"threshold must be between 0.0 and 1.0 (got {self.threshold})")
        if not (0.0 <= self.min_confidence <= 1.0):
            raise ValueError(f"min_confidence must be between 0.0 and 1.0 (got {self.min_confidence})")
        if self.min_examples < 1:
            raise ValueError(f"min_examples must be >= 1 (got {self.min_examples})")
        if self.normalize not in NORMALIZERS:
            raise ValueError(f"unknown normalisation {self.normalize!r}; use one of {', '.join(NORMALIZERS)}")
        if self.synthesizers is not None:
            bad = [s for s in self.synthesizers if s not in SYNTHESIZERS]
            if bad:
                raise ValueError(f"unknown synthesizer(s): {', '.join(bad)} (known: {', '.join(SYNTHESIZERS)})")

    def to_dict(self) -> dict[str, Any]:
        return {"threshold": self.threshold, "min_confidence": self.min_confidence,
                "min_examples": self.min_examples, "normalize": self.normalize,
                "synthesizers": self.synthesizers or list(SYNTHESIZERS)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Settings":
        return cls(float(d.get("threshold", 1.0)), float(d.get("min_confidence", 0.5)),
                   int(d.get("min_examples", 2)), str(d.get("normalize", "strip")), d.get("synthesizers"))


@dataclass
class SitePlan:
    id: str
    name: str
    model: str
    template: Template
    n_examples: int
    runs: list[str]
    decision: str  # "replace" | "keep"
    reason: str
    best: dict[str, Any] | None
    candidates: list[dict[str, Any]]
    savings: Savings
    samples: list[dict[str, str]] = field(default_factory=list)

    @property
    def replaced(self) -> bool:
        return self.decision == "replace"

    @property
    def spec(self) -> dict[str, Any] | None:
        return self.best["spec"] if self.best else None

    def run(self, prompt: Any) -> str | None:
        """Apply the distilled function to a raw prompt (None: not this site, or abstain)."""
        if not self.replaced or self.spec is None:
            return None
        text = rt.prompt_text(prompt)
        slots = self.template.match(text)
        return None if slots is None else rt.apply(self.spec, text, slots)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "model": self.model, "template": self.template.to_dict(),
                "slots": self.template.slots, "n_examples": self.n_examples, "runs": self.runs,
                "decision": self.decision, "reason": self.reason, "best": self.best,
                "candidates": self.candidates, "savings": self.savings.to_dict(), "samples": self.samples}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SitePlan":
        return cls(d["id"], d["name"], d.get("model", "unknown"), Template.from_dict(d["template"]),
                   int(d.get("n_examples", 0)), list(d.get("runs", [])), d["decision"], d.get("reason", ""),
                   d.get("best"), list(d.get("candidates", [])), Savings.from_dict(d.get("savings", {})),
                   list(d.get("samples", [])))


@dataclass
class Plan:
    settings: Settings
    prices: dict[str, dict[str, float]]
    traces: list[dict[str, Any]]
    sites: list[SitePlan]

    @property
    def replaced(self) -> list[SitePlan]:
        return [s for s in self.sites if s.replaced]

    @property
    def kept(self) -> list[SitePlan]:
        return [s for s in self.sites if not s.replaced]

    def totals(self) -> Savings:
        total = Savings()
        for s in self.sites:
            total.before.add(s.savings.before)
            total.after.add(s.savings.after)
        return total

    def routes(self) -> list[SitePlan]:
        """Replaced sites, most specific template first (the order the router tries them)."""
        return sorted(self.replaced, key=lambda s: (-s.template.fixed_chars, s.id))

    def route(self, prompt: Any, model: str | None = None) -> tuple[SitePlan | None, str | None]:
        text = rt.prompt_text(prompt)
        for site in self.routes():
            if model is not None and site.model != model:
                continue
            slots = site.template.match(text)
            if slots is None:
                continue
            return site, rt.apply(site.spec or {}, text, slots)
        return None, None

    def to_dict(self) -> dict[str, Any]:
        return {"tool": "workflow-distiller", "tool_version": __version__, "plan_version": PLAN_VERSION,
                "settings": self.settings.to_dict(), "prices": self.prices, "traces": self.traces,
                "call_sites": [s.to_dict() for s in self.sites], "totals": self.totals().to_dict()}

    def dumps(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Plan":
        if not isinstance(d, dict) or d.get("tool") != "workflow-distiller" or "call_sites" not in d:
            raise ValueError("not a workflow-distiller plan (missing tool/call_sites)")
        return cls(Settings.from_dict(d.get("settings", {})), d.get("prices", {}), d.get("traces", []),
                   [SitePlan.from_dict(s) for s in d["call_sites"]])

    @classmethod
    def load(cls, path: str | Path) -> "Plan":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8-sig")))


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def decide(site: CallSite, cands: list[Candidate], settings: Settings) -> tuple[str, str]:
    n = len(site.examples)
    responses = {e.response.strip() for e in site.examples}
    if not cands:
        if len(responses) == n and n > 1 and sum(len(r) for r in responses) / n > 60:
            why = "free-form generation: every response is unique prose and no rule reproduces it"
        else:
            why = "no synthesizer found a rule that reproduces the responses"
        return "keep", why
    best = cands[0]
    if best.accuracy < settings.threshold:
        return "keep", (f"best candidate ({best.kind}: {best.description}) matches {best.correct}/{n} "
                        f"({_pct(best.accuracy)}) < threshold {_pct(settings.threshold)}")
    if n < settings.min_examples:
        return "keep", f"only {n} example(s); at least {settings.min_examples} needed to trust a rule"
    if site.template.slots and site.template.fixed_chars < MIN_FIXED_CHARS:
        return "keep", "prompt template has too little fixed text to recognise this call-site safely"
    if best.confidence < settings.min_confidence:
        detail = ""
        if best.loo is not None and best.loo < 1:
            detail = f"; leave-one-out accuracy {_pct(best.loo)} suggests it would not generalise"
        fit = "is exact on the examples" if best.accuracy >= 1.0 else f"matches {best.correct}/{n} ({_pct(best.accuracy)})"
        return "keep", (f"{best.kind} rule {fit} but confidence {best.confidence:.2f} "
                        f"< {settings.min_confidence:.2f}{detail}")
    return "replace", f"{best.kind}: {best.description}"


def plan_site(site: CallSite, settings: Settings, prices: dict[str, dict[str, float]]) -> SitePlan:
    data = SiteData([(e.prompt, e.slots, e.response) for e in site.examples], site.template.slots, settings.normalize)
    cands = rank([evaluate(c, data, settings.normalize) for c in propose(data, settings.synthesizers)])
    decision, reason = decide(site, cands, settings)
    best = cands[0] if cands else None
    coverage = 1.0
    if decision == "replace" and best is not None:
        coverage = (best.correct + 0.0) / max(1, len(site.examples))
    savings = site_savings(site.examples, decision == "replace", coverage, prices)
    samples = [{"prompt": e.prompt if len(e.prompt) <= 400 else e.prompt[:397] + "...",
                "response": e.response if len(e.response) <= 200 else e.response[:197] + "..."}
               for e in site.examples[:2]]
    return SitePlan(site.id, site.name, site.model, site.template, len(site.examples), site.runs, decision, reason,
                    best.to_dict() if best else None, [c.to_dict() for c in cands[: settings.max_candidates]],
                    savings, samples)


def analyze_examples(examples: list[LLMExample], settings: Settings | None = None,
                     prices: dict[str, dict[str, float]] | None = None,
                     traces: Iterable[TraceInfo] = ()) -> Plan:
    settings = settings or Settings()
    prices = prices or load_prices(None)
    sites = cluster(examples)
    plans = [plan_site(s, settings, prices) for s in sites]
    return Plan(settings, prices, [t.__dict__ for t in traces], plans)


def analyze(paths: Iterable[str | Path], settings: Settings | None = None,
            prices_path: str | Path | None = None) -> Plan:
    """Analyse IronTrace files/directories and return the distillation plan."""
    examples, infos = collect(paths)
    return analyze_examples(examples, settings, load_prices(prices_path), infos)


__all__ = ["Settings", "SitePlan", "Plan", "analyze", "analyze_examples", "Usage"]
