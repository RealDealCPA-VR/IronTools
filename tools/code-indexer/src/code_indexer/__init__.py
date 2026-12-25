"""Semantic Code Indexer: index Python, JS/TS, Go, Rust, Java, and C# repositories into SQLite."""
from __future__ import annotations

__version__ = "0.1.0"

from .embeddings import EmbeddingProvider, HashedEmbedding  # noqa: E402
from .formats import REPORT_FORMATS, format_cycles, format_dead  # noqa: E402
from .gitignore import GitIgnoreMatcher  # noqa: E402
from .graph import Graph, ModuleInfo, SymbolInfo, tarjan_scc  # noqa: E402
from .indexer import CodeIndex, IndexStats  # noqa: E402
from .jsparse import parse_js  # noqa: E402
from .model import FileIndex, ImportRec, Ref, Symbol  # noqa: E402
from .polyparse import (  # noqa: E402
    parse_csharp,
    parse_go,
    parse_java,
    parse_polyglot,
    parse_rust,
    tree_sitter_available,
)
from .pyparse import parse_python  # noqa: E402
from .search import Searcher, SearchHit  # noqa: E402

__all__ = [
    "__version__", "CodeIndex", "IndexStats", "GitIgnoreMatcher", "Graph", "SymbolInfo", "ModuleInfo",
    "Searcher", "SearchHit", "EmbeddingProvider", "HashedEmbedding", "FileIndex", "Symbol", "ImportRec", "Ref",
    "parse_python", "parse_js", "parse_go", "parse_rust", "parse_java", "parse_csharp", "parse_polyglot",
    "tree_sitter_available", "tarjan_scc", "REPORT_FORMATS", "format_cycles", "format_dead",
]
