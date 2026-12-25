"""Verify mode: replay held-out traces through the distilled functions and measure agreement.

Two back-ends:

* **plan** — evaluate the plan's candidate specs in-process (no code execution).
* **module** — run a generated ``distilled_workflow.py`` in a *subprocess* (temp working
  directory, timeout, never a shell), feeding prompts as JSON on stdin. ``dry_run``
  returns the command without running it.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .evaluate import agrees, rt_short
from .planner import Plan
from .trace import LLMExample, collect

HARNESS = r"""
import importlib.util, json, sys
for _s in (sys.stdin, sys.stdout):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
spec = importlib.util.spec_from_file_location("distilled_under_test", sys.argv[1])
if spec is None or spec.loader is None:
    raise RuntimeError(f"cannot load Python module from {sys.argv[1]!r}")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
out = []
for item in json.load(sys.stdin):
    r = mod.route(item["prompt"], model=item.get("model"))
    out.append({"site": r.site, "response": r.response})
sys.stdout.write(json.dumps(out))
"""


@dataclass
class SiteAgreement:
    site: str
    answered: int = 0
    agreed: int = 0
    abstained: int = 0
    mismatches: list[dict[str, Any]] = field(default_factory=list)

    @property
    def agreement(self) -> float:
        return self.agreed / self.answered if self.answered else 1.0

    def to_dict(self) -> dict[str, Any]:
        return {"site": self.site, "answered": self.answered, "agreed": self.agreed, "abstained": self.abstained,
                "agreement": round(self.agreement, 4), "mismatches": self.mismatches}


@dataclass
class VerifyReport:
    backend: str
    total: int = 0
    to_llm: int = 0
    sites: dict[str, SiteAgreement] = field(default_factory=dict)
    threshold: float = 1.0

    @property
    def answered(self) -> int:
        return sum(s.answered for s in self.sites.values())

    @property
    def agreed(self) -> int:
        return sum(s.agreed for s in self.sites.values())

    @property
    def agreement(self) -> float:
        return self.agreed / self.answered if self.answered else 1.0

    @property
    def coverage(self) -> float:
        return self.answered / self.total if self.total else 0.0

    @property
    def ok(self) -> bool:
        return self.agreement >= self.threshold

    def to_dict(self) -> dict[str, Any]:
        return {"backend": self.backend, "total_calls": self.total, "distilled": self.answered,
                "agreed": self.agreed, "to_llm": self.to_llm, "agreement": round(self.agreement, 4),
                "coverage": round(self.coverage, 4), "threshold": self.threshold, "ok": self.ok,
                "sites": [s.to_dict() for s in self.sites.values()]}

    def render(self) -> str:
        lines = [f"verify ({self.backend}): {self.total} held-out LLM call(s); "
                 f"{self.answered} answered by distilled code ({self.coverage * 100:.0f}% coverage), "
                 f"{self.to_llm} routed to the LLM", ""]
        width = max([len(s) for s in self.sites] + [10])
        for s in self.sites.values():
            mark = "ok  " if s.agreed == s.answered else "FAIL"
            lines.append(f"  [{mark}] {s.site:<{width}} {s.agreed}/{s.answered} agree"
                         + (f", {s.abstained} abstained -> LLM" if s.abstained else ""))
            for m in s.mismatches[:3]:
                lines.append(f"         expected {m['expected']!r}, got {m['got']!r}")
        lines.append("")
        lines.append(f"agreement: {self.agreement * 100:.1f}% (threshold {self.threshold * 100:.0f}%) -> "
                     f"{'PASS' if self.ok else 'FAIL'}")
        return "\n".join(lines)


def _tally(report: VerifyReport, examples: list[LLMExample], routed: list[tuple[str | None, str | None]],
           normalize: str) -> VerifyReport:
    for ex, (site, response) in zip(examples, routed):
        report.total += 1
        if site is None:
            report.to_llm += 1
            continue
        sa = report.sites.setdefault(site, SiteAgreement(site))
        if response is None:
            sa.abstained += 1
            report.to_llm += 1
            continue
        sa.answered += 1
        if agrees(response, ex.response, normalize):
            sa.agreed += 1
        elif len(sa.mismatches) < 5:
            sa.mismatches.append({"run_id": ex.run_id, "seq": ex.seq, "expected": rt_short(ex.response, 80),
                                  "got": rt_short(response, 80)})
    return report


def _check_threshold(threshold: float) -> None:
    if not (0.0 <= threshold <= 1.0):
        raise ValueError(f"threshold must be between 0.0 and 1.0 (got {threshold})")


def verify_plan(plan: Plan, examples: list[LLMExample], *, threshold: float = 1.0,
                normalize: str | None = None) -> VerifyReport:
    _check_threshold(threshold)
    routed = []
    for ex in examples:
        site, response = plan.route(ex.prompt, ex.model)
        routed.append((site.name if site else None, response))
    return _tally(VerifyReport("plan", threshold=threshold), examples, routed, normalize or plan.settings.normalize)


def module_command(module: str | Path) -> list[str]:
    return [sys.executable, "-I", "-c", HARNESS, str(Path(module).resolve())]


def verify_module(module: str | Path, examples: list[LLMExample], *, threshold: float = 1.0,
                  normalize: str = "strip", timeout: float = 60.0) -> VerifyReport:
    _check_threshold(threshold)
    if timeout <= 0:
        raise ValueError(f"timeout must be > 0 (got {timeout})")
    mod_path = Path(module)
    if not mod_path.is_file():
        raise FileNotFoundError(f"no such module: {module}")
    cmd = module_command(mod_path)
    payload = json.dumps([{"prompt": e.prompt, "model": e.model} for e in examples])
    with tempfile.TemporaryDirectory(prefix="wd-verify-") as tmp:
        try:
            proc = subprocess.run(cmd, input=payload, capture_output=True, text=True, encoding="utf-8",
                                  timeout=timeout, cwd=tmp, shell=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"distilled module timed out after {timeout:g}s") from exc
    if proc.returncode != 0:
        raise RuntimeError(f"distilled module failed (exit {proc.returncode}):\n{proc.stderr.strip()[-2000:]}")
    try:
        results = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"distilled module emitted invalid JSON: {exc.msg}") from exc
    if not isinstance(results, list) or len(results) != len(examples):
        raise RuntimeError("distilled module emitted an unexpected result count")
    routed = [(r.get("site"), r.get("response")) if isinstance(r, dict) else (None, None) for r in results]
    return _tally(VerifyReport("module", threshold=threshold), examples, routed, normalize)


def verify(paths: Iterable[str | Path], *, plan: Plan | None = None, module: str | Path | None = None,
           threshold: float = 1.0, normalize: str | None = None, timeout: float = 60.0) -> VerifyReport:
    examples, _ = collect(paths)
    if module is not None:
        norm = normalize or (plan.settings.normalize if plan else "strip")
        return verify_module(module, examples, threshold=threshold, normalize=norm, timeout=timeout)
    if plan is None:
        raise ValueError("verify needs a plan or a module")
    return verify_plan(plan, examples, threshold=threshold, normalize=normalize)
