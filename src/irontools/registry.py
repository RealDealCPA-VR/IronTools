"""Central catalog and automatic discovery for all 15 IronTools instruments."""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

STAGES: tuple[str, ...] = ("observe", "prepare", "test", "learn")


class ToolUnavailableError(ImportError):
    """Raised when an IronTools sub-package cannot be imported."""


@dataclass(frozen=True)
class ToolSpec:
    """Metadata describing one IronTools instrument."""

    name: str
    package: str
    cli_name: str
    stage: str
    title: str
    description: str
    example: str

    @property
    def dist_name(self) -> str:
        return self.cli_name

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "package": self.package,
            "dist_name": self.dist_name,
            "cli_name": self.cli_name,
            "stage": self.stage,
            "title": self.title,
            "description": self.description,
            "example": self.example,
        }


TOOLS: tuple[ToolSpec, ...] = (
    # --- Observe ---
    ToolSpec(
        name="flight-recorder",
        package="flight_recorder",
        cli_name="irontools-flight-recorder",
        stage="observe",
        title="Agent Flight Recorder",
        description="Record, inspect, validate, diff, and deterministically replay IronTrace agent runs.",
        example="irontools flight-recorder timeline tools/flight-recorder/examples/runs/demo-invoice-failure.jsonl",
    ),
    ToolSpec(
        name="state-inspector",
        package="state_inspector",
        cli_name="irontools-state-inspector",
        stage="observe",
        title="Universal State Inspector",
        description="Structured visibility into processes, ports, services, runtimes, databases, dependencies, and git state.",
        example="irontools state-inspector diff tools/state-inspector/examples/snapshots/before.json tools/state-inspector/examples/snapshots/after.json",
    ),
    ToolSpec(
        name="code-indexer",
        package="code_indexer",
        cli_name="irontools-code-indexer",
        stage="observe",
        title="Semantic Code Indexer",
        description="AST-backed SQLite dependency graph and hybrid semantic search over Python, JS/TS, Go, Rust, Java, and C# repos.",
        example="irontools code-indexer index tools/code-indexer/examples/inventory_py",
    ),
    ToolSpec(
        name="gui-mapper",
        package="gui_mapper",
        cli_name="irontools-gui-mapper",
        stage="observe",
        title="Universal GUI Mapper",
        description="Canonical accessibility model, stable selectors, navigation graphs, and MCP/OpenAI tool export.",
        example="irontools gui-mapper export-tools tools/gui-mapper/examples/web/login.html --to mcp",
    ),
    # --- Prepare ---
    ToolSpec(
        name="context-optimizer",
        package="context_optimizer",
        cli_name="irontools-context-optimizer",
        stage="prepare",
        title="Context Optimizer",
        description="Select and compress the smallest sufficient context for a task under a token budget.",
        example="irontools context-optimizer eval tools/context-optimizer/examples/tasks.json --per-task",
    ),
    ToolSpec(
        name="knowledge-compiler",
        package="knowledge_compiler",
        cli_name="irontools-knowledge-compiler",
        stage="prepare",
        title="Executable Knowledge Compiler",
        description="Compile technical docs into validated procedures, risk checks, and callable MCP/OpenAI tools.",
        example="irontools knowledge-compiler compile tools/knowledge-compiler/examples/ -o inventory.kc.json",
    ),
    ToolSpec(
        name="environment-cloner",
        package="environment_cloner",
        cli_name="irontools-environment-cloner",
        stage="prepare",
        title="Environment Cloner",
        description="Disposable, checkpointable environment sandboxes with safe patch diff and apply.",
        example="irontools environment-cloner manifest .",
    ),
    # --- Test ---
    ToolSpec(
        name="objective-verifier",
        package="objective_verifier",
        cli_name="irontools-objective-verifier",
        stage="test",
        title="Objective Verifier",
        description="Independently verify requested outcomes against evidence and catch false agent claims.",
        example="irontools objective-verifier check-trace tools/objective-verifier/examples/traces/agent_overclaims.jsonl --root tools/objective-verifier/examples/workspace",
    ),
    ToolSpec(
        name="scenario-generator",
        package="scenario_generator",
        cli_name="irontools-scenario-generator",
        stage="test",
        title="Synthetic Scenario Generator",
        description="Schema edge cases, business anomaly packs, pairwise matrices, and shrinking fuzzers.",
        example="irontools scenario-generator from-schema tools/scenario-generator/examples/schemas/invoice.schema.json --seed 7",
    ),
    ToolSpec(
        name="experiment-engine",
        package="experiment_engine",
        cli_name="irontools-experiment-engine",
        stage="test",
        title="Parallel Experiment Engine",
        description="Benchmark competing implementations in isolation and pick statistically superior winners.",
        example="irontools experiment-engine run tools/experiment-engine/examples/sorting/experiment.json --tournament",
    ),
    ToolSpec(
        name="model-profiler",
        package="model_profiler",
        cli_name="irontools-model-profiler",
        stage="test",
        title="Model Capability Profiler",
        description="Empirically benchmark local models per task category and export Pareto routing tables.",
        example="irontools model-profiler run -m mock:swift-3b -m mock:atlas-8b --out runs/demo",
    ),
    # --- Learn ---
    ToolSpec(
        name="skill-compiler",
        package="skill_compiler",
        cli_name="irontools-skill-compiler",
        stage="learn",
        title="Skill Compiler",
        description="Align successful IronTrace runs into generalized, tested, publishable Python skills.",
        example="irontools skill-compiler compile tools/skill-compiler/examples/traces/invoice -o build",
    ),
    ToolSpec(
        name="workflow-distiller",
        package="workflow_distiller",
        cli_name="irontools-workflow-distiller",
        stage="learn",
        title="Workflow Distiller",
        description="Replace deterministic LLM calls in agent traces with verified zero-latency Python code.",
        example="irontools workflow-distiller analyze tools/workflow-distiller/examples/traces/support/train --prices tools/workflow-distiller/examples/prices.json",
    ),
    ToolSpec(
        name="exception-engine",
        package="exception_engine",
        cli_name="irontools-exception-engine",
        stage="learn",
        title="Exception Engine",
        description="Cluster failures from logs/tracebacks/IronTrace into regression tests, rules, and runbooks.",
        example="irontools exception-engine ingest tools/exception-engine/examples/app.log",
    ),
    ToolSpec(
        name="decision-distiller",
        package="decision_distiller",
        cli_name="irontools-decision-distiller",
        stage="learn",
        title="Decision Distiller",
        description="Distill recurring business judgments into pruned CART trees with confidence escalation.",
        example="irontools decision-distiller train tools/decision-distiller/examples/expense_history.csv --label decision --out expense.json",
    ),
)

_BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOLS}
_BY_PACKAGE: dict[str, ToolSpec] = {t.package: t for t in TOOLS}
_BY_CLI: dict[str, ToolSpec] = {t.cli_name: t for t in TOOLS}


def normalize_tool_name(name: str) -> str:
    """Normalize a tool name (hyphen, underscore, or ``irontools-`` prefix)."""
    cleaned = name.strip().lower().replace("_", "-")
    if cleaned.startswith("irontools-"):
        cleaned = cleaned[len("irontools-") :]
    return cleaned


def get_tool(name: str) -> ToolSpec | None:
    """Look up a tool by hyphenated name, Python package name, or console script name."""
    if not name:
        return None
    if name in _BY_NAME:
        return _BY_NAME[name]
    if name in _BY_PACKAGE:
        return _BY_PACKAGE[name]
    if name in _BY_CLI:
        return _BY_CLI[name]
    norm = normalize_tool_name(name)
    return _BY_NAME.get(norm)


def list_tools(stage: str | None = None) -> list[ToolSpec]:
    """Return all registered tools, optionally filtered by lifecycle stage."""
    if stage is None:
        return list(TOOLS)
    stage_norm = stage.strip().lower()
    if stage_norm not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; expected one of: {', '.join(STAGES)}")
    return [t for t in TOOLS if t.stage == stage_norm]


