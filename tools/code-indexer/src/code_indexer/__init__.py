"""Semantic Code Indexer: index Python and JS/TS repositories into SQLite, then search and query graphs."""
from __future__ import annotations

__version__ = "0.1.0"

from .embeddings import EmbeddingProvider, HashedEmbedding  # noqa: E402
from .graph import Graph, ModuleInfo, SymbolInfo, tarjan_scc  # noqa: E402
from .indexer import CodeIndex, IndexStats  # noqa: E402
from .jsparse import parse_js  # noqa: E402
from .model import FileIndex, ImportRec, Ref, Symbol  # noqa: E402
from .pyparse import parse_python  # noqa: E402
from .search import Searcher, SearchHit  # noqa: E402

__all__ = ["__version__", "CodeIndex", "IndexStats", "Graph", "SymbolInfo", "ModuleInfo", "Searcher", "SearchHit",
           "EmbeddingProvider", "HashedEmbedding", "FileIndex", "Symbol", "ImportRec", "Ref",
           "parse_python", "parse_js", "tarjan_scc"]
