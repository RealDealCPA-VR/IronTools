"""Semantic Code Indexer: index Python and JS/TS repositories into SQLite, then search and query graphs."""
from __future__ import annotations

__version__ = "0.1.0"

from .embeddings import EmbeddingProvider, HashedEmbedding  # noqa: E402
from .graph import Graph, tarjan_scc  # noqa: E402
from .indexer import CodeIndex, IndexStats  # noqa: E402
from .jsparse import parse_js  # noqa: E402
from .pyparse import parse_python  # noqa: E402
from .search import Searcher, SearchHit  # noqa: E402

__all__ = ["__version__", "CodeIndex", "IndexStats", "Graph", "Searcher", "SearchHit", "EmbeddingProvider",
           "HashedEmbedding", "parse_python", "parse_js", "tarjan_scc"]
