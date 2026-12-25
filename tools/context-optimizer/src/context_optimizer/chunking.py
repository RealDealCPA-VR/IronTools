"""Splitting sources into selectable chunks.

* Python: ``ast``-based — module header (docstring, imports, constants), each top-level function,
  each class (or, for large classes, a class header plus one chunk per method, with the header as a
  required companion). Every code chunk records the import lines it needs.
* Other code: brace/blank-line heuristics that ignore braces inside strings and comments.
* Markdown / reStructuredText: heading sections with their heading path; large sections split by
  paragraphs.
* Chat: one chunk per turn. Logs / text / tool outputs: windows. IronTrace: spans / event windows.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass

from .model import CHAT, CODE, DOC, LOG, TEXT, TOOL, TRACE, Chunk, Source
from .textutil import identifiers
from .tokens import HeuristicEstimator, TokenEstimator


@dataclass
class ChunkOptions:
    max_tokens: int = 350        # split units larger than this when the format allows it
    min_tokens: int = 24         # merge smaller units into neighbours (non-Python code, text)
    log_window: int = 40         # lines per log window
    trace_window: int = 6        # events per trace chunk (when not grouped by span)
    estimator: TokenEstimator | None = None

    def count(self, text: str) -> int:
        return (self.estimator or _DEFAULT_EST).count(text)


_DEFAULT_EST = HeuristicEstimator()


def chunk_source(src: Source, opts: ChunkOptions | None = None) -> list[Chunk]:
    opts = opts or ChunkOptions()
    if src.kind == CODE and src.lang == "python":
        chunks = chunk_python(src, opts)
    elif src.kind == CODE:
        chunks = chunk_braces(src, opts)
    elif src.kind == DOC and src.lang == "markdown":
        chunks = chunk_markdown(src, opts)
    elif src.kind == DOC and src.lang == "rst":
        chunks = chunk_rst(src, opts)
    elif src.kind == CHAT:
        chunks = chunk_chat(src, opts)
    elif src.kind == TRACE:
        chunks = chunk_trace(src, opts)
    elif src.kind == TOOL:
        chunks = chunk_tool(src, opts)
    elif src.kind == LOG:
        chunks = chunk_log(src, opts)
    else:
        chunks = chunk_paragraphs(src, opts, kind=src.kind if src.kind in (DOC, TEXT) else TEXT)
    for i, c in enumerate(chunks):
        c.order = src.order * 10000 + i
        c.meta.setdefault("mtime", src.mtime)
    return chunks


def chunk_sources(sources: list[Source], opts: ChunkOptions | None = None) -> list[Chunk]:
    out: list[Chunk] = []
    seen: set[str] = set()
    for s in sources:
        for c in chunk_source(s, opts):
            if c.id in seen:  # same path given twice
                continue
            seen.add(c.id)
            out.append(c)
    return out


def _line_chunk(src: Source, lines: list[str], start: int, end: int, kind: str, title: str = "", **kw) -> Chunk:
    text = "\n".join(lines[start - 1:end])
    return Chunk(id=f"{src.path}#L{start}-{end}", source=src.path, kind=kind, text=text, lang=src.lang,
                 start_line=start, end_line=end, title=title, **kw)


# ---------------------------------------------------------------------------------------- python

def _import_bindings(node: ast.AST) -> list[str]:
    names = []
    if isinstance(node, ast.Import):
        for a in node.names:
            names.append(a.asname or a.name.split(".")[0])
    elif isinstance(node, ast.ImportFrom):
        for a in node.names:
            if a.name != "*":
                names.append(a.asname or a.name)
    return names


def _locals_of(node: ast.AST) -> set[str]:
    """Parameters and assigned names inside function bodies (they are not dependencies)."""
    out: set[str] = set()
    for fn in ast.walk(node):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = fn.args
            out |= {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
            out |= {x.arg for x in (a.vararg, a.kwarg) if x is not None}
            for n in ast.walk(fn):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    out.add(n.id)
                elif isinstance(n, ast.ExceptHandler) and n.name:
                    out.add(n.name)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    out.update(_import_bindings(n))
    return out


def _names_used(node: ast.AST) -> set[str]:
    used: set[str] = set()
    local = _locals_of(node)
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            if n.id not in local:
                used.add(n.id)
        elif isinstance(n, ast.Attribute):
            used.add(n.attr)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.isidentifier():
            used.add(n.value)  # string annotations / forward references
    return used


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    try:
        args = ast.unparse(node.args)
    except Exception:  # pragma: no cover
        args = "..."
    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix} {node.name}({args}){ret}"


def _start(node: ast.AST) -> int:
    decos = getattr(node, "decorator_list", [])
    return min([node.lineno] + [d.lineno for d in decos])  # type: ignore[attr-defined]


def _iter_module_imports(stmts: list[ast.stmt]):
    """Yield module-level import nodes (including inside top-level if/try/with, excluding defs/classes)."""
    for node in stmts:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
            for attr in ("body", "orelse", "finalbody"):
                sub = getattr(node, attr, None)
                if sub:
                    yield from _iter_module_imports(sub)
            for handler in getattr(node, "handlers", ()):
                yield from _iter_module_imports(handler.body)


def chunk_python(src: Source, opts: ChunkOptions) -> list[Chunk]:
    text = src.text
    if not text.strip():
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return chunk_braces(src, opts)
    lines = text.split("\n")
    nlines = len(lines)
    imports: list[tuple[list[str], str]] = []  # (bound names, source line(s))
    for node in _iter_module_imports(tree.body):
        seg = "\n".join(lines[node.lineno - 1:(node.end_lineno or node.lineno)])
        imports.append((_import_bindings(node), seg.strip()))

    def needed_imports(used: set[str]) -> list[str]:
        out = []
        for names, seg in imports:
            if any(n in used for n in names) and seg not in out:
                out.append(seg)
        return out

    chunks: list[Chunk] = []
    pending: list[ast.stmt] = []  # contiguous non-def statements

    def leading_comment_start(start: int, min_line: int = 1) -> int:
        k = start - 1
        while k >= min_line and lines[k - 1].lstrip().startswith("#"):
            k -= 1
        return k + 1 if k < start - 1 else start

    def flush_pending(is_header: bool) -> None:
        if not pending:
            return
        start = 1 if is_header else _start(pending[0])
        end = max(getattr(s, "end_lineno", s.lineno) or s.lineno for s in pending)
        defines = []
        used: set[str] = set()
        for s in pending:
            if isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = s.targets if isinstance(s, ast.Assign) else [s.target]
                for t in targets:
                    for n in ast.walk(t):
                        if isinstance(n, ast.Name):
                            defines.append(n.id)
            if not isinstance(s, (ast.Import, ast.ImportFrom)):
                used |= _names_used(s)
        title = "module header" if is_header else (lines[pending[0].lineno - 1].strip()[:80])
        c = _line_chunk(src, lines, start, end, CODE, title=title, symbol="<module>" if is_header else "",
                        defines=sorted(set(defines)), uses=sorted(used - set(defines)))
        c.meta["role"] = "header" if is_header else "module-code"
        c.meta["imports"] = [] if is_header else needed_imports(used)
        if is_header:
            doc = ast.get_docstring(tree)
            c.meta["doc"] = (doc or "").strip().split("\n")[0]
        chunks.append(c)
        pending.clear()

    first_def_seen = False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            flush_pending(is_header=not first_def_seen)
            first_def_seen = True
            prev_end = chunks[-1].end_line if chunks else 0
            chunks.extend(_python_def(src, lines, node, opts, needed_imports,
                                      lambda ln, lo=prev_end + 1: leading_comment_start(ln, lo)))
        else:
            pending.append(node)
    flush_pending(is_header=not first_def_seen)
    if not chunks and nlines:
        chunks.append(_line_chunk(src, lines, 1, nlines, CODE, title="module"))
    return chunks


def _python_def(src: Source, lines: list[str], node, opts: ChunkOptions, needed_imports, comment_start) -> list[Chunk]:
    start = comment_start(_start(node))
    end = node.end_lineno or node.lineno
    used = _names_used(node)
    doc = (ast.get_docstring(node) or "").strip().split("\n")[0]
    if isinstance(node, ast.ClassDef):
        bases = [ast.unparse(b) for b in node.bases]
        title = f"class {node.name}" + (f"({', '.join(bases)})" if bases else "")
    else:
        title = _signature(node)
    whole = _line_chunk(src, lines, start, end, CODE, title=title, symbol=node.name, defines=[node.name],
                        uses=sorted(used - {node.name}))
    whole.meta.update({"role": "class" if isinstance(node, ast.ClassDef) else "function", "doc": doc,
                       "imports": needed_imports(used)})
    if not isinstance(node, ast.ClassDef) or opts.count(whole.text) <= opts.max_tokens:
        if isinstance(node, ast.ClassDef):
            whole.defines += [f"{node.name}.{m.name}" for m in node.body
                              if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
            whole.meta["methods"] = [m.name for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
        return [whole]
    # large class: header + one chunk per method
    methods = [m for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if not methods:
        return [whole]
    first_method_line = comment_start(_start(methods[0]))
    header_end = first_method_line - 1
    while header_end > start and not lines[header_end - 1].strip():
        header_end -= 1
    other = [s for s in node.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    header_used = set().union(*(_names_used(s) for s in other)) if other else set()
    header_used |= set().union(*(_names_used(b) for b in node.bases)) if node.bases else set()
    hdr_lines = lines[start - 1:header_end]
    # class-level statements after the first method stay in the header text
    for s in other:
        if s.lineno > header_end:
            hdr_lines += [""] + lines[s.lineno - 1:(s.end_lineno or s.lineno)]
    header = Chunk(id=f"{src.path}#L{start}-{header_end}", source=src.path, kind=CODE, text="\n".join(hdr_lines),
                   lang=src.lang, start_line=start, end_line=header_end, title=title + " (header)", symbol=node.name,
                   defines=[node.name], uses=sorted(header_used - {node.name}))
    header.meta.update({"role": "class-header", "doc": doc, "imports": needed_imports(header_used),
                        "methods": [m.name for m in methods]})
    out = [header]
    for m in methods:
        ms = comment_start(_start(m))
        me = m.end_lineno or m.lineno
        mused = _names_used(m)
        c = _line_chunk(src, lines, ms, me, CODE, title=f"{node.name}: {_signature(m)}",
                        symbol=f"{node.name}.{m.name}", defines=[f"{node.name}.{m.name}", m.name],
                        uses=sorted(mused - {m.name}), companions=[header.id])
        c.meta.update({"role": "method", "class": node.name, "doc": (ast.get_docstring(m) or "").strip().split("\n")[0],
                       "imports": needed_imports(mused)})
        out.append(c)
    return out


# ---------------------------------------------------------------------------------------- brace languages

_DECL_PATTERNS = [
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),                      # go
    re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)"),     # rust
    re.compile(r"^\s*(?:pub\s+)?(?:struct|enum|trait|impl)\s+(?:<[^>]*>\s*)?([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:public|private|protected|static|final|abstract|\s)*\s*[\w<>\[\],\s]+?\s+([A-Za-z_]\w*)\s*\([^;]*$"),
    re.compile(r"^\s*def\s+([A-Za-z_]\w*)"),                                          # ruby / python fallback
]
_IMPORT_LINE = re.compile(r"^\s*(?:import\b|from\s+\S+\s+import\b|export\s+\*?\s*\{?.*\bfrom\b|#include\b|use\s+|using\s+|package\s+|"
                          r"(?:const|let|var)\s+.*=\s*require\()")


def _brace_depths(text: str) -> list[int]:
    """Brace depth at the *start* of each line, ignoring braces in strings and comments."""
    depths = []
    depth = 0
    i = 0
    n = len(text)
    in_str: str | None = None
    in_block = False
    tmpl_stack: list[int] = []
    depths.append(0)
    while i < n:
        c = text[i]
        if c == "\n":
            depths.append(max(depth, 0))
            i += 1
            if in_str in ('"', "'"):
                in_str = None  # unterminated string ends at newline
            continue
        if in_block:
            if text.startswith("*/", i):
                in_block = False
                i += 2
            else:
                i += 1
            continue
        if in_str:
            if c == "\\":
                if i + 1 < n and text[i + 1] == "\n":
                    depths.append(max(depth, 0))
                i += 2
                continue
            if in_str == "`" and text.startswith("${", i):
                tmpl_stack.append(depth)
                depth += 1
                in_str = None
                i += 2
                continue
            if c == in_str:
                in_str = None
            i += 1
            continue
        if text.startswith("//", i) or (c == "#" and (i == 0 or text[i - 1] in " \t\n")
                                         and not text.startswith("#{", i)):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            in_block = True
            i += 2
            continue
        if c in "\"'`":
            in_str = c
        elif c in "{([":
            depth += 1
        elif c in "})]":
            depth -= 1
            if tmpl_stack and depth == tmpl_stack[-1] and c == "}":
                tmpl_stack.pop()
                in_str = "`"
        i += 1
    return depths


def _decl_name(line: str) -> str:
    for pat in _DECL_PATTERNS:
        m = pat.match(line)
        if m and m.group(1) not in ("if", "for", "while", "switch", "return", "catch", "else", "new"):
            return m.group(1)
    return ""


def chunk_braces(src: Source, opts: ChunkOptions, depth_split: int = 0) -> list[Chunk]:
    lines = src.text.split("\n")
    depths = _brace_depths(src.text)
    n = len(lines)
    # segments: runs of lines separated by blank lines at depth == depth_split
    segs: list[list[int]] = []
    cur: list[int] = []
    for i in range(n):
        line = lines[i]
        blank = not line.strip()
        at_top = depths[i] <= depth_split
        if blank and at_top:
            if cur:
                segs.append(cur)
                cur = []
            continue
        # a new top-level declaration right after a closing line also starts a segment
        if cur and at_top and _decl_name(line) and depths[cur[-1]] <= depth_split and \
                lines[cur[-1]].strip().endswith(("}", ";")) and not lines[cur[-1]].strip().startswith(("//", "/*", "*")):
            segs.append(cur)
            cur = []
        cur.append(i)
    if cur:
        segs.append(cur)
    # merge: comment-only segments attach to the next; small segments merge into neighbours
    merged: list[list[int]] = []
    carry: list[int] = []
    for seg in segs:
        body = [lines[i].strip() for i in seg]
        if all(b.startswith(("//", "/*", "*", "#")) or not b for b in body):
            carry += seg
            continue
        merged.append(carry + seg)
        carry = []
    if carry:
        if merged:
            merged[-1] += carry
        else:
            merged.append(carry)
    final: list[list[int]] = []
    for seg in merged:
        txt = "\n".join(lines[i] for i in seg)
        is_import = all(_IMPORT_LINE.match(lines[i]) or not lines[i].strip() for i in seg)
        if final and opts.count(txt) < opts.min_tokens and not _decl_name_in(lines, seg) and not is_import:
            final[-1] = final[-1] + seg
        else:
            final.append(seg)
    import_lines = [lines[i].strip() for i in range(n) if _IMPORT_LINE.match(lines[i]) and depths[i] == 0]
    chunks: list[Chunk] = []
    for seg in final:
        s, e = seg[0] + 1, seg[-1] + 1
        text = "\n".join(lines[s - 1:e])
        is_import = all(_IMPORT_LINE.match(lines[i]) or not lines[i].strip() for i in seg)
        name = _decl_name_in(lines, seg)
        first = next((lines[i].strip() for i in seg if lines[i].strip() and
                      not lines[i].strip().startswith(("//", "/*", "*", "#", "@"))), lines[seg[0]].strip())
        defines = sorted({d for d in (_decl_name(lines[i]) for i in seg if depths[i] <= depth_split) if d})
        used = identifiers(text)
        if opts.count(text) > opts.max_tokens and depth_split == 0 and not is_import and len(seg) > 6:
            sub = _split_block(src, lines, depths, seg, opts, name or first[:60], import_lines)
            if sub:
                chunks.extend(sub)
                continue
        c = Chunk(id=f"{src.path}#L{s}-{e}", source=src.path, kind=CODE, text=text, lang=src.lang, start_line=s,
                  end_line=e, title="imports" if is_import else first[:100], symbol=name, defines=defines,
                  uses=sorted(used - {d.lower() for d in defines}))
        c.meta["role"] = "header" if is_import else "block"
        c.meta["imports"] = [] if is_import else [ln for ln in import_lines if identifiers(ln) & used - {"import", "from", "require"}]
        chunks.append(c)
    return chunks


def _decl_name_in(lines: list[str], seg: list[int]) -> str:
    for i in seg:
        stripped = lines[i].strip()
        if stripped.startswith(("//", "/*", "*", "#", "@")) or not stripped:
            continue
        return _decl_name(lines[i])
    return ""


def _split_block(src: Source, lines, depths, seg: list[int], opts: ChunkOptions, name: str,
                 import_lines: list[str] = ()) -> list[Chunk]:
    """Split a large top-level block (class, long function) at blank lines one level deeper."""
    parts: list[list[int]] = []
    cur: list[int] = []
    for i in seg:
        if not lines[i].strip() and depths[i] == 1:
            if cur:
                parts.append(cur)
                cur = []
            continue
        cur.append(i)
    if cur:
        parts.append(cur)
    if len(parts) < 2:
        return []
    header = parts[0]
    hs, he = header[0] + 1, header[-1] + 1
    head_text = "\n".join(lines[hs - 1:he])
    head_used = identifiers(head_text)
    head = Chunk(id=f"{src.path}#L{hs}-{he}", source=src.path, kind=CODE, text=head_text,
                 lang=src.lang, start_line=hs, end_line=he, title=f"{lines[header[0]].strip()[:80]} (header)",
                 symbol=name, defines=[name] if name else [], uses=sorted(head_used))
    head.meta["role"] = "class-header"
    head.meta["imports"] = [ln for ln in import_lines if identifiers(ln) & head_used - {"import", "from", "require"}]
    # the closing line(s) of the block belong to the last part
    out = [head]
    for p in parts[1:]:
        s, e = p[0] + 1, p[-1] + 1
        text = "\n".join(lines[s - 1:e])
        member = ""
        for i in p:
            m = re.match(r"^\s*(?:(?:public|private|protected|static|async|readonly|get|set|override)\s+)*"
                         r"([A-Za-z_$#][\w$]*)\s*(?:<[^>]*>)?\s*[(=:]", lines[i])
            if m and m.group(1) not in ("if", "for", "while", "switch", "return", "catch"):
                member = m.group(1)
                break
        used = identifiers(text)
        c = Chunk(id=f"{src.path}#L{s}-{e}", source=src.path, kind=CODE, text=text, lang=src.lang, start_line=s,
                  end_line=e, title=f"{name}.{member}" if member else text.strip().split("\n")[0][:80],
                  symbol=f"{name}.{member}" if member and name else member,
                  defines=[x for x in (f"{name}.{member}" if name and member else "", member) if x],
                  uses=sorted(used), companions=[head.id])
        c.meta["role"] = "method"
        c.meta["imports"] = [ln for ln in import_lines if identifiers(ln) & used - {"import", "from", "require"}]
        out.append(c)
    return out


# ---------------------------------------------------------------------------------------- documents

_ATX = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def chunk_markdown(src: Source, opts: ChunkOptions) -> list[Chunk]:
    lines = src.text.split("\n")
    heads: list[tuple[int, int, str]] = []  # (line index, level, title)
    in_fence = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _ATX.match(line)
        if m:
            heads.append((i, len(m.group(1)), m.group(2)))
        elif i + 1 < len(lines) and line.strip() and re.match(r"^(=+|-+)\s*$", lines[i + 1]) and \
                not line.lstrip().startswith(("-", "*", ">", "|")):
            heads.append((i, 1 if lines[i + 1].strip()[0] == "=" else 2, line.strip()))
    sections: list[tuple[int, int, list[str]]] = []
    stack: list[tuple[int, str]] = []
    if not heads or heads[0][0] > 0:
        end = heads[0][0] if heads else len(lines)
        if any(l.strip() for l in lines[:end]):
            sections.append((0, end, ["(preamble)"]))
    for k, (i, level, title) in enumerate(heads):
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        sections.append((i, end, [t for _, t in stack]))
    out: list[Chunk] = []
    for s, e, path in sections:
        while e > s + 1 and not lines[e - 1].strip():
            e -= 1
        text = "\n".join(lines[s:e])
        title = " > ".join(path)
        if opts.count(text) > opts.max_tokens:
            out.extend(_windows_by_blank(src, lines, s, e, opts, DOC, title))
        else:
            c = _line_chunk(src, lines, s + 1, e, DOC, title=title)
            c.meta["heading"] = path[-1]
            c.symbol = path[-1]
            out.append(c)
    return out


def chunk_rst(src: Source, opts: ChunkOptions) -> list[Chunk]:
    lines = src.text.split("\n")
    heads = []
    for i in range(len(lines) - 1):
        t, u = lines[i], lines[i + 1]
        if t.strip() and re.match(r"^([=\-~^\"'`#*+])\1{2,}\s*$", u) and len(u.strip()) >= len(t.strip()) and \
                not re.match(r"^([=\-~^\"'`#*+])\1{2,}\s*$", t):
            heads.append(i)
    starts = ([0] if not heads or heads[0] > 0 else []) + heads
    out = []
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else len(lines)
        while e > s + 1 and not lines[e - 1].strip():
            e -= 1
        title = lines[s].strip() if s in heads else "(preamble)"
        text = "\n".join(lines[s:e])
        if not text.strip():
            continue
        if opts.count(text) > opts.max_tokens:
            out.extend(_windows_by_blank(src, lines, s, e, opts, DOC, title))
        else:
            c = _line_chunk(src, lines, s + 1, e, DOC, title=title)
            c.symbol = title
            out.append(c)
    return out


def _windows_by_blank(src: Source, lines: list[str], s: int, e: int, opts: ChunkOptions, kind: str,
                      title: str) -> list[Chunk]:
    """Group paragraphs (blank-line separated, fences kept whole) into windows under max_tokens."""
    paras: list[tuple[int, int]] = []
    i = s
    in_fence = False
    start = None
    while i < e:
        line = lines[i]
        if _FENCE.match(line):
            in_fence = not in_fence
        if not line.strip() and not in_fence:
            if start is not None:
                paras.append((start, i))
                start = None
        elif start is None:
            start = i
        i += 1
    if start is not None:
        paras.append((start, e))
    out: list[Chunk] = []
    cur_s = cur_e = None
    part = 1
    for ps, pe in paras:
        if cur_s is None:
            cur_s, cur_e = ps, pe
            continue
        cand = "\n".join(lines[cur_s:pe])
        if opts.count(cand) > opts.max_tokens:
            out.append(_line_chunk(src, lines, cur_s + 1, cur_e, kind, title=f"{title} (part {part})"))
            part += 1
            cur_s, cur_e = ps, pe
        else:
            cur_e = pe
    if cur_s is not None:
        out.append(_line_chunk(src, lines, cur_s + 1, cur_e, kind, title=f"{title} (part {part})" if part > 1 else title))
    for c in out:
        c.symbol = title.split(" > ")[-1]
    return out


def chunk_paragraphs(src: Source, opts: ChunkOptions, kind: str = TEXT) -> list[Chunk]:
    lines = src.text.split("\n")
    if not src.text.strip():
        return []
    return _windows_by_blank(src, lines, 0, len(lines), opts, kind, src.path.rsplit("/", 1)[-1])


# ---------------------------------------------------------------------------------------- chat / logs / tools / traces

def chunk_chat(src: Source, opts: ChunkOptions) -> list[Chunk]:
    msgs = src.data or []
    out = []
    n = len(msgs)
    for i, m in enumerate(msgs):
        content = m["content"]
        text = f"[{m['role']}] {content}"
        c = Chunk(id=f"{src.path}#turn-{i + 1}", source=src.path, kind=CHAT, text=text, lang="chat",
                  title=f"{m['role']} turn {i + 1}", recency=(i + 1) / n if n else 0.0)
        c.meta.update({"role": m["role"], "turn": i + 1})
        if opts.count(text) > opts.max_tokens * 2:
            # very long turns: keep the turn as one chunk but note it for compression
            c.meta["long"] = True
        out.append(c)
    return out


_ERRORISH = re.compile(r"\b(error|exception|traceback|fail(?:ed|ure)?|fatal|panic|critical|warn(?:ing)?)\b", re.I)


_CONTINUATION = re.compile(r"^(\s|Traceback|During handling|The above exception|\w+(Error|Exception|Exit)\b:?)")


def chunk_log(src: Source, opts: ChunkOptions) -> list[Chunk]:
    """Log windows built from *entries* (a line plus its continuation lines such as tracebacks).

    Runs of warning/error entries become their own window (with one entry of leading context),
    so an incident is never split across chunks and stays small; quiet stretches are grouped into
    windows of ``log_window`` lines / ``max_tokens``.
    """
    if not src.text.strip():
        return []
    lines = src.text.rstrip("\n").split("\n")
    n = len(lines)
    entries: list[tuple[int, int]] = []  # [start, end) line indexes
    for i, line in enumerate(lines):
        if entries and i > 0 and line.strip() and _CONTINUATION.match(line):
            entries[-1] = (entries[-1][0], i + 1)
        else:
            entries.append((i, i + 1))
    noisy = [bool(_ERRORISH.search("\n".join(lines[a:b]))) for a, b in entries]
    windows: list[tuple[int, int]] = []
    k = 0
    budget = max(64, opts.max_tokens // 2)
    while k < len(entries):
        if noisy[k]:
            j = k
            while j + 1 < len(entries) and noisy[j + 1]:
                j += 1
            start = entries[k - 1][0] if k > 0 and windows and windows[-1][1] > entries[k - 1][0] else entries[k][0]
            if windows and windows[-1][1] > start:  # take the context line from the previous window
                prev_s, _ = windows[-1]
                if start > prev_s:
                    windows[-1] = (prev_s, start)
                else:
                    windows.pop()
            windows.append((start, entries[j][1]))
            k = j + 1
            continue
        a = entries[k][0]
        b = entries[k][1]
        j = k
        while j + 1 < len(entries) and not noisy[j + 1] and (entries[j + 1][1] - a) <= opts.log_window and \
                opts.count("\n".join(lines[a:entries[j + 1][1]])) <= budget:
            j += 1
            b = entries[j][1]
        windows.append((a, b))
        k = j + 1
    out = []
    for a, b in windows:
        text = "\n".join(lines[a:b])
        errs = len(_ERRORISH.findall(text))
        c = _line_chunk(src, lines, a + 1, b, LOG, title=f"log lines {a + 1}-{b}" + (" (errors)" if errs else ""))
        c.recency = b / n
        c.meta["errors"] = errs
        out.append(c)
    return out


def chunk_tool(src: Source, opts: ChunkOptions) -> list[Chunk]:
    items = src.data or []
    out = []
    n = len(items)
    for k, it in enumerate(items):
        args = json.dumps(it.get("args") or {}, sort_keys=True)
        head = f"$ {it['tool']} {args if args != '{}' else ''}".rstrip()
        body = it["output"]
        text = f"{head}\n{body}"
        c = Chunk(id=f"{src.path}#item-{k + 1}", source=src.path, kind=TOOL, text=text, lang="text",
                  title=head[:100], recency=(k + 1) / n if n else 0.0)
        c.meta["errors"] = len(_ERRORISH.findall(body))
        out.append(c)
    return out


def _event_text(ev: dict) -> str:
    d = ev.get("data") or {}
    t = ev.get("type", "?")
    seq = ev.get("seq", "?")

    def short(v, n=1200):
        s = v if isinstance(v, str) else json.dumps(v, sort_keys=True, default=str)
        return s if len(s) <= n else s[:n] + " …"
    if t == "run_start":
        return f"[{seq}] run_start goal: {d.get('goal', '')} agent={d.get('agent', '')} inputs={short(d.get('inputs', {}))}"
    if t == "decision":
        return f"[{seq}] decision: {d.get('thought', '')}" + (f" -> {d.get('chosen')}" if d.get("chosen") else "")
    if t == "llm_call":
        return f"[{seq}] llm_call {d.get('model', '')}\n  prompt: {short(d.get('prompt', ''))}\n  response: {short(d.get('response', ''))}"
    if t == "tool_call":
        return f"[{seq}] tool_call {d.get('tool', '')} {short(d.get('args', {}))}"
    if t == "tool_result":
        status = "ok" if d.get("ok", True) else "FAILED"
        err = f" error: {d.get('error')}" if d.get("error") else ""
        return f"[{seq}] tool_result {status}{err}\n  output: {short(d.get('output', ''))}"
    if t == "state_change":
        return f"[{seq}] state_change {d.get('key', '')}: {short(d.get('before'), 200)} -> {short(d.get('after'), 200)}"
    if t == "observation":
        return f"[{seq}] observation from {d.get('source', '')}: {short(d.get('content', ''))}"
    if t == "error":
        return f"[{seq}] ERROR {d.get('kind', '')}: {d.get('message', '')}" + (
            f"\n  {short(d.get('traceback'), 800)}" if d.get("traceback") else "")
    if t == "run_end":
        return f"[{seq}] run_end status={d.get('status', '')} outcome={short(d.get('outcome'), 300)} {d.get('summary', '')}"
    return f"[{seq}] {t}: {short(d, 400)}"


def _seq_num(ev: dict) -> int:
    v = ev.get("seq", 0)
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def chunk_trace(src: Source, opts: ChunkOptions) -> list[Chunk]:
    events = sorted((e for e in (src.data or []) if isinstance(e, dict)), key=_seq_num)
    if not events:
        return []
    groups: list[list[dict]] = []
    by_span: dict[str, list[dict]] = {}
    loose: list[dict] = []
    for ev in events:
        sid = ev.get("span_id")
        if ev.get("type") in ("run_start", "run_end"):
            if loose:
                groups.append(loose)
                loose = []
            groups.append([ev])
        elif sid:
            if loose:
                groups.append(loose)
                loose = []
            if sid not in by_span:
                by_span[sid] = []
                groups.append(by_span[sid])
            by_span[sid].append(ev)
        else:
            loose.append(ev)
            if len(loose) >= opts.trace_window:
                groups.append(loose)
                loose = []
    if loose:
        groups.append(loose)
    run_id = events[0].get("run_id", "run")
    last_seq = max((_seq_num(e) for e in events), default=1)
    if last_seq <= 0:
        last_seq = 1
    out = []
    for g in groups:
        a, b = _seq_num(g[0]), _seq_num(g[-1])
        text = "\n".join(_event_text(e) for e in g)
        types = sorted({str(e.get("type", "?")) for e in g})
        c = Chunk(id=f"{src.path}#seq-{a}-{b}", source=src.path, kind=TRACE, text=text, lang="irontrace",
                  title=f"run {run_id} seq {a}-{b} ({', '.join(types)})", recency=max(0.0, b / last_seq))
        c.meta.update({"run_id": run_id, "types": types,
                       "errors": sum(1 for e in g if e.get("type") == "error" or
                                     (e.get("type") == "tool_result" and not (e.get("data") or {}).get("ok", True)))})
        if g[0].get("type") == "run_start":
            c.meta["role"] = "header"
        tools = [str(t) for e in g if e.get("type") == "tool_call"
                 for t in [(e.get("data") or {}).get("tool")] if t]
        if tools:
            c.symbol = tools[0]
            c.uses = sorted(set(tools))  # the run invoked these tools: they are dependencies, not definitions
        out.append(c)
    return out
