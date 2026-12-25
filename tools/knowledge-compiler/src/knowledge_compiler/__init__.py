"""Executable Knowledge Compiler: turn technical documentation into callable, validated tools."""
from __future__ import annotations

__version__ = "0.1.0"

from .compiler import compile_documents, compile_paths, compile_text, load
from .diffing import BundleDiff, diff_bundles, diff_lock, lock_data
from .executor import RunLog, RunOptions, TraceWriter, run_procedure
from .exporters import to_mcp, to_openai, to_python
from .model import Bundle, Command, Expectation, Parameter, Precondition, Procedure, Step, ToolSpec
from .parsers import parse_file, parse_text
from .render import bind_parameters, render_procedure
from .risk import assess
from .toolcall import build_cli_argv, build_http_request, call_cli_tool, call_http_tool
from .validate import Report, validate_bundle

__all__ = [
    "__version__", "compile_documents", "compile_paths", "compile_text", "load", "BundleDiff", "diff_bundles",
    "diff_lock", "lock_data", "RunLog", "RunOptions", "TraceWriter", "run_procedure", "to_mcp", "to_openai",
    "to_python", "Bundle", "Command", "Expectation", "Parameter", "Precondition", "Procedure", "Step", "ToolSpec",
    "parse_file", "parse_text", "bind_parameters", "render_procedure", "assess", "build_cli_argv",
    "build_http_request", "call_cli_tool", "call_http_tool", "Report", "validate_bundle",
]
