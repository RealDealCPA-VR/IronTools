"""Universal GUI Mapper: one accessibility model for web and desktop UIs.

Load a UI (HTML, generic JSON, Windows UIA, macOS AX, Linux AT-SPI), get stable selectors, a typed
action interface (MCP / OpenAI tools, Python client), navigation graphs and UI diffs.
"""

from __future__ import annotations

__version__ = "0.1.0"

from .adapters.cdp import CDPAdapter, capture_cdp, parse_cdp_ax_tree
from .adapters.html import html_to_tree, load_html
from .adapters.jsontree import json_to_tree
from .adapters.uia import CaptureError
from .graph import NavGraph, Step, build_graph, fingerprint, load_session, session_from_doc, session_from_irontrace
from .interface import synthesize_interface, to_mcp_tools, to_openai_tools, to_python_stub
from .loader import detect_format, load_tree, tree_from_doc
from .model import Bounds, Element, UITree
from .roles import CANONICAL_ROLES, normalize_role
from .selectors import SelectorError, best_selector, generate_selectors, parse_selector, resolve, resolve_one
from .uidiff import diff_trees

__all__ = [
    "Bounds", "CANONICAL_ROLES", "CDPAdapter", "CaptureError", "Element", "NavGraph", "SelectorError", "Step", "UITree",
    "__version__", "best_selector", "build_graph", "capture_cdp", "detect_format", "diff_trees", "fingerprint",
    "generate_selectors", "html_to_tree", "json_to_tree", "load_html", "load_session", "load_tree",
    "normalize_role", "parse_cdp_ax_tree", "parse_selector", "resolve", "resolve_one", "session_from_doc",
    "session_from_irontrace", "synthesize_interface", "to_mcp_tools", "to_openai_tools", "to_python_stub", "tree_from_doc",
]
