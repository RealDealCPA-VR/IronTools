"""Objective Verifier: decide whether an objective was achieved from evidence, not claims."""
from __future__ import annotations

__version__ = "0.1.0"

from .checks import REGISTRY, CheckResult, Context, Judge, JudgeVerdict, explain_check, run_check
from .compare import compare
from .crosscheck import Claim, CrossCheckResult, claim_polarity, cross_check
from .engine import ACHIEVED, INCONCLUSIVE, NOT_ACHIEVED, PARTIAL, VerificationResult, verify
from .nl import CallableJudge, CompileResult, StubJudge, compile_objective
from .report import explain_objective, render, render_json, render_junit, render_markdown
from .spec import Check, Group, Objective, SpecError, load_objective, parse_objective

__all__ = [
    "__version__", "REGISTRY", "CheckResult", "Context", "Judge", "JudgeVerdict", "explain_check", "run_check",
    "compare", "Claim", "CrossCheckResult", "claim_polarity", "cross_check", "ACHIEVED", "INCONCLUSIVE",
    "NOT_ACHIEVED", "PARTIAL", "VerificationResult", "verify", "CallableJudge", "CompileResult", "StubJudge",
    "compile_objective", "explain_objective", "render", "render_json", "render_junit", "render_markdown",
    "Check", "Group", "Objective", "SpecError", "load_objective", "parse_objective",
]
