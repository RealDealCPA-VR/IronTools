"""Load any supported input (HTML, tree JSON, platform dumps, live CDP) into a :class:`UITree`."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .adapters.atspi import looks_like_atspi, parse_atspi
from .adapters.cdp import capture_cdp, is_cdp_source, looks_like_cdp, parse_cdp_ax_tree
from .adapters.html import html_to_tree
from .adapters.jsontree import json_to_tree
from .adapters.macos import looks_like_ax, parse_ax
from .adapters.uia import looks_like_uia, parse_uia
from .model import SCHEMA, UITree

FORMATS = ("auto", "tree", "generic", "uia", "ax", "atspi", "html", "cdp")


def detect_format(doc: Any) -> str:
    if isinstance(doc, dict) and doc.get("schema") == SCHEMA:
        return "tree"
    if looks_like_cdp(doc):
        return "cdp"
    if looks_like_uia(doc):
        return "uia"
    if looks_like_ax(doc):
        return "ax"
    if looks_like_atspi(doc):
        return "atspi"
    return "generic"


def tree_from_doc(doc: Any, fmt: str = "auto", source: str = "") -> UITree:
    fmt = detect_format(doc) if fmt in ("auto", None) else fmt
    if fmt == "tree":
        t = UITree.from_dict(doc)
        t.source = t.source or source
        return t
    if fmt == "cdp":
        return parse_cdp_ax_tree(doc, source=source)
    if fmt == "uia":
        return parse_uia(doc, source)
    if fmt == "ax":
        return parse_ax(doc, source)
    if fmt == "atspi":
        return parse_atspi(doc, source)
    if fmt == "html":
        if isinstance(doc, str):
            return html_to_tree(doc, source=source)
        if isinstance(doc, dict) and isinstance(doc.get("html"), str):
            return html_to_tree(doc["html"], source=source)
        raise ValueError("HTML format requires an HTML string or {'html': ...} object")
    if fmt == "generic":
        return json_to_tree(doc, source)
    raise ValueError(f"unknown format {fmt!r} (expected one of {', '.join(FORMATS)})")


def load_tree(
    path: str | os.PathLike[str],
    fmt: str = "auto",
    *,
    target: str | None = None,
    timeout: float = 15.0,
) -> UITree:
    if isinstance(path, str) and (is_cdp_source(path) or (fmt == "cdp" and path.startswith(("http://", "https://")))):
        return capture_cdp(path, target=target, timeout=timeout)
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig", errors="replace")
    if fmt == "html" or (fmt == "auto" and (p.suffix.lower() in (".html", ".htm", ".xhtml") or text.lstrip()[:1] == "<")):
        return html_to_tree(text, source=str(p))
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{p}: neither HTML nor JSON ({exc})") from exc
    return tree_from_doc(doc, fmt, source=str(p))
