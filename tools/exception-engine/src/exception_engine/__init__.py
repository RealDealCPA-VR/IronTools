"""Exception Engine: convert operational failures into regression tests, rules and runbooks."""
from __future__ import annotations

__version__ = "0.1.0"

from .models import Cluster, ErrorEvent, ExceptionInfo, Frame, SEVERITIES
from .normalize import annotate, compute_fingerprint, stack_signature, template_message, template_to_regex
from .parsers import detect_format, parse_file, parse_irontrace, parse_string, parse_text, parse_traceback_text
from .remediation import (
    KNOWLEDGE_BASE,
    RetryPolicy,
    Runbook,
    Step,
    build_runbook,
    classify,
    execute_runbook,
    extract_variables,
)
from .report import render_report
from .rules import Rule, RuleError, RuleSet, generate_rules, run_cases, self_test
from .store import Store
from .testgen import GeneratedTest, derive_reproduction, generate_test

__all__ = [
    "__version__", "Cluster", "ErrorEvent", "ExceptionInfo", "Frame", "SEVERITIES",
    "annotate", "compute_fingerprint", "stack_signature", "template_message", "template_to_regex",
    "detect_format", "parse_file", "parse_irontrace", "parse_string", "parse_text", "parse_traceback_text",
    "KNOWLEDGE_BASE", "RetryPolicy", "Runbook", "Step", "build_runbook", "classify", "execute_runbook",
    "extract_variables", "render_report", "Rule", "RuleError", "RuleSet", "generate_rules", "run_cases", "self_test",
    "Store", "GeneratedTest", "derive_reproduction", "generate_test",
]