def _is_irontools_repo(candidate: Path) -> bool:
    tools_dir = candidate / "tools"
    if not tools_dir.is_dir():
        return False
    return (tools_dir / "flight-recorder" / "src" / "flight_recorder").is_dir()


def find_repo_root(start: str | Path | None = None) -> Path | None:
    """Locate an IronTools repo checkout if running from source or inside one."""
    env_repo = os.environ.get("IRONTOOLS_REPO")
    if env_repo:
        cand = Path(env_repo).expanduser().resolve()
        if _is_irontools_repo(cand):
            return cand

    # 1. Check relative to this installed/source module (`src/irontools/registry.py`)
    here = Path(__file__).resolve()
    for parent in here.parents:
        if _is_irontools_repo(parent):
            return parent

    # 2. Check from explicit start directory or current working directory
    probe = Path(start).resolve() if start is not None else Path.cwd().resolve()
    for parent in (probe, *probe.parents):
        if _is_irontools_repo(parent):
            return parent

    return None


def ensure_tool_paths(repo_root: str | Path | None = None) -> list[Path]:
    """Ensure repo-local ``tools/*/src`` directories are importable via ``sys.path``.

    Installed packages remain higher priority on ``sys.path``; repo-local source
    directories are appended when present so running from a checkout requires no
    ``PYTHONPATH`` or editable install.
    """
    root = Path(repo_root).resolve() if repo_root is not None else find_repo_root()
    if root is None:
        return []
    tools_dir = root / "tools"
    if not tools_dir.is_dir():
        return []

    added: list[Path] = []
    existing = {os.path.normcase(os.path.abspath(p)) for p in sys.path if p}
    for spec in TOOLS:
        src_dir = tools_dir / spec.name / "src"
        if src_dir.is_dir():
            norm = os.path.normcase(str(src_dir.resolve()))
            if norm not in existing:
                sys.path.append(str(src_dir.resolve()))
                existing.add(norm)
                added.append(src_dir.resolve())
    return added


def import_tool(name_or_pkg: str) -> ModuleType:
    """Import an IronTools sub-package by tool name or Python package name."""
    ensure_tool_paths()
    spec = get_tool(name_or_pkg)
    pkg = spec.package if spec is not None else name_or_pkg
    dist = spec.dist_name if spec is not None else f"irontools-{name_or_pkg}"
    try:
        return importlib.import_module(pkg)
    except ModuleNotFoundError as exc:
        if exc.name == pkg:
            raise ToolUnavailableError(
                f"IronTools package '{pkg}' is not installed. "
                f"Install with `pip install {dist}` (or `pip install irontools[all]`), "
                f"or run from an IronTools repository checkout."
            ) from exc
        raise


def check_tool_health(spec: ToolSpec) -> dict[str, Any]:
    """Inspect import health, version, and CLI entry point for one tool."""
    ensure_tool_paths()
    info: dict[str, Any] = {
        "name": spec.name,
        "package": spec.package,
        "cli_name": spec.cli_name,
        "stage": spec.stage,
        "status": "not_installed",
        "version": None,
        "has_cli": False,
        "location": None,
        "error": None,
    }
    found = importlib.util.find_spec(spec.package)
    if found is None:
        return info
    try:
        mod = importlib.import_module(spec.package)
        cli_mod = importlib.import_module(f"{spec.package}.cli")
        has_cli = callable(getattr(cli_mod, "main", None))
        info["status"] = "ok" if has_cli else "error"
        info["version"] = getattr(mod, "__version__", "unknown")
        info["has_cli"] = has_cli
        info["location"] = getattr(mod, "__file__", None)
        if not has_cli:
            info["error"] = f"{spec.package}.cli has no callable main()"
    except Exception as exc:  # noqa: BLE001
        info["status"] = "error"
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info
