"""Parallel Experiment Engine: run competing implementations against identical benchmarks and
select the statistically superior one.

Quick start::

    from experiment_engine import run_experiment, render_markdown

    results = run_experiment("examples/sorting/experiment.json", trials=5)
    print(results["decision"]["status"], results["decision"]["winner"])
    print(results["decision"]["justification"])
"""
from __future__ import annotations

__version__ = "0.1.0"

from .spec import (  # noqa: E402
    BenchmarkSpec,
    CandidateSpec,
    Case,
    Experiment,
    MetricSpec,
    Objective,
    SelectionSpec,
    SpecError,
    TournamentSpec,
    hash_value,
    load_experiment,
    materialize_cases,
    parse_experiment,
    validate,
)
from .stats import cliffs_delta, compare_samples, describe, mann_whitney_u  # noqa: E402
from .selection import Decision, select  # noqa: E402
from .executor import Executor  # noqa: E402
from .engine import Engine, fingerprint, load_results, run_experiment, save_results  # noqa: E402
from .compare import compare_results  # noqa: E402
from .report import (  # noqa: E402
    leaderboard,
    render,
    render_compare,
    render_compare_github_summary,
    render_compare_json,
    render_compare_junit,
    render_compare_markdown,
    render_compare_sarif,
    render_compare_text,
    render_gate,
    render_github_summary,
    render_html,
    render_json,
    render_junit,
    render_markdown,
    render_sarif,
    render_text,
)

__all__ = [
    "__version__", "BenchmarkSpec", "CandidateSpec", "Case", "Decision", "Engine", "Executor", "Experiment",
    "MetricSpec", "Objective", "SelectionSpec", "SpecError", "TournamentSpec", "cliffs_delta", "compare_results",
    "compare_samples", "describe", "fingerprint", "hash_value", "leaderboard", "load_experiment", "load_results",
    "mann_whitney_u", "materialize_cases", "parse_experiment", "render", "render_compare",
    "render_compare_github_summary", "render_compare_json", "render_compare_junit", "render_compare_markdown",
    "render_compare_sarif", "render_compare_text", "render_gate", "render_github_summary", "render_html", "render_json",
    "render_junit", "render_markdown", "render_sarif", "render_text", "run_experiment", "save_results", "select",
    "validate",
]
