"""Loading candidate sources: files, directories, docs, chat history, tool outputs, logs, IronTrace runs."""
from __future__ import annotations

from collections import deque
import fnmatch
import json
import os
from pathlib import Path
from typing import Iterable, Iterator, Sequence

from .model import CHAT, CODE, DOC, LOG, TEXT, TOOL, TRACE, Source

SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env", ".tox", ".mypy_cache",
             ".pytest_cache", ".ruff_cache", "dist", "build", ".next", ".cache", "coverage", ".idea", ".vscode"}
MAX_BYTES = 1_000_000
MAX_TRACE_BYTES = 50_000_000
MAX_TRACE_EVENTS = 10_000

CODE_EXTS = {
    ".py": "python", ".pyi": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".ts": "typescript", ".tsx": "typescript", ".go": "go", ".rs": "rust", ".java": "java",
    ".kt": "kotlin", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp", ".cs": "csharp",
    ".rb": "ruby", ".php": "php", ".swift": "swift", ".scala": "scala", ".sh": "bash", ".bash": "bash",
    ".sql": "sql", ".css": "css", ".html": "html", ".toml": "toml", ".yaml": "yaml", ".yml": "yaml",
    ".ini": "ini", ".cfg": "ini",
}
DOC_EXTS = {".md": "markdown", ".markdown": "markdown", ".rst": "rst", ".txt": "text", ".adoc": "text"}
LOG_EXTS = {".log": "log", ".out": "log", ".err": "log"}


def _display(path: Path, base: Path | None) -> str:
    if base is not None:
        try:
            return path.resolve().relative_to(base.resolve()).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def detect_kind(path: Path, text: str) -> tuple[str, str]:
    """(kind, lang) for a file, sniffing JSON/JSONL content for chat, tool output and IronTrace."""
    ext = path.suffix.lower()
    name = path.name.lower()
    if ext in (".jsonl", ".ndjson"):
        first = text.lstrip().split("\n", 1)[0] if text.strip() else ""
        try:
            obj = json.loads(first) if first else {}
        except ValueError:
            return LOG, "log"
        if isinstance(obj, dict) and "run_id" in obj and "type" in obj and "seq" in obj:
            return TRACE, "irontrace"
        if isinstance(obj, dict) and "role" in obj and "content" in obj:
            return CHAT, "chat"
        if isinstance(obj, dict) and ("tool" in obj or "output" in obj):
            return TOOL, "json"
        return LOG, "jsonl"
    if ext == ".json":
        try:
            obj = json.loads(text) if text.strip() else None
        except ValueError:
            return TEXT, "json"
        if _looks_like_chat(obj):
            return CHAT, "chat"
        if _looks_like_tool(obj):
            return TOOL, "json"
        return CODE, "json"
    if ext in CODE_EXTS:
        return CODE, CODE_EXTS[ext]
    if ext in DOC_EXTS:
        return DOC, DOC_EXTS[ext]
    if ext in LOG_EXTS or name.endswith((".log.txt",)):
        return LOG, "log"
    if name in ("makefile", "dockerfile"):
        return CODE, name
    return TEXT, "text"


def _looks_like_chat(obj) -> bool:
    msgs = obj.get("messages") if isinstance(obj, dict) else obj
    return isinstance(msgs, list) and bool(msgs) and all(isinstance(m, dict) and "role" in m and "content" in m
                                                          for m in msgs[:5])


def _looks_like_tool(obj) -> bool:
    items = obj if isinstance(obj, list) else [obj]
    return bool(items) and all(isinstance(i, dict) and ("tool" in i or "command" in i) and
                               ("output" in i or "result" in i or "stdout" in i) for i in items[:5])


def iter_jsonl_file(path: str | Path, *, max_bytes: int | None = None) -> Iterator[dict]:
    """Stream JSON dict records line by line from a JSONL file.

    Handles UTF-8 BOM automatically and tolerates crash-truncated trailing lines without
    loading the full raw text or splitting the entire file in memory.
    """
    p = Path(path)
    bytes_read = 0
    if max_bytes is not None and max_bytes <= 0:
        return
    with p.open("r", encoding="utf-8-sig", errors="replace") as fh:
        for raw in fh:
            if max_bytes is not None:
                line_bytes = len(raw.encode("utf-8", errors="replace"))
                if bytes_read + line_bytes > max_bytes and bytes_read > 0:
                    break
                bytes_read += line_bytes
            s = raw.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def _is_priority_trace_event(ev: dict) -> bool:
    t = ev.get("type")
    if t == "error":
        return True
    if t == "tool_result":
        data = ev.get("data")
        if isinstance(data, dict) and data.get("ok") is False:
            return True
    return False


