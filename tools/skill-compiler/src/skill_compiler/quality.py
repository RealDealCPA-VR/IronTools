"""Skill quality scoring."""
from __future__ import annotations

from typing import Any

from .program import LoopSpec, Program


def grade(score: float) -> str:
    if score >= 0.85:
        return "A"
    if score >= 0.7:
        return "B"
    if score >= 0.5:
        return "C"
    return "D"


def score_program(
    program: Program,
    *,
    traces_given: int,
    traces_used: int,
    checks_passed: int,
    consistency: float,
    promoted: int,
    bound: int,
    constants: int,
) -> dict[str, Any]:
    """Score in [0, 1] with a breakdown.

    * ``coverage``: fraction of usable source traces the program reproduces exactly;
    * ``trace_acceptance``: usable traces / traces given;
    * ``consistency``: aligned slots present in every trace;
    * ``generality``: share of non-constant values explained by dataflow rather than
      promoted to new parameters (a skill that needs a parameter for everything is not general);
    * ``parameter_economy``: penalises long parameter lists.
    """
    coverage = checks_passed / traces_used if traces_used else 0.0
    acceptance = traces_used / traces_given if traces_given else 0.0
    explained = bound + constants
    generality = explained / (explained + promoted) if (explained + promoted) else 1.0
    n_params = len(program.parameters)
    economy = 1.0 if n_params <= 5 else 5.0 / n_params
    loops = sum(1 for s in program.steps if isinstance(s, LoopSpec))
    score = (0.4 * coverage + 0.1 * acceptance + 0.2 * consistency + 0.2 * generality + 0.1 * economy)
    if traces_used < 2:
        score *= 0.9  # a single example cannot confirm which values are really variable
    rounded = round(score, 3)
    return {
        "score": rounded,
        "grade": grade(rounded),
        "coverage": round(coverage, 3),
        "trace_acceptance": round(acceptance, 3),
        "consistency": round(consistency, 3),
        "generality": round(generality, 3),
        "parameter_economy": round(economy, 3),
        "parameters": n_params,
        "promoted_parameters": promoted,
        "steps": sum(1 for _ in program.walk()),
        "loops": loops,
        "optional_steps": sum(1 for s in program.steps if s.optional),
        "traces_used": traces_used,
        "traces_given": traces_given,
    }
