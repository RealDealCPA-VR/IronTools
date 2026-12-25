"""Compression levels for chunks.

0 ``full``        – verbatim
1 ``stripped``    – comments, docstrings and blank-line runs removed (code); link targets, HTML
                    comments and blank runs removed (docs); repeated lines collapsed (logs/tools)
2 ``signatures``  – code bodies elided with ``...`` (definitions, decorators, first docstring line
                    kept); docs reduced to headings + first sentences; logs to error lines
3 ``summary``     – one line describing the chunk
"""
from __future__ import annotations

import ast
import io
import re
import textwrap
import tokenize

from .chunking import _brace_depths
from .model import CHAT, CODE, DOC, FULL, LOG, SIGNATURES, STRIPPED, SUMMARY, TOOL, TRACE, Chunk

_SENT = re.compile(r"(.+?[.!?])(\s|$)", re.S)
_ERRORISH = re.compile(r"\b(error|exception|traceback|fail(?:ed|ure)?|fatal|panic|critical|warn(?:ing)?|assert)\b", re.I)


def render(chunk: Chunk, level: int) -> str:
    """Text of ``chunk`` at compression ``level`` (never longer than a lower level)."""
    if level <= FULL:
        return chunk.text
    prev = render(chunk, level - 1)
    try:
        if level == STRIPPED:
            out = _stripped(chunk)
        elif level == SIGNATURES:
            out = _signatures(chunk)
        else:
            out = summary_line(chunk)
    except Exception:  # pragma: no cover - compression must never break packing
        out = prev
    if len(out) > len(prev):
        return prev
    return out


# ---------------------------------------------------------------------------------------- level 1

def _collapse_blank(text: str) -> str:
    lines = [l.rstrip() for l in text.split("\n")]
    out = []
    for l in lines:
        if not l.strip() and (not out or not out[-1].strip()):
            continue
        out.append(l)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def _stripped(chunk: Chunk) -> str:
    if chunk.kind == CODE:
        if chunk.lang == "python":
            return strip_python(chunk.text)
        return strip_c_like(chunk.text, hash_comments=chunk.lang in ("bash", "yaml", "toml", "ini", "ruby"))
    if chunk.kind == DOC:
        t = re.sub(r"<!--.*?-->", "", chunk.text, flags=re.S)
        t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)              # images / badges
        t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)           # links -> text
        return _collapse_blank(t)
    if chunk.kind in (LOG, TOOL, TRACE):
        return _collapse_repeats(_collapse_blank(chunk.text))
    if chunk.kind == CHAT:
        return re.sub(r"[ \t]+", " ", _collapse_blank(chunk.text))
    return _collapse_blank(chunk.text)


def _collapse_repeats(text: str) -> str:
    out: list[str] = []
    prev = None
    count = 0
    norm = lambda s: re.sub(r"\d+", "#", s)  # noqa: E731 - lines differing only in numbers count as repeats

    def flush():
        if count > 2:  # collapsing two lines would not save anything
            out.append(f"    … (×{count - 1} similar lines)")
        elif count == 2:
            out.append(last)
    last = ""
    for line in text.split("\n"):
        key = norm(line)
        if key == prev:
            count += 1
            last = line
            continue
        flush()
        out.append(line)
        prev, count, last = key, 1, line
    flush()
    return "\n".join(out)


def _dedent(text: str) -> tuple[str, str]:
    lines = text.split("\n")
    indents = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
    ind = min(indents) if indents else 0
    return textwrap.dedent(text), " " * ind


def _reindent(text: str, ind: str) -> str:
    return "\n".join((ind + l) if l.strip() else l for l in text.split("\n"))


