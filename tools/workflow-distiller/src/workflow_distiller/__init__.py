"""Workflow Distiller: replace deterministic LLM calls in agent workflows with verified code."""
from __future__ import annotations

__version__ = "0.1.0"

from .planner import Plan, Settings, SitePlan, analyze, analyze_examples  # noqa: E402
from .codegen import render_module  # noqa: E402
from .report import render_markdown, render_text  # noqa: E402
from .templates import Template, cluster, induce  # noqa: E402
from .trace import LLMExample, collect  # noqa: E402
from .verify import VerifyReport, verify, verify_module, verify_plan  # noqa: E402


def distill(paths, out_dir, settings=None, prices_path=None, module_name="distilled_workflow"):
    """Analyse traces and write ``<module_name>.py``, ``report.md`` and ``plan.json`` to ``out_dir``."""
    from pathlib import Path

    plan = analyze(paths, settings, prices_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = {
        out / f"{module_name}.py": render_module(plan, module_name),
        out / "report.md": render_markdown(plan),
        out / "plan.json": plan.dumps(),
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    return plan, list(files)


__all__ = ["__version__", "Plan", "Settings", "SitePlan", "analyze", "analyze_examples", "distill", "render_module",
           "render_markdown", "render_text", "Template", "cluster", "induce", "LLMExample", "collect",
           "VerifyReport", "verify", "verify_module", "verify_plan"]
