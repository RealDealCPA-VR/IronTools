"""Model Capability Profiler: find the best local model per task category, with statistics.

Quick start::

    from model_profiler import run_benchmark, aggregate, build_routing_table

    summary = run_benchmark(["mock:swift-3b", "mock:sage-14b"], suites=["math", "code"], out="runs/demo")
    metrics = aggregate(summary.results)
    table = build_routing_table(metrics, results=summary.results)
    table.route("code")  # -> "mock:sage-14b"
"""
from __future__ import annotations

__version__ = "0.1.0"

from .metrics import CategoryMetrics, CostModel, CostRate, aggregate, compare_models
from .providers import (
    CATEGORIES,
    AnthropicProvider,
    FunctionProvider,
    GeminiProvider,
    GenerationResult,
    MockProfile,
    MockProvider,
    OllamaProvider,
    OpenAICompatProvider,
    OpenAIProvider,
    Provider,
    ProviderError,
    list_models,
    make_provider,
    parse_model_spec,
)
from .routing import RoutingTable, Weights, build_routing_table, pareto_front, route_from_file
from .runner import RunConfig, Runner, RunSummary, run_benchmark
from .scorers import ScoreContext, ScoreResult, register_scorer, score
from .stats import bootstrap_ci, compare_paired, paired_bootstrap, sign_test
from .store import ItemResult, ResultStore, load_results
from .suites import Item, Suite, builtin_suite, builtin_suites, load_jsonl, save_jsonl, wrong_answer

__all__ = [
    "__version__", "AnthropicProvider", "CATEGORIES", "CategoryMetrics", "CostModel", "CostRate",
    "FunctionProvider", "GeminiProvider", "GenerationResult", "Item", "ItemResult", "MockProfile",
    "MockProvider", "OllamaProvider", "OpenAICompatProvider", "OpenAIProvider", "Provider", "ProviderError",
    "ResultStore", "RoutingTable", "RunConfig", "RunSummary", "Runner", "ScoreContext", "ScoreResult",
    "Suite", "Weights", "aggregate", "bootstrap_ci", "build_routing_table", "builtin_suite",
    "builtin_suites", "compare_models", "compare_paired", "list_models", "load_jsonl", "load_results",
    "make_provider", "paired_bootstrap", "pareto_front", "parse_model_spec", "register_scorer", "route_from_file",
    "run_benchmark", "save_jsonl", "score", "sign_test", "wrong_answer",
]