def strip_python(text: str) -> str:
    src, ind = _dedent(text)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return _collapse_blank(re.sub(r"(?m)^\s*#.*$", "", text))
    drop: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and \
                    isinstance(body[0].value.value, str):
                d = body[0]
                if len(body) == 1:
                    continue  # keep a docstring that is the whole body (otherwise the def would be empty)
                start_l = d.lineno
                end_l = d.end_lineno or d.lineno
                node_l = getattr(node, "lineno", 0)
                if start_l <= node_l or body[1].lineno <= end_l:
                    continue  # one-line def/class or same-line statement: do not delete code
                drop.update(range(start_l, end_l + 1))
    lines = src.split("\n")
    comment_cut: dict[int, int] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                comment_cut[tok.start[0]] = tok.start[1]
    except (tokenize.TokenError, IndentationError):
        pass
    out = []
    for i, line in enumerate(lines, 1):
        if i in drop:
            continue
        if i in comment_cut:
            line = line[:comment_cut[i]].rstrip()
            if not line.strip():
                continue
        out.append(line)
    return _reindent(_collapse_blank("\n".join(out)), ind)


def strip_c_like(text: str, hash_comments: bool = False) -> str:
    out = []
    i, n = 0, len(text)
    in_str: str | None = None
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == in_str:
                in_str = None
            i += 1
            continue
        if text.startswith("//", i) and not (i > 0 and text[i - 1] == ":"):  # keep URLs like http://
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if hash_comments and c == "#" and (i == 0 or text[i - 1] in " \t\n"):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "\"'`":
            in_str = c
        out.append(c)
        i += 1
    return _collapse_blank("\n".join(l.rstrip() for l in "".join(out).split("\n")))


# ---------------------------------------------------------------------------------------- level 2

class _Elider(ast.NodeTransformer):
    def _doc_line(self, node) -> list[ast.stmt]:
        doc = ast.get_docstring(node)
        if doc:
            first = doc.strip().split("\n")[0]
            return [ast.Expr(ast.Constant(first))]
        return []

    def visit_FunctionDef(self, node):
        node.body = self._doc_line(node) + [ast.Expr(ast.Constant(Ellipsis))]
        return node

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        keep: list[ast.stmt] = self._doc_line(node)
        for s in node.body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                keep.append(self.visit(s))
            elif isinstance(s, (ast.Assign, ast.AnnAssign)):
                if s.value is not None and len(ast.unparse(s.value)) > 60:
                    s.value = ast.Constant(Ellipsis)
                keep.append(s)
        node.body = keep or [ast.Expr(ast.Constant(Ellipsis))]
        return node


def signatures_python(text: str) -> str:
    src, ind = _dedent(text)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return signatures_braces(text)
    new_body: list[ast.stmt] = []
    for s in tree.body:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            new_body.append(_Elider().visit(s))
        elif isinstance(s, (ast.Import, ast.ImportFrom)):
            new_body.append(s)
        elif isinstance(s, (ast.Assign, ast.AnnAssign)):
            value = s.value
            if value is not None and len(ast.unparse(value)) > 60:
                s.value = ast.Constant(Ellipsis)
            new_body.append(s)
        elif isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str):
            first = s.value.value.strip().split("\n")[0]
            new_body.append(ast.Expr(ast.Constant(first)))
        # other statements (loops, ifs, calls) are dropped at this level
    tree.body = new_body or [ast.Expr(ast.Constant(Ellipsis))]
    return _reindent(ast.unparse(tree), ind)


def signatures_braces(text: str) -> str:
    lines = text.split("\n")
    depths = _brace_depths(text)
    base = min((depths[i] for i, l in enumerate(lines) if l.strip()), default=0)
    first_code = next((l for l in lines if l.strip() and not l.strip().startswith(("//", "/*", "*", "@", "#"))), "")
    container = bool(re.match(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:class|interface|enum|struct|impl|trait|"
                              r"object|namespace|module)\b", first_code)) or first_code.rstrip().endswith(("= {", "({"))
    keep_depth = base + (1 if container else 0)
    out: list[str] = []
    elided = False
    for i, line in enumerate(lines):
        d = depths[i]
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*")):
            continue
        if d <= keep_depth:
            out.append(line.rstrip())
            elided = False
        elif not elided:
            indent = re.match(r"\s*", line).group(0)
            out.append(f"{indent}...")
            elided = True
    return "\n".join(out)


