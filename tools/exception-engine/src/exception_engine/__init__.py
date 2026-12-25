"""Exception Engine: convert operational failures into regression tests, rules and runbooks."""
from __future__ import annotations

__version__ = "0.1.0"

from .models import Cluster, ErrorEvent, ExceptionInfo, Frame, SEVERITIES
from .normalize import annotate, compute_fingerprint, stack_signature, template_message, template_to_regex
from .parsers import (
    detect_format,
    iter_jsonl_file,
    iter_parse_file,
    parse_file,
    parse_irontrace,
    parse_string,
    parse_text,
    parse_traceback_text,
)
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
from .report import (
    render_clusters,
    render_clusters_github_summary,
    render_clusters_json,
    render_clusters_junit,
    render_clusters_markdown,
    render_clusters_sarif,
    render_clusters_text,
    render_report,
    render_report_format,
    render_rule_tests,
    render_rule_tests_github_summary,
    render_rule_tests_json,
    render_rule_tests_junit,
    render_rule_tests_markdown,
    render_rule_tests_sarif,
    render_rule_tests_text,
)
from .rules import Rule, RuleError, RuleSet, generate_rules, run_cases, self_test
from .store import Store
from .testgen import GeneratedTest, derive_reproduction, generate_test

__all__ = [
    "__version__", "Cluster", "ErrorEvent", "ExceptionInfo", "Frame", "SEVERITIES",
    "annotate", "compute_fingerprint", "stack_signature", "template_message", "template_to_regex",
    "detect_format", "iter_jsonl_file", "iter_parse_file", "parse_file", "parse_irontrace", "parse_string",
    "parse_text", "parse_traceback_text",
    "KNOWLEDGE_BASE", "RetryPolicy", "Runbook", "Step", "build_runbook", "classify", "execute_runbook",
    "extract_variables", "render_clusters", "render_clusters_github_summary", "render_clusters_json",
    "render_clusters_junit", "render_clusters_markdown", "render_clusters_sarif", "render_clusters_text",
    "render_report", "render_report_format", "render_rule_tests", "render_rule_tests_github_summary",
    "render_rule_tests_json", "render_rule_tests_junit", "render_rule_tests_markdown",
    "render_rule_tests_sarif", "render_rule_tests_text",
    "Rule", "RuleError", "RuleSet", "generate_rules", "run_cases", "self_test",
    "Store", "GeneratedTest", "derive_reproduction", "generate_test",
]
