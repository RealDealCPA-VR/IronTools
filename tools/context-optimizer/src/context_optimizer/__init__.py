"""Context Optimizer: pick the smallest sufficient context for a task under a token budget."""
from __future__ import annotations

__version__ = "0.1.0"

from .chunking import ChunkOptions, chunk_source, chunk_sources  # noqa: E402
from .compress import render  # noqa: E402
from .model import FULL, SIGNATURES, STRIPPED, SUMMARY, Chunk, Decision, Selection, Source  # noqa: E402
from .optimizer import STRATEGIES, ContextOptimizer  # noqa: E402
from .scoring import Scorer, Weights  # noqa: E402
from .sources import iter_jsonl_file, load_file, load_sources, load_trace_events, source_from_text  # noqa: E402
from .tokens import HeuristicEstimator, TokenEstimator, get_estimator  # noqa: E402

__all__ = ["__version__", "ContextOptimizer", "STRATEGIES", "Chunk", "Source", "Selection", "Decision", "Weights",
           "Scorer", "ChunkOptions", "chunk_source", "chunk_sources", "render", "iter_jsonl_file", "load_file",
           "load_sources", "load_trace_events", "source_from_text",
           "HeuristicEstimator", "TokenEstimator", "get_estimator", "FULL", "STRIPPED", "SIGNATURES", "SUMMARY"]
