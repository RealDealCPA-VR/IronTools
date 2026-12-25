"""Synthetic Scenario Generator — realistic, labelled edge cases to stress-test agents and business systems."""
from __future__ import annotations

__version__ = "0.1.0"

from .business import PACKS, World, detect, generate as generate_business, get_pack, list_packs, reference_detector
from .edge import EDGE_CATEGORIES, from_schema, generate_edge_cases
from .io import dumps, read_records, read_scenarios, write
from .mutate import OPERATORS, generate_mutants, mutate_record
from .pairwise import PairwiseError, coverage, generate_pairwise
from .prompts import PERSONAS, TASKS, VARIANTS, Task, check_response, generate_prompts, typoify
from .runner import (
    CallableTarget,
    CommandTarget,
    RunReport,
    RunResult,
    ddmin,
    irontrace,
    minimize,
    render_markdown,
    run_scenarios,
)
from .schema import SchemaError, is_valid, load_schema, string_from_pattern, validate
from .synth import Scenario, rng_for
from .values import ValueGenerator, generate_valid

__all__ = [
    "__version__", "Scenario", "rng_for",
    "load_schema", "validate", "is_valid", "SchemaError", "string_from_pattern",
    "ValueGenerator", "generate_valid", "generate_edge_cases", "from_schema", "EDGE_CATEGORIES",
    "PACKS", "World", "generate_business", "get_pack", "detect", "reference_detector", "list_packs",
    "Task", "TASKS", "PERSONAS", "VARIANTS", "generate_prompts", "check_response", "typoify",
    "generate_pairwise", "coverage", "PairwiseError",
    "OPERATORS", "generate_mutants", "mutate_record",
    "CallableTarget", "CommandTarget", "run_scenarios", "RunReport", "RunResult", "minimize", "ddmin",
    "render_markdown", "irontrace",
    "dumps", "write", "read_records", "read_scenarios",
]
