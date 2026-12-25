"""Universal State Inspector — structured visibility into processes, ports, services, runtimes,
environment, databases, dependencies and git state for agents."""

from __future__ import annotations

__version__ = "0.1.0"

from .collectors import COLLECTORS, CollectContext, analyze_dependencies, collect, inspect_sqlite  # noqa: E402
from .diff import diff_snapshots, render_diff_text  # noqa: E402
from .health import HealthCheckError, run_check, run_checks  # noqa: E402
from .query import Inspector, QueryError, query_path  # noqa: E402
from .snapshot import SCHEMA, VERSION, SnapshotError, build_snapshot, load_snapshot, save_snapshot, summarize, validate_snapshot  # noqa: E402
from .tools import ToolError, ToolSession, call_tool, catalog  # noqa: E402

__all__ = [
    "COLLECTORS",
    "SCHEMA",
    "VERSION",
    "CollectContext",
    "HealthCheckError",
    "Inspector",
    "QueryError",
    "SnapshotError",
    "ToolError",
    "ToolSession",
    "__version__",
    "analyze_dependencies",
    "build_snapshot",
    "call_tool",
    "catalog",
    "collect",
    "diff_snapshots",
    "inspect_sqlite",
    "load_snapshot",
    "query_path",
    "render_diff_text",
    "run_check",
    "run_checks",
    "save_snapshot",
    "summarize",
    "validate_snapshot",
]
