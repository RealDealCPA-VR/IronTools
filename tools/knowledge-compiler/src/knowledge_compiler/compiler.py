"""Compile documents into a :class:`Bundle` of procedures and tool specs."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Iterable

from .doctree import Document
from .extract import Extractor
from .model import Bundle, Parameter, Procedure, ToolSpec
from .parsers import detect_format, parse_text

DOC_SUFFIXES = (".md", ".markdown", ".mdx", ".rst", ".rest", ".txt", ".text")
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
             ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build"}


def _procedure_tool(proc: Procedure) -> ToolSpec:
    desc = proc.title
    if proc.description:
        desc += ". " + proc.description
    steps = [s for s in proc.steps if s.commands]
    desc += f" ({len(steps)} executable step{'s' if len(steps) != 1 else ''}"
    if proc.risk not in ("none", "low"):
        desc += f"; risk: {proc.risk}"
    desc += ")"
    if proc.warnings:
        desc += " Warning: " + proc.warnings[0].split("\n")[0][:200]
    params = [Parameter.from_dict(p.to_dict()) for p in proc.parameters if p.location != "declared-only"]
    tool = ToolSpec(name=proc.id, description=desc.strip(), kind="procedure", parameters=params,
                    source=proc.source, line=proc.line, risk=proc.risk, procedure_id=proc.id)
    tool.recompute()
    return tool


def _unique(name: str, taken: set[str]) -> str:
    base = name[:60]
    cand = base
    k = 2
    while cand in taken:
        cand = f"{base}_{k}"
        k += 1
    taken.add(cand)
    return cand


def compile_documents(docs: Iterable[Document], known_commands: Iterable[str] = ()) -> Bundle:
    bundle = Bundle()
    taken: set[str] = set()
    for doc in docs:
        src = doc.source.encode("utf-8")
        bundle.sources.append({"path": doc.path, "format": doc.format,
                               "sha256": hashlib.sha256(src).hexdigest(), "title": doc.title})
        res = Extractor(doc, known_commands).run()
        for proc in res.procedures:
            proc.id = _unique(proc.id, taken)
            proc.recompute()
            bundle.procedures.append(proc)
            bundle.tools.append(_procedure_tool(proc))
        for tool in res.tools:
            tool.name = _unique(tool.name, taken)
            tool.recompute()
            bundle.tools.append(tool)
        bundle.notes.extend(res.notes)
    return bundle


def compile_text(text: str, fmt: str = "markdown", path: str = "<string>") -> Bundle:
    return compile_documents([parse_text(text, fmt, path)])


def expand_paths(paths: Iterable[str | Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            found: list[Path] = []
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                                     and not d.endswith(".egg-info"))
                for fn in sorted(filenames):
                    fp = Path(dirpath) / fn
                    if fp.suffix.lower() in DOC_SUFFIXES:
                        found.append(fp)
            out.extend(sorted(found))
        elif p.is_file():
            out.append(p)
        else:
            raise FileNotFoundError(f"no such file or directory: {p}")
    return out


def compile_paths(paths: Iterable[str | Path], fmt: str | None = None) -> Bundle:
    docs = []
    for p in expand_paths(paths):
        text = p.read_text(encoding="utf-8", errors="replace")
        docs.append(parse_text(text, fmt or detect_format(p), p.as_posix()))
    return compile_documents(docs)


def load(paths: Iterable[str | Path] | str | Path, fmt: str | None = None) -> Bundle:
    """Load a compiled bundle (``*.json``) or compile documents/directories."""
    if isinstance(paths, (str, Path)):
        paths = [paths]
    paths = list(paths)
    if len(paths) == 1 and Bundle.is_bundle_file(paths[0]):
        return Bundle.load(paths[0])
    bundles = [Bundle.load(p) for p in paths if Bundle.is_bundle_file(p)]
    docs = [p for p in paths if not Bundle.is_bundle_file(p)]
    result = compile_paths(docs, fmt) if docs else Bundle()
    for b in bundles:
        result.sources.extend(b.sources)
        result.procedures.extend(b.procedures)
        result.tools.extend(b.tools)
    return result