def load_trace_events(
    path: str | Path,
    *,
    max_events: int | None = MAX_TRACE_EVENTS,
    max_bytes: int | None = MAX_TRACE_BYTES,
) -> list[dict]:
    """Stream IronTrace JSONL events with bounded memory retention.

    For traces within ``max_events``, every valid event is returned in order. For larger
    traces, retains ``run_start`` (when present), priority error/failed-tool events, and
    the most recent tail events up to ``max_events`` in original order.
    """
    if max_events is None:
        return list(iter_jsonl_file(path, max_bytes=max_bytes))
    if max_events <= 0:
        return []
    head_run_start: tuple[int, dict] | None = None
    priority_cap = max(1, max_events // 2)
    priority: deque[tuple[int, dict]] = deque(maxlen=priority_cap)
    tail: deque[tuple[int, dict]] = deque(maxlen=max_events)
    total = 0
    for idx, ev in enumerate(iter_jsonl_file(path, max_bytes=max_bytes)):
        total += 1
        if head_run_start is None and ev.get("type") == "run_start":
            head_run_start = (idx, ev)
        if _is_priority_trace_event(ev):
            priority.append((idx, ev))
        tail.append((idx, ev))
    if total <= max_events:
        return [ev for _, ev in tail]
    selected: dict[int, dict] = {}
    if head_run_start is not None:
        selected[head_run_start[0]] = head_run_start[1]
    # Keep newest events first, then fill remaining budget with priority error events.
    tail_items = list(tail)
    priority_items = list(priority)
    # Reserve slots for run_start + priority errors (up to priority_cap), rest for tail.
    reserved_budget = min(len(priority_items), max(0, max_events - len(selected) - 1))
    for idx, ev in priority_items[-reserved_budget:] if reserved_budget else []:
        selected[idx] = ev
    for idx, ev in reversed(tail_items):
        if len(selected) >= max_events:
            break
        selected.setdefault(idx, ev)
    return [selected[i] for i in sorted(selected)]


def _sniff_jsonl_file(p: Path) -> tuple[str, str] | None:
    try:
        with p.open("rb") as bfh:
            head = bfh.read(4096)
    except OSError:
        return None
    if b"\x00" in head:
        return None
    try:
        with p.open("r", encoding="utf-8-sig", errors="replace") as tfh:
            for raw in tfh:
                s = raw.strip()
                if s:
                    return detect_kind(p, s)
    except OSError:
        return None
    return LOG, "jsonl"


def load_file(
    path: str | Path,
    base: str | Path | None = None,
    order: int = 0,
    *,
    max_trace_events: int | None = MAX_TRACE_EVENTS,
    max_trace_bytes: int | None = MAX_TRACE_BYTES,
) -> Source | None:
    p = Path(path)
    if p.suffix.lower() in (".jsonl", ".ndjson"):
        try:
            mtime = p.stat().st_mtime
        except OSError:
            return None
        sniffed = _sniff_jsonl_file(p)
        if sniffed is None:
            return None
        kind, lang = sniffed
        if kind == TRACE:
            events = load_trace_events(p, max_events=max_trace_events, max_bytes=max_trace_bytes)
            return Source(
                path=_display(p, Path(base) if base else None),
                kind=TRACE,
                text="",
                lang=lang,
                mtime=mtime,
                data=events,
                order=order,
            )
    try:
        data = p.read_bytes()
    except OSError:
        return None
    if len(data) > MAX_BYTES or b"\x00" in data[:4096]:
        return None
    text = data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    kind, lang = detect_kind(p, text)
    src = Source(path=_display(p, Path(base) if base else None), kind=kind, text=text, lang=lang,
                 mtime=p.stat().st_mtime, order=order)
    if kind == CHAT:
        src.data = _parse_chat(p, text)
    elif kind == TRACE:
        src.data = _parse_trace(text)
    elif kind == TOOL:
        src.data = _parse_tool(p, text)
    return src


def _parse_jsonl_dicts(text: str) -> list[dict]:
    items: list[dict] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict):
            items.append(obj)
    return items


