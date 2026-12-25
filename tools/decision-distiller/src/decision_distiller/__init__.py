"""Decision Distiller: turn recurring business judgments into executable decision trees
with confidence thresholds, escalation to humans, audits and standalone exports."""
from __future__ import annotations

__version__ = "0.1.0"

from .audit import check_policy, find_inconsistencies, load_policy, parse_policy_text  # noqa: E402
from .confidence import ESCALATE, coverage_curve, laplace, recommend_threshold, wilson_interval, wilson_lower  # noqa: E402
from .data import Dataset, Schema, build_dataset, infer_schema, load_dataset, read_table  # noqa: E402
from .datasets import DATASETS, generate  # noqa: E402
from .drift import drift_report, feature_psi, profile_feature  # noqa: E402
from .evaluate import confusion_matrix, cross_validate, permutation_importance, select_alpha, stratified_kfold  # noqa: E402
from .export import extract_rules, to_json, to_mermaid, to_policy_markdown, to_python, to_rules_text  # noqa: E402
from .irontrace import irontrace_events, write_irontrace  # noqa: E402
from .model import DecisionModel, Prediction  # noqa: E402
from .rationale import log_odds, mine  # noqa: E402
from .tree import CART, Node, TreeParams, prune, pruning_path  # noqa: E402

__all__ = [
    "__version__", "ESCALATE", "CART", "DATASETS", "Dataset", "DecisionModel", "Node", "Prediction", "Schema",
    "TreeParams", "build_dataset", "check_policy", "confusion_matrix", "coverage_curve", "cross_validate",
    "drift_report", "extract_rules", "feature_psi", "find_inconsistencies", "generate", "infer_schema", "irontrace_events", "write_irontrace", "laplace",
    "load_dataset", "load_policy", "log_odds", "mine", "parse_policy_text", "permutation_importance",
    "profile_feature", "prune", "pruning_path", "read_table", "recommend_threshold", "select_alpha",
    "stratified_kfold", "to_json", "to_mermaid", "to_policy_markdown", "to_python", "to_rules_text",
    "wilson_interval", "wilson_lower",
]