def _first_sentence(text: str, limit: int = 160) -> str:
    t = " ".join(text.split())
    m = _SENT.match(t)
    s = m.group(1) if m else t
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def _signatures(chunk: Chunk) -> str:
    if chunk.kind == CODE:
        if chunk.lang == "python":
            return signatures_python(chunk.text)
        return signatures_braces(chunk.text)
    if chunk.kind == DOC:
        out = []
        in_fence = False
        para: list[str] = []

        def flush():
            if para:
                out.append(_first_sentence(" ".join(para)))
                para.clear()
        for line in chunk.text.split("\n"):
            if re.match(r"^\s*(```|~~~)", line):
                if not in_fence:
                    flush()
                    out.append(line.strip() + " … " + ("```" if "```" in line else "~~~"))
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            if re.match(r"^#{1,6}\s", line) or re.match(r"^(=+|-+)\s*$", line):
                flush()
                if not re.match(r"^(=+|-+)\s*$", line):
                    out.append(line.strip())
                continue
            if not line.strip():
                flush()
                continue
            if re.match(r"^\s*([-*+]|\d+[.)])\s", line):
                flush()
                out.append(line.rstrip()[:120])
                continue
            para.append(line.strip())
        flush()
        return "\n".join(out)
    if chunk.kind == CHAT:
        role, sep, body = chunk.text.partition("] ")
        return f"{role}] {_first_sentence(body, 240)}" if sep else _first_sentence(chunk.text, 240)
    if chunk.kind in (LOG, TOOL, TRACE):
        lines = chunk.text.split("\n")
        keep = [lines[0]] + [l for l in lines[1:-1] if _ERRORISH.search(l)] + ([lines[-1]] if len(lines) > 1 else [])
        out = []
        for l in keep:
            if l not in out:
                out.append(l if len(l) <= 200 else l[:199] + "…")
        return "\n".join(out)
    return "\n".join(_first_sentence(p) for p in re.split(r"\n\s*\n", chunk.text) if p.strip())


# ---------------------------------------------------------------------------------------- level 3

def summary_line(chunk: Chunk) -> str:
    """One line describing the chunk (its location is printed in the packed heading)."""
    if chunk.kind == CODE:
        doc = chunk.meta.get("doc") or ""
        title = chunk.title or chunk.symbol or "code"
        role = chunk.meta.get("role")
        if role == "header":
            names = ", ".join(d for d in chunk.defines[:8] if d != "annotations")
            return f"# {title}" + (f" — {doc}" if doc else "") + (f" (defines {names})" if names else "")
        if role in ("class", "class-header") and chunk.meta.get("methods"):
            return f"# {title} — {doc or 'class'}; methods: {', '.join(chunk.meta['methods'][:10])}"
        return f"# {title}" + (f" — {doc}" if doc else "")
    if chunk.kind == DOC:
        body = "\n".join(l for l in chunk.text.split("\n") if l.strip() and not l.lstrip().startswith("#")
                         and not re.match(r"^(=+|-+)\s*$", l))
        return f"{chunk.title}: {_first_sentence(body, 140)}"
    if chunk.kind == CHAT:
        role, sep, body = chunk.text.partition("] ")
        return f"{role}] {_first_sentence(body, 120)}" if sep else _first_sentence(chunk.text, 120)
    if chunk.kind in (LOG, TOOL, TRACE):
        errs = [l.strip() for l in chunk.text.split("\n") if _ERRORISH.search(l)]
        if errs:
            return f"{len(errs)} error line(s); first: {errs[0][:120]}"
        return _first_sentence(chunk.text.split("\n")[-1], 120)
    return _first_sentence(chunk.text, 140)