def _parse_trace(text: str) -> list[dict]:
    return _parse_jsonl_dicts(text)


def _parse_chat(p: Path, text: str) -> list[dict]:
    if p.suffix.lower() in (".jsonl", ".ndjson"):
        msgs = _parse_jsonl_dicts(text)
    else:
        try:
            obj = json.loads(text)
        except ValueError:
            return [{"role": "user", "content": text, "ts": None}] if text.strip() else []
        msgs = obj.get("messages", []) if isinstance(obj, dict) else (obj if isinstance(obj, list) else [])
    out = []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        content = m.get("content", "")
        if isinstance(content, list):  # [{"type": "text", "text": ...}, ...]
            content = "\n".join(str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in content)
        out.append({"role": str(m.get("role", "?")), "content": str(content), "ts": m.get("ts") or m.get("timestamp")})
    return out


def _parse_tool(p: Path, text: str) -> list[dict]:
    if p.suffix.lower() in (".jsonl", ".ndjson"):
        items = _parse_jsonl_dicts(text)
    else:
        obj = json.loads(text)
        items = obj if isinstance(obj, list) else [obj]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        output = it.get("output", it.get("result", it.get("stdout", "")))
        if not isinstance(output, str):
            output = json.dumps(output, indent=1, sort_keys=True)
        out.append({"tool": str(it.get("tool") or it.get("command") or "tool"),
                    "args": it.get("args") or it.get("arguments") or {}, "output": output})
    return out


def iter_files(root: Path, excludes: Sequence[str] = ()) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                             and not d.endswith(".egg-info"))
        for fn in sorted(filenames):
            full = Path(dirpath) / fn
            rel = full.relative_to(root).as_posix()
            if fn.startswith(".") or fn.endswith((".pyc", ".min.js", ".lock", ".db", ".sqlite", ".png", ".jpg",
                                                   ".gif", ".pdf", ".zip", ".gz", ".whl")):
                continue
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(fn, pat) for pat in excludes):
                continue
            yield full


def load_sources(paths: Sequence[str | Path], base: str | Path | None = None,
                 excludes: Sequence[str] = ()) -> list[Source]:
    """Load files and directories (recursively). Paths are displayed relative to ``base`` (or to
    the directory argument itself for directory inputs when no base is given)."""
    out: list[Source] = []
    seen: set[str] = set()
    for item in paths:
        p = Path(item)
        if p.is_dir():
            b = Path(base) if base else p
            for f in iter_files(p, excludes):
                key = str(f.resolve())
                if key in seen:
                    continue
                seen.add(key)
                s = load_file(f, b, order=len(out))
                if s is not None:
                    out.append(s)
        elif p.is_file():
            key = str(p.resolve())
            if key in seen:
                continue
            seen.add(key)
            s = load_file(p, base, order=len(out))
            if s is not None:
                out.append(s)
        else:
            raise FileNotFoundError(f"no such file or directory: {item}")
    return out


def source_from_text(text: str, path: str = "<text>", kind: str | None = None, lang: str = "",
                     order: int = 0, mtime: float = 0.0) -> Source:
    """Build a source from an in-memory string (e.g. a tool output captured by an agent)."""
    clean = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if kind is None:
        kind, lang2 = detect_kind(Path(path), clean)
        lang = lang or lang2
    s = Source(path=path, kind=kind, text=clean, lang=lang, order=order, mtime=mtime)
    if kind == CHAT:
        s.data = _parse_chat(Path(path), clean)
    elif kind == TRACE:
        s.data = _parse_trace(clean)
    elif kind == TOOL:
        try:
            parsed = _parse_tool(Path(path), clean)
            s.data = parsed if parsed else [{"tool": path, "args": {}, "output": clean}]
        except ValueError:
            s.data = [{"tool": path, "args": {}, "output": clean}]
    return s
