"""Agent Flight Recorder — record, inspect, diff and deterministically replay agent runs.

The Flight Recorder is the reference producer of the IronTrace format.
"""
from __future__ import annotations

__version__ = "0.1.0"

from .redact import Redactor  # noqa: E402
from .trace import Event, Run, TraceError, load_run, loads_run, dump_run, to_jsonable  # noqa: E402
from .recorder import Recorder, FakeClock, IdFactory, Span  # noqa: E402
from .storage import RunStore  # noqa: E402
from .replay import Replayer, ReplayReport, Divergence, DivergenceError, replay  # noqa: E402
from .diff import diff_runs, RunDiff  # noqa: E402
from .stats import run_stats, aggregate_stats  # noqa: E402
from .timeline import build_tree, render_timeline  # noqa: E402
from .html import render_html  # noqa: E402
from .validate import validate_file, validate_events, ValidationReport  # noqa: E402

__all__ = [
    "__version__",
    "Recorder", "FakeClock", "IdFactory", "Span",
    "Redactor",
    "Event", "Run", "TraceError", "load_run", "loads_run", "dump_run", "to_jsonable",
    "RunStore",
    "Replayer", "ReplayReport", "Divergence", "DivergenceError", "replay",
    "diff_runs", "RunDiff",
    "run_stats", "aggregate_stats",
    "build_tree", "render_timeline",
    "render_html",
    "validate_file", "validate_events", "ValidationReport",
]
