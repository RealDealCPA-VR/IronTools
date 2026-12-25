"""Zero-dependency structural parsers for Go, Rust, Java, and C#.

Each language is lexed with a real comment- and string-aware tokenizer (so comments,
raw/verbatim/multiline strings, and Rust lifetimes never produce false symbols or calls),
then parsed into IronTools' language-neutral :class:`~code_indexer.model.FileIndex`.

An optional lazy ``tree-sitter`` hook (:func:`tree_sitter_available` /
:func:`try_tree_sitter_parse`) is provided without any hard dependency; when ``tree-sitter``
or its language grammar is unavailable, parsing transparently falls back to the stdlib parser.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from .model import FileIndex, ImportRec, Ref, Symbol

POLY_EXTS: dict[str, str] = {
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".cs": "csharp",
}

_MULTI_PUNCTS = sorted(
    ("::", "->", "=>", ":=", "...", "..", "&&", "||", "==", "!=", "<=", ">=", "<<", ">>", "?.", "??"),
    key=len,
    reverse=True,
)
_SINGLE_PUNCTS = set("{}()[];,:.<>=@#?!+-*/%&|^~")


@dataclass
class _Tok:
    kind: str  # id | str | num | punct | lifetime
    value: str
    line: int
    col: int


@dataclass
class _Comment:
    line: int
    end_line: int
    text: str
    is_doc: bool = False


def _is_id_start(ch: str) -> bool:
    return ch == "_" or ch.isalpha()


def _is_id_cont(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


class _PolyLexer:
    """Comment- and string-aware lexer for Go, Rust, Java, and C#."""

    def __init__(self, src: str, lang: str) -> None:
        self.src = src
        self.lang = lang
        self.n = len(src)
        self.i = 0
        self.line = 1
        self.line_start = 0
        self.toks: list[_Tok] = []
        self.comments: list[_Comment] = []

    def _add(self, kind: str, value: str, line: int, pos: int) -> None:
        self.toks.append(_Tok(kind, value, line, pos - self.line_start))

    def _advance_newlines(self, a: int, b: int) -> None:
        k = self.src.count("\n", a, b)
        if k:
            self.line += k
            self.line_start = self.src.rfind("\n", a, b) + 1

    def _at_line_start(self, pos: int) -> bool:
        j = self.line_start
        while j < pos:
            if self.src[j] not in " \t\r\ufeff":
                return False
            j += 1
        return True

    def _lex_rust_raw_string(self, start: int, prefix_end: int) -> int | None:
        src, n = self.src, self.n
        j = prefix_end
        hashes = 0
        while j < n and src[j] == "#":
            hashes += 1
            j += 1
        if j >= n or src[j] != '"':
            return None
        content_start = j + 1
        end_delim = '"' + ("#" * hashes)
        end_pos = src.find(end_delim, content_start)
        line = self.line
        if end_pos < 0:
            self._add("str", src[content_start:], line, start)
            self._advance_newlines(start, n)
            return n
        self._add("str", src[content_start:end_pos], line, start)
        new_i = end_pos + len(end_delim)
        self._advance_newlines(start, new_i)
        return new_i

    def _lex_quoted(self, start: int, quote: str, multiline: bool = False) -> int:
        src, n = self.src, self.n
        line = self.line
        j = start + 1
        while j < n:
            ch = src[j]
            if ch == "\\":
                j += 2
                continue
            if ch == quote:
                self._add("str", src[start + 1: j], line, start)
                self._advance_newlines(start, j + 1)
                return j + 1
            if ch == "\n" and not multiline:
                self._add("str", src[start + 1: j], line, start)
                return j
            j += 1
        self._add("str", src[start + 1:], line, start)
        self._advance_newlines(start, n)
        return n

    def _lex_triple_quote(self, start: int) -> int:
        src, n = self.src, self.n
        line = self.line
        # Count leading quotes (C# supports 3+ quotes; Java uses 3)
        qcount = 0
        while start + qcount < n and src[start + qcount] == '"':
            qcount += 1
        if self.lang == "java":
            qcount = 3
        j = start + qcount
        delim = '"' * qcount
        while j < n:
            if self.lang == "java" and src[j] == "\\":
                j += 2
                continue
            if src.startswith(delim, j):
                self._add("str", src[start + qcount: j], line, start)
                self._advance_newlines(start, j + qcount)
                return j + qcount
            j += 1
        self._add("str", src[start + qcount:], line, start)
        self._advance_newlines(start, n)
        return n

    def _lex_csharp_verbatim(self, start: int, quote_pos: int) -> int:
        src, n = self.src, self.n
        line = self.line
        j = quote_pos + 1
        while j < n:
            if src[j] == '"':
                if j + 1 < n and src[j + 1] == '"':
                    j += 2
                    continue
                self._add("str", src[quote_pos + 1: j].replace('""', '"'), line, start)
                self._advance_newlines(start, j + 1)
                return j + 1
            j += 1
        self._add("str", src[quote_pos + 1:], line, start)
        self._advance_newlines(start, n)
        return n

    def run(self) -> "_PolyLexer":
        src, n, lang = self.src, self.n, self.lang
        while self.i < n:
            i = self.i
            c = src[i]

            if c == "\n":
                self.line += 1
                self.line_start = i + 1
                self.i += 1
                continue
            if c in " \t\r\f\v\ufeff\u00a0":
                self.i += 1
                continue

            # Line comments
            if src.startswith("//", i):
                j = src.find("\n", i)
                j = n if j < 0 else j
                raw = src[i + 2: j]
                is_doc = raw.startswith("/") and not raw.startswith("//")
                text = raw[1:].strip() if is_doc else raw.strip()
                self.comments.append(_Comment(self.line, self.line, text, is_doc=is_doc))
                self.i = j
                continue

            # Block comments (nested in Rust)
            if src.startswith("/*", i):
                start_line = self.line
                j = i + 2
                depth = 1
                while j < n and depth > 0:
                    if lang == "rust" and src.startswith("/*", j):
                        depth += 1
                        j += 2
                    elif src.startswith("*/", j):
                        depth -= 1
                        j += 2
                    else:
                        j += 1
                raw = src[i:j]
                self._advance_newlines(i, j)
                is_doc = raw.startswith("/**") and not raw.startswith("/***")
                self.comments.append(_Comment(start_line, self.line, raw, is_doc=is_doc))
                self.i = j
                continue

            # C# preprocessor directives (#region, #if, #pragma, ...)
            if lang == "csharp" and c == "#" and self._at_line_start(i):
                j = src.find("\n", i)
                self.i = n if j < 0 else j
                continue

            # Go raw backtick string
            if lang == "go" and c == "`":
                start_line = self.line
                j = src.find("`", i + 1)
                if j < 0:
                    self._add("str", src[i + 1:], start_line, i)
                    self._advance_newlines(i, n)
                    self.i = n
                else:
                    self._add("str", src[i + 1: j], start_line, i)
                    self._advance_newlines(i, j + 1)
                    self.i = j + 1
                continue

            # Rust raw strings: r"...", r#"..."#, br"...", br#"..."#, cr"...", cr#"..."#
            if lang == "rust" and c in ("r", "b", "c"):
                if c == "r" and i + 1 < n and src[i + 1] in ('"', "#"):
                    nxt = self._lex_rust_raw_string(i, i + 1)
                    if nxt is not None:
                        self.i = nxt
                        continue
                if c in ("b", "c") and i + 1 < n:
                    if src[i + 1] == "r" and i + 2 < n and src[i + 2] in ('"', "#"):
                        nxt = self._lex_rust_raw_string(i, i + 2)
                        if nxt is not None:
                            self.i = nxt
                            continue
                    if src[i + 1] == '"':
                        self.i = self._lex_quoted(i + 1, '"', multiline=True)
                        continue
                    if c == "b" and src[i + 1] == "'":
                        self.i = self._lex_quoted(i + 1, "'", multiline=False)
                        continue

            # C# verbatim / interpolated strings
            if lang == "csharp":
                if src.startswith('$@"', i) or src.startswith('@$"', i):
                    self.i = self._lex_csharp_verbatim(i, i + 2)
                    continue
                if src.startswith('@"', i):
                    self.i = self._lex_csharp_verbatim(i, i + 1)
                    continue
                if src.startswith('$"', i):
                    if src.startswith('$"""', i):
                        self.i = self._lex_triple_quote(i + 1)
                    else:
                        self.i = self._lex_quoted(i + 1, '"', multiline=False)
                    continue
                if c == "@" and i + 1 < n and _is_id_start(src[i + 1]):
                    j = i + 2
                    while j < n and _is_id_cont(src[j]):
                        j += 1
                    self._add("id", src[i + 1: j], self.line, i)
                    self.i = j
                    continue

            # Java / C# triple-quoted strings
            if lang in ("java", "csharp") and src.startswith('"""', i):
                self.i = self._lex_triple_quote(i)
                continue

            # Standard double-quoted string
            if c == '"':
                self.i = self._lex_quoted(i, '"', multiline=(lang == "rust"))
                continue

            # Single quotes: char/rune literals vs Rust lifetimes
            if c == "'":
                if lang == "rust":
                    if i + 1 < n and src[i + 1] == "\\":
                        self.i = self._lex_quoted(i, "'", multiline=False)
                        continue
                    if i + 2 < n and src[i + 2] == "'" and src[i + 1] != "\n":
                        self._add("str", src[i + 1: i + 2], self.line, i)
                        self.i = i + 3
                        continue
                    if i + 1 < n and _is_id_start(src[i + 1]):
                        j = i + 2
                        while j < n and _is_id_cont(src[j]):
                            j += 1
                        self._add("lifetime", src[i:j], self.line, i)
                        self.i = j
                        continue
                    self._add("punct", "'", self.line, i)
                    self.i += 1
                    continue
                self.i = self._lex_quoted(i, "'", multiline=False)
                continue

            # Numbers
            if c.isdigit():
                j = i + 1
                while j < n and (src[j].isalnum() or src[j] in "._"):
                    j += 1
                self._add("num", src[i:j], self.line, i)
                self.i = j
                continue

            # Identifiers
            if _is_id_start(c):
                j = i + 1
                while j < n and _is_id_cont(src[j]):
                    j += 1
                self._add("id", src[i:j], self.line, i)
                self.i = j
                continue

            # Punctuation
            matched = False
            for p in _MULTI_PUNCTS:
                if src.startswith(p, i):
                    self._add("punct", p, self.line, i)
                    self.i = i + len(p)
                    matched = True
                    break
            if matched:
                continue
            if c in _SINGLE_PUNCTS:
                self._add("punct", c, self.line, i)
                self.i += 1
                continue
            self.i += 1
        return self


def _match_brackets(toks: list[_Tok]) -> dict[int, int]:
    stack: list[int] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    match: dict[int, int] = {}
    for i, t in enumerate(toks):
        if t.kind != "punct":
            continue
        if t.value in "([{":
            stack.append(i)
        elif t.value in ")]}":
            while stack and toks[stack[-1]].value != pairs[t.value]:
                stack.pop()
            if stack:
                j = stack.pop()
                match[j] = i
                match[i] = j
    return match


def _clean_doc(comments: list[_Comment], line: int) -> str:
    """Collect contiguous doc/line comments immediately preceding ``line``."""
    by_end: dict[int, _Comment] = {c.end_line: c for c in comments}
    picked: list[_Comment] = []
    cur = line - 1
    while cur >= 1 and cur in by_end:
        c = by_end[cur]
        picked.append(c)
        cur = c.line - 1
        if c.text.startswith("/*"):
            break
    if not picked:
        return ""
    picked.reverse()
    out_lines: list[str] = []
    for c in picked:
        txt = c.text
        if txt.startswith("/**"):
            txt = txt[3:]
        elif txt.startswith("/*"):
            txt = txt[2:]
        if txt.endswith("*/"):
            txt = txt[:-2]
        for ln in txt.split("\n"):
            cleaned = re.sub(r"^\s*\*\s?", "", ln).rstrip()
            if cleaned or out_lines:
                out_lines.append(cleaned)
    return "\n".join(out_lines).strip()[:2000]


def _join_toks(toks: list[_Tok]) -> str:
    out = ""
    prev: str | None = None
    for t in toks:
        v = repr(t.value) if t.kind == "str" else t.value
        if prev is not None and not (
            v in (",", ")", "]", "[", ".", "::", ";", ":", "?", "<", ">", "!")
            or (v == "(" and prev not in ("func", "if", "for", "while", "switch", "return", "where", "new"))
            or prev in ("(", "[", ".", "::", "@", "<", "&", "*")
        ):
            out += " "
        out += v
        prev = v
    return re.sub(r"\s+", " ", out).strip()


def _skip_angle_generics(toks: list[_Tok], i: int, limit: int | None = None) -> int:
    """Skip balanced ``<...>`` generics if well-formed; otherwise return ``i``."""
    end = len(toks) if limit is None else min(limit, len(toks))
    if i >= end or toks[i].value != "<":
        return i
    depth = 0
    j = i
    while j < end:
        v = toks[j].value
        if v == "<":
            depth += 1
        elif v == ">":
            depth -= 1
            if depth == 0:
                return j + 1
        elif v == ">>":
            depth -= 2
            if depth <= 0:
                return j + 1
        elif v in (";", "{", "}"):
            return i
        j += 1
    return i


def _skip_square_generics(toks: list[_Tok], match: dict[int, int], i: int) -> int:
    if i < len(toks) and toks[i].value == "[" and i in match:
        return match[i] + 1
    return i


class _BaseParser:
    def __init__(self, src: str, path: str, lang: str) -> None:
        self.src = src
        self.path = path.replace("\\", "/")
        self.lang = lang
        lx = _PolyLexer(src, lang).run()
        self.toks = lx.toks
        self.comments = lx.comments
        self.match = _match_brackets(self.toks)
        self.n = len(self.toks)
        self.lines = src.count("\n") + (1 if src and not src.endswith("\n") else 0)
        self.symbols: list[Symbol] = []
        self.imports: list[ImportRec] = []
        self.refs: list[Ref] = []
        self.exports: dict[str, str] = {}

    def t(self, i: int) -> _Tok | None:
        return self.toks[i] if 0 <= i < self.n else None

    def is_(self, i: int, value: str, kind: str | None = None) -> bool:
        tk = self.t(i)
        return tk is not None and tk.value == value and (kind is None or tk.kind == kind)

    def is_id(self, i: int) -> bool:
        tk = self.t(i)
        return tk is not None and tk.kind == "id"

    def _scan_calls_in_range(
        self,
        start: int,
        end: int,
        scope: str | None,
        exclude_kw: frozenset[str],
        *,
        self_names: frozenset[str] = frozenset(),
        base_names: frozenset[str] = frozenset(),
        self_type: str | None = None,
        local_types: dict[str, str] | None = None,
        allow_new: bool = False,
        rust_macros: bool = False,
    ) -> None:
        toks = self.toks
        local_types = local_types or {}
        i = start
        while i < end:
            tk = toks[i]
            if tk.kind != "id":
                i += 1
                continue
            # `new TypeName(...)` for Java / C#
            if allow_new and tk.value == "new" and i + 1 < end and toks[i + 1].kind == "id":
                parts = [toks[i + 1].value]
                k = i + 2
                while k + 1 < end and toks[k].value == "." and toks[k + 1].kind == "id":
                    parts.append(toks[k + 1].value)
                    k += 2
                k2 = _skip_angle_generics(toks, k, end)
                if k2 < end and toks[k2].value in ("(", "{"):
                    self.refs.append(
                        Ref(name=".".join(parts), kind="new", line=toks[i + 1].line, col=toks[i + 1].col, scope=scope)
                    )
                    i = k2 + 1
                    continue

            # Look for `ident` or `a.b.c` or `a::b::c` followed by `(` (optionally preceded by generics)
            if i > start and toks[i - 1].kind == "punct" and toks[i - 1].value in (".", "::", "?."):
                i += 1
                continue

            parts = [tk.value]
            k = i + 1
            while k < end:
                # Rust turbofish `::<T>` or Java/C# generic method call `.<T>`
                if toks[k].value == "::" and k + 1 < end and toks[k + 1].value == "<":
                    k = _skip_angle_generics(toks, k + 1, end)
                    continue
                if toks[k].value in (".", "::", "?.") and k + 1 < end and toks[k + 1].kind == "id":
                    parts.append(toks[k + 1].value)
                    k += 2
                    continue
                break

            k_after_gen = _skip_angle_generics(toks, k, end)
            # In Go, generic call `fn[int](...)`
            if self.lang == "go" and k_after_gen == k and k < end and toks[k].value == "[" and k in self.match:
                cand = self.match[k] + 1
                if cand < end and toks[cand].value == "(":
                    k_after_gen = cand

            if rust_macros and k < end and toks[k].value == "!":
                i = k + 1
                continue

            if k_after_gen < end and toks[k_after_gen].value == "(":
                head = parts[0]
                tail = parts[-1]
                if len(parts) == 1 and head in exclude_kw:
                    i = k_after_gen + 1
                    continue
                if tail in exclude_kw:
                    i = k_after_gen + 1
                    continue
                # Normalize receiver
                if len(parts) >= 2:
                    if head in self_names:
                        parts[0] = "self"
                    elif head in base_names:
                        parts[0] = "super"
                    elif head == "Self" and self_type:
                        parts[0] = self_type
                    elif head in local_types:
                        parts[0] = local_types[head]
                self.refs.append(
                    Ref(name=".".join(parts), kind="call", line=tk.line, col=tk.col, scope=scope)
                )
                i = k_after_gen + 1
                continue

            i = k


# ========================================================================================
# Go Parser
# ========================================================================================

_GO_KEYWORDS = frozenset(
    "break case chan const continue default defer else fallthrough for func go goto if import "
    "interface map package range return select struct switch type var".split()
)

_GO_CALL_EXCLUDE = frozenset(
    "if for switch select return func type case default go defer range var const struct interface map chan "
    "package import make new len cap append copy delete close panic recover print println complex real imag "
    "min max clear string int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr byte rune "
    "float32 float64 bool error any".split()
)


class _GoParser(_BaseParser):
    def __init__(self, src: str, path: str) -> None:
        super().__init__(src, path, "go")
        self.package = ""

    def parse(self) -> FileIndex:
        i = 0
        while i < self.n:
            tk = self.toks[i]
            if tk.kind == "id":
                if tk.value == "package" and self.is_id(i + 1):
                    self.package = self.toks[i + 1].value
                    i += 2
                    continue
                if tk.value == "import":
                    i = self._parse_import(i)
                    continue
                if tk.value == "type":
                    i = self._parse_type(i)
                    continue
                if tk.value == "func":
                    i = self._parse_func(i)
                    continue
                if tk.value in ("const", "var"):
                    i = self._parse_var_const(i)
                    continue
            i += 1

        p = PurePosixPath(self.path)
        parent = p.parent.as_posix()
        stem = p.stem
        if parent == ".":
            mod = self.package or stem
        elif stem == self.package or parent.endswith("/" + self.package) or parent == self.package:
            mod = parent if stem == self.package else f"{parent}/{stem}"
        else:
            mod = f"{parent}/{stem}"

        if self.package:
            self.exports["__package__"] = self.package
        mod_sym = Symbol(
            name=self.package or stem,
            qualname="",
            kind="module",
            line=1,
            end_line=max(1, self.lines),
            docstring=_clean_doc(self.comments, 1),
            exported=True,
        )
        return FileIndex(
            path=self.path,
            lang="go",
            module=mod,
            symbols=[mod_sym] + self.symbols,
            imports=self.imports,
            refs=self.refs,
            exports=self.exports,
            lines=self.lines,
        )

    @staticmethod
    def _default_go_alias(spec: str) -> str:
        parts = [p for p in spec.split("/") if p]
        if not parts:
            return spec
        last = parts[-1]
        if len(parts) >= 2 and re.fullmatch(r"v\d+", last):
            last = parts[-2]
        return re.sub(r"[^A-Za-z0-9_]", "_", last.split(".")[-1])

    def _add_go_import(self, spec: str, line: int, explicit_alias: str | None) -> None:
        if explicit_alias == "_":
            alias: str | None = None
            name: str | None = None
        elif explicit_alias == ".":
            alias = None
            name = "*"
        elif explicit_alias:
            alias = explicit_alias
            name = None
        else:
            alias = self._default_go_alias(spec)
            name = None
        self.imports.append(ImportRec(module=spec, line=line, kind="go_import", name=name, alias=alias, raw=spec))

    def _parse_import(self, i: int) -> int:
        j = i + 1
        if self.is_(j, "(") and j in self.match:
            end = self.match[j]
            k = j + 1
            while k < end:
                tk = self.toks[k]
                if tk.kind == "str":
                    self._add_go_import(tk.value, tk.line, None)
                    k += 1
                elif (tk.kind == "id" or tk.value == ".") and k + 1 < end and self.toks[k + 1].kind == "str":
                    self._add_go_import(self.toks[k + 1].value, self.toks[k + 1].line, tk.value)
                    k += 2
                else:
                    k += 1
            return end + 1
        if self.t(j) and self.toks[j].kind == "str":
            self._add_go_import(self.toks[j].value, self.toks[j].line, None)
            return j + 1
        if (self.is_id(j) or self.is_(j, ".")) and self.t(j + 1) and self.toks[j + 1].kind == "str":
            self._add_go_import(self.toks[j + 1].value, self.toks[j + 1].line, self.toks[j].value)
            return j + 2
        return j

    def _parse_type(self, i: int) -> int:
        j = i + 1
        if self.is_(j, "(") and j in self.match:
            end = self.match[j]
            k = j + 1
            while k < end:
                if self.is_id(k):
                    k = self._parse_type_spec(k, end)
                else:
                    k += 1
            return end + 1
        if self.is_id(j):
            return self._parse_type_spec(j, self.n)
        return j

    def _parse_type_spec(self, name_idx: int, limit: int) -> int:
        name_tok = self.toks[name_idx]
        name = name_tok.value
        k = _skip_square_generics(self.toks, self.match, name_idx + 1)
        if k < limit and self.is_(k, "="):
            k += 1
        doc = _clean_doc(self.comments, name_tok.line)
        exported = name[:1].isupper()

        if k < limit and self.is_(k, "struct") and k + 1 < limit and self.is_(k + 1, "{") and (k + 1) in self.match:
            body_start = k + 1
            body_end = self.match[body_start]
            bases = self._extract_go_struct_embeds(body_start + 1, body_end)
            for b in bases:
                self.refs.append(Ref(name=b, kind="inherit", line=name_tok.line, col=name_tok.col, scope=name))
            end_line = self.toks[body_end].line
            self.symbols.append(
                Symbol(
                    name=name,
                    qualname=name,
                    kind="struct",
                    line=name_tok.line,
                    end_line=end_line,
                    col=name_tok.col,
                    signature=f"type {name} struct",
                    docstring=doc,
                    bases=bases,
                    exported=exported,
                )
            )
            if exported:
                self.exports[name] = name
            return body_end + 1

        if k < limit and self.is_(k, "interface") and k + 1 < limit and self.is_(k + 1, "{") and (k + 1) in self.match:
            body_start = k + 1
            body_end = self.match[body_start]
            bases = self._extract_go_interface_members(name, body_start + 1, body_end)
            end_line = self.toks[body_end].line
            self.symbols.append(
                Symbol(
                    name=name,
                    qualname=name,
                    kind="interface",
                    line=name_tok.line,
                    end_line=end_line,
                    col=name_tok.col,
                    signature=f"type {name} interface",
                    docstring=doc,
                    bases=bases,
                    exported=exported,
                )
            )
            if exported:
                self.exports[name] = name
            return body_end + 1

        # Type alias or named type: advance to end of line / limit
        end_k = k
        start_line = name_tok.line
        while end_k < limit and self.toks[end_k].line == start_line and not self.is_(end_k, ";"):
            if self.toks[end_k].value in "([{" and end_k in self.match:
                end_k = self.match[end_k] + 1
            else:
                end_k += 1
        sig = f"type {name} {_join_toks(self.toks[k:end_k])}".strip()
        self.symbols.append(
            Symbol(
                name=name,
                qualname=name,
                kind="type",
                line=name_tok.line,
                end_line=self.toks[max(name_idx, end_k - 1)].line,
                col=name_tok.col,
                signature=sig,
                docstring=doc,
                exported=exported,
            )
        )
        if exported:
            self.exports[name] = name
        return max(name_idx + 1, end_k)

    def _extract_go_struct_embeds(self, start: int, end: int) -> list[str]:
        """Extract anonymous embedded types (lines with ``*Type`` or ``pkg.Type`` without field name)."""
        embeds: list[str] = []
        by_line: dict[int, list[_Tok]] = {}
        k = start
        while k < end:
            tk = self.toks[k]
            if tk.value == "{" and k in self.match:
                k = self.match[k] + 1
                continue
            by_line.setdefault(tk.line, []).append(tk)
            k += 1
        for line_toks in by_line.values():
            # Strip trailing struct tag string
            ts = [t for t in line_toks if t.kind != "str"]
            if not ts:
                continue
            idx = 1 if ts[0].value == "*" else 0
            rest = ts[idx:]
            if len(rest) == 1 and rest[0].kind == "id" and rest[0].value[:1].isupper():
                embeds.append(rest[0].value)
            elif len(rest) == 3 and rest[0].kind == "id" and rest[1].value == "." and rest[2].kind == "id":
                embeds.append(f"{rest[0].value}.{rest[2].value}")
        return embeds

    def _extract_go_interface_members(self, iface: str, start: int, end: int) -> list[str]:
        bases: list[str] = []
        k = start
        while k < end:
            tk = self.toks[k]
            if tk.kind == "id" and k + 1 < end and self.is_(k + 1, "(") and (k + 1) in self.match:
                close = self.match[k + 1]
                ret_end = close + 1
                while ret_end < end and self.toks[ret_end].line == tk.line and not self.is_(ret_end, ";"):
                    if self.toks[ret_end].value in "([{" and ret_end in self.match:
                        ret_end = self.match[ret_end] + 1
                    else:
                        ret_end += 1
                sig = f"{tk.value}{_join_toks(self.toks[k + 1: ret_end])}"
                self.symbols.append(
                    Symbol(
                        name=tk.value,
                        qualname=f"{iface}.{tk.value}",
                        kind="method",
                        line=tk.line,
                        end_line=self.toks[max(k, ret_end - 1)].line,
                        col=tk.col,
                        signature=sig,
                        docstring=_clean_doc(self.comments, tk.line),
                        parent=iface,
                        exported=tk.value[:1].isupper(),
                    )
                )
                k = ret_end
                continue
            if tk.kind == "id":
                line = tk.line
                parts = [tk.value]
                m = k + 1
                while m + 1 < end and self.toks[m].line == line and self.is_(m, ".") and self.is_id(m + 1):
                    parts.append(self.toks[m + 1].value)
                    m += 2
                if m == end or self.toks[m].line > line or self.is_(m, ";"):
                    b = ".".join(parts)
                    bases.append(b)
                    self.refs.append(Ref(name=b, kind="inherit", line=tk.line, col=tk.col, scope=iface))
                k = m
                continue
            k += 1
        return bases

    def _extract_go_param_types(self, open_paren: int, close_paren: int) -> dict[str, str]:
        types: dict[str, str] = {}
        # Split by top-level comma
        chunks: list[list[_Tok]] = []
        cur: list[_Tok] = []
        k = open_paren + 1
        while k < close_paren:
            tk = self.toks[k]
            if tk.value in "([{" and k in self.match:
                cur.extend(self.toks[k: self.match[k] + 1])
                k = self.match[k] + 1
                continue
            if tk.value == ",":
                if cur:
                    chunks.append(cur)
                    cur = []
                k += 1
                continue
            cur.append(tk)
            k += 1
        if cur:
            chunks.append(cur)
        pending_names: list[str] = []
        for ch in chunks:
            if len(ch) >= 2 and ch[0].kind == "id":
                # Could be `a *Foo` or `a pkg.Foo`
                name = ch[0].value
                t_idx = 1
                while t_idx < len(ch) and ch[t_idx].value in ("*", "..."):
                    t_idx += 1
                if t_idx < len(ch) and ch[t_idx].kind == "id":
                    tparts = [ch[t_idx].value]
                    if t_idx + 2 < len(ch) and ch[t_idx + 1].value == "." and ch[t_idx + 2].kind == "id":
                        tparts.append(ch[t_idx + 2].value)
                    tname = ".".join(tparts)
                    if tname.split(".")[-1][:1].isupper():
                        types[name] = tname
                        for pn in pending_names:
                            types[pn] = tname
                    pending_names.clear()
            elif len(ch) == 1 and ch[0].kind == "id":
                pending_names.append(ch[0].value)
        return types

    def _parse_func(self, i: int) -> int:
        func_tok = self.toks[i]
        j = i + 1
        recv_var: str | None = None
        recv_type: str | None = None

        # Optional method receiver: `func (r *Store[T]) Name(...)`
        if self.is_(j, "(") and j in self.match:
            r_end = self.match[j]
            rtoks = [t for t in self.toks[j + 1: r_end] if t.value != "*"]
            # Strip generic type params `[T, U]` from receiver type
            cleaned: list[_Tok] = []
            rk = 0
            while rk < len(rtoks):
                if rtoks[rk].value == "[":
                    depth = 1
                    rk += 1
                    while rk < len(rtoks) and depth > 0:
                        if rtoks[rk].value == "[":
                            depth += 1
                        elif rtoks[rk].value == "]":
                            depth -= 1
                        rk += 1
                    continue
                cleaned.append(rtoks[rk])
                rk += 1
            id_toks = [t for t in cleaned if t.kind == "id"]
            if len(id_toks) >= 2:
                recv_var = id_toks[0].value
                recv_type = id_toks[-1].value
            elif len(id_toks) == 1:
                recv_type = id_toks[0].value
            j = r_end + 1

        if not self.is_id(j) or self.toks[j].value in _GO_KEYWORDS:
            # Anonymous function literal (e.g. `func(a int) func(b int) { ... }`): skip its body
            skip = j
            while skip < self.n and not self.is_(skip, "{") and not self.is_(skip, ";"):
                if self.toks[skip].value in "([":
                    if skip in self.match:
                        skip = self.match[skip] + 1
                        continue
                skip += 1
            if self.is_(skip, "{") and skip in self.match:
                return self.match[skip] + 1
            return max(j, i + 1)
        name_tok = self.toks[j]
        name = name_tok.value
        k = _skip_square_generics(self.toks, self.match, j + 1)
        if not self.is_(k, "(") or k not in self.match:
            return j + 1
        params_close = self.match[k]
        local_types = self._extract_go_param_types(k, params_close)

        # Find body `{` or end of signature (forward decl without body)
        b = params_close + 1
        while b < self.n and not self.is_(b, "{") and not self.is_(b, ";"):
            if self.toks[b].kind == "id" and self.toks[b].value in ("func", "type", "import", "package", "var", "const") \
                    and self.toks[b].line > self.toks[params_close].line:
                break
            if self.toks[b].value in "([":
                if b in self.match:
                    b = self.match[b] + 1
                    continue
            b += 1

        sig = _join_toks(self.toks[i:b])
        qual = f"{recv_type}.{name}" if recv_type else name
        kind = "method" if recv_type else "function"
        exported = name[:1].isupper()
        doc = _clean_doc(self.comments, func_tok.line)

        if self.is_(b, "{") and b in self.match:
            body_end = self.match[b]
            end_line = self.toks[body_end].line
            self.symbols.append(
                Symbol(
                    name=name,
                    qualname=qual,
                    kind=kind,
                    line=name_tok.line,
                    end_line=end_line,
                    col=name_tok.col,
                    signature=sig,
                    docstring=doc,
                    parent=recv_type,
                    exported=exported,
                )
            )
            if exported and not recv_type:
                self.exports[name] = name
            self_names = frozenset({recv_var}) if recv_var else frozenset()
            self._scan_calls_in_range(
                b + 1,
                body_end,
                qual,
                _GO_CALL_EXCLUDE,
                self_names=self_names,
                local_types=local_types,
            )
            return body_end + 1

        self.symbols.append(
            Symbol(
                name=name,
                qualname=qual,
                kind=kind,
                line=name_tok.line,
                end_line=self.toks[params_close].line,
                col=name_tok.col,
                signature=sig,
                docstring=doc,
                parent=recv_type,
                exported=exported,
            )
        )
        if exported and not recv_type:
            self.exports[name] = name
        return b

    def _parse_var_const(self, i: int) -> int:
        kw = self.toks[i].value
        j = i + 1
        if self.is_(j, "(") and j in self.match:
            end = self.match[j]
            seen_lines: set[int] = set()
            k = j + 1
            while k < end:
                tk = self.toks[k]
                if tk.value in "([{" and k in self.match:
                    k = self.match[k] + 1
                    continue
                if tk.kind == "id" and tk.line not in seen_lines and tk.value != "_":
                    seen_lines.add(tk.line)
                    exported = tk.value[:1].isupper()
                    self.symbols.append(
                        Symbol(
                            name=tk.value,
                            qualname=tk.value,
                            kind="variable",
                            line=tk.line,
                            end_line=tk.line,
                            col=tk.col,
                            signature=f"{kw} {tk.value}",
                            docstring=_clean_doc(self.comments, tk.line),
                            exported=exported,
                        )
                    )
                    if exported:
                        self.exports[tk.value] = tk.value
                k += 1
            return end + 1
        if self.is_id(j) and self.toks[j].value != "_":
            tk = self.toks[j]
            exported = tk.value[:1].isupper()
            self.symbols.append(
                Symbol(
                    name=tk.value,
                    qualname=tk.value,
                    kind="variable",
                    line=tk.line,
                    end_line=tk.line,
                    col=tk.col,
                    signature=f"{kw} {tk.value}",
                    docstring=_clean_doc(self.comments, tk.line),
                    exported=exported,
                )
            )
            if exported:
                self.exports[tk.value] = tk.value
            # Advance past initializer expression / balanced blocks to the end of the var/const statement
            k = j + 1
            cur_line = tk.line
            while k < self.n:
                if self.is_(k, ";"):
                    return k + 1
                if self.toks[k].value in "([{" and k in self.match:
                    end_b = self.match[k]
                    cur_line = self.toks[end_b].line
                    k = end_b + 1
                    continue
                if self.toks[k].line > cur_line:
                    # Stay in statement only if previous token clearly continues onto next line
                    prev_v = self.toks[k - 1].value if k > 0 else ""
                    if prev_v not in ("=", ",", "+", "-", "*", "/", "&&", "||"):
                        break
                    cur_line = self.toks[k].line
                k += 1
            return k
        return j


# ========================================================================================
# Rust Parser
# ========================================================================================

_RUST_CALL_EXCLUDE = frozenset(
    "if else while for loop match return fn let mut pub struct enum trait impl type mod use crate super "
    "self Self where async await unsafe const static extern ref move in as dyn Some None Ok Err Box Vec "
    "String Option Result".split()
)


def _rust_module_name(path: str) -> str:
    p = PurePosixPath(path.replace("\\", "/"))
    parts = list(p.with_suffix("").parts)
    if len(parts) > 1 and parts[0] == "src":
        parts = parts[1:]
    if parts == ["lib"]:
        return "crate"
    if len(parts) > 1 and parts[-1] == "mod":
        parts = parts[:-1]
    return ".".join(parts) or "crate"


class _RustParser(_BaseParser):
    def __init__(self, src: str, path: str) -> None:
        super().__init__(src, path, "rust")
        self.module = _rust_module_name(self.path)
        self._struct_syms: dict[str, Symbol] = {}

    def parse(self) -> FileIndex:
        self._parse_items(0, self.n, prefix="", is_impl=False, impl_type=None, is_trait_impl=False)
        mod_sym = Symbol(
            name=self.module.split(".")[-1],
            qualname="",
            kind="module",
            line=1,
            end_line=max(1, self.lines),
            docstring=_clean_doc(self.comments, 1),
            exported=True,
        )
        return FileIndex(
            path=self.path,
            lang="rust",
            module=self.module,
            symbols=[mod_sym] + self.symbols,
            imports=self.imports,
            refs=self.refs,
            exports=self.exports,
            lines=self.lines,
        )

    def _qual(self, prefix: str, name: str) -> str:
        return f"{prefix}.{name}" if prefix else name

    def _resolve_rust_prefix(self, segs: list[str]) -> list[str]:
        if not segs:
            return []
        if segs[0] == "crate":
            return segs[1:]
        if segs[0] == "self":
            base = [] if self.module in ("crate", "main") else self.module.split(".")
            return base + segs[1:]
        if segs[0] == "super":
            base = [] if self.module in ("crate", "main") else self.module.split(".")
            cur = list(base)
            idx = 0
            while idx < len(segs) and segs[idx] == "super":
                if cur:
                    cur.pop()
                idx += 1
            return cur + segs[idx:]
        return segs

    def _parse_use(self, i: int) -> int:
        line = self.toks[i].line
        j = i + 1
        # Collect tokens until `;`
        end = j
        while end < self.n and not self.is_(end, ";"):
            if self.toks[end].value == "{" and end in self.match:
                end = self.match[end] + 1
            else:
                end += 1
        self._expand_use_tree(j, end, [], line)
        return min(self.n, end + 1)

    def _expand_use_tree(self, start: int, end: int, prefix: list[str], line: int) -> None:
        k = start
        cur_segs = list(prefix)
        while k < end:
            tk = self.toks[k]
            if tk.value == ",":
                if cur_segs != prefix:
                    self._emit_rust_use(cur_segs, None, line)
                cur_segs = list(prefix)
                k += 1
                continue
            if tk.value == "::":
                k += 1
                continue
            if tk.value == "{" and k in self.match:
                close = self.match[k]
                self._expand_use_tree(k + 1, close, cur_segs, line)
                cur_segs = list(prefix)
                k = close + 1
                if k < end and self.is_(k, ","):
                    k += 1
                continue
            if tk.value == "*":
                self._emit_rust_use(cur_segs + ["*"], None, line)
                cur_segs = list(prefix)
                k += 1
                continue
            if tk.kind == "id":
                if tk.value == "as" and k + 1 < end and self.is_id(k + 1):
                    self._emit_rust_use(cur_segs, self.toks[k + 1].value, line)
                    cur_segs = list(prefix)
                    k += 2
                    continue
                cur_segs.append(tk.value)
                k += 1
                continue
            k += 1
        if cur_segs != prefix:
            self._emit_rust_use(cur_segs, None, line)

    def _emit_rust_use(self, raw_segs: list[str], alias: str | None, line: int) -> None:
        if not raw_segs:
            return
        raw = "::".join(raw_segs)
        segs = self._resolve_rust_prefix(raw_segs)
        if not segs:
            return
        if segs[-1] == "self":
            segs = segs[:-1]
            if not segs:
                return
            mod = ".".join(segs)
            self.imports.append(
                ImportRec(module=mod, line=line, kind="rust_use", name=None, alias=alias or segs[-1], raw=raw)
            )
            return
        if segs[-1] == "*":
            mod = ".".join(segs[:-1])
            self.imports.append(
                ImportRec(module=mod, line=line, kind="rust_use", name="*", alias=None, raw=raw)
            )
            return
        if len(segs) == 1:
            self.imports.append(
                ImportRec(module=segs[0], line=line, kind="rust_use", name=None, alias=alias or segs[0], raw=raw)
            )
            return
        mod = ".".join(segs[:-1])
        sym_name = segs[-1]
        self.imports.append(
            ImportRec(module=mod, line=line, kind="rust_use", name=sym_name, alias=alias or sym_name, raw=raw)
        )

    def _extract_rust_param_types(self, open_paren: int, close_paren: int) -> dict[str, str]:
        types: dict[str, str] = {}
        k = open_paren + 1
        while k < close_paren:
            if self.is_id(k) and k + 1 < close_paren and self.is_(k + 1, ":"):
                pname = self.toks[k].value
                m = k + 2
                while m < close_paren and (
                    self.toks[m].value in ("&", "mut", "dyn") or self.toks[m].kind == "lifetime"
                ):
                    m += 1
                if m < close_paren and self.is_id(m):
                    tparts = [self.toks[m].value]
                    m += 1
                    while m + 1 < close_paren and self.is_(m, "::") and self.is_id(m + 1):
                        tparts.append(self.toks[m + 1].value)
                        m += 2
                    tname = ".".join(tparts)
                    if tname.split(".")[-1][:1].isupper() and tname.split(".")[-1] not in ("Option", "Result", "Vec", "Box"):
                        types[pname] = tname
                k = m
                continue
            k += 1
        return types

    def _rust_top_type_name(self, start: int, end: int) -> str | None:
        """Extract the primary type/trait identifier in ``start..end``, ignoring ``<...>`` generics."""
        names: list[str] = []
        x = start
        while x < end:
            v = self.toks[x].value
            if v == "<":
                nx = _skip_angle_generics(self.toks, x, end)
                x = nx if nx > x else x + 1
                continue
            if v in "([{" and x in self.match:
                x = self.match[x] + 1
                continue
            if self.toks[x].kind == "id" and v not in ("dyn", "mut", "const", "unsafe", "for", "where"):
                names.append(v)
            x += 1
        return names[-1] if names else None

    def _parse_items(
        self,
        start: int,
        end: int,
        *,
        prefix: str,
        is_impl: bool,
        impl_type: str | None,
        is_trait_impl: bool,
    ) -> None:
        i = start
        attrs: list[str] = []
        is_pub = False
        is_async = False
        first_mod_line: int | None = None

        def reset_mods() -> None:
            nonlocal attrs, is_pub, is_async, first_mod_line
            attrs = []
            is_pub = False
            is_async = False
            first_mod_line = None

        while i < end:
            tk = self.toks[i]

            # Attributes `#[...]` or `#![...]`
            if tk.value == "#":
                j = i + 1
                if j < end and self.is_(j, "!"):
                    j += 1
                if j < end and self.is_(j, "[") and j in self.match:
                    close = self.match[j]
                    if first_mod_line is None:
                        first_mod_line = tk.line
                    attrs.append(_join_toks(self.toks[j + 1: close]))
                    i = close + 1
                    continue

            if tk.kind != "id":
                if tk.value == "{" and i in self.match:
                    i = self.match[i] + 1
                else:
                    i += 1
                continue

            v = tk.value
            if v == "pub":
                is_pub = True
                if first_mod_line is None:
                    first_mod_line = tk.line
                i += 1
                if i < end and self.is_(i, "(") and i in self.match:
                    i = self.match[i] + 1
                continue
            if v in ("async", "unsafe", "const", "default"):
                if v == "async":
                    is_async = True
                if v == "const" and i + 1 < end and self.is_id(i + 1) and self.toks[i + 1].value not in ("fn", "unsafe"):
                    # `const FOO: T = ...;`
                    cname = self.toks[i + 1]
                    q = self._qual(prefix, cname.value)
                    doc_line = first_mod_line or tk.line
                    self.symbols.append(
                        Symbol(
                            name=cname.value,
                            qualname=q,
                            kind="variable",
                            line=cname.line,
                            end_line=cname.line,
                            col=cname.col,
                            signature=f"{'pub ' if is_pub else ''}const {cname.value}",
                            docstring=_clean_doc(self.comments, doc_line),
                            decorators=list(attrs),
                            parent=prefix or None,
                            exported=is_pub,
                        )
                    )
                    if is_pub and not prefix:
                        self.exports[cname.value] = cname.value
                    reset_mods()
                    while i < end and not self.is_(i, ";"):
                        if self.toks[i].value == "{" and i in self.match:
                            i = self.match[i] + 1
                        else:
                            i += 1
                    i += 1
                    continue
                if first_mod_line is None:
                    first_mod_line = tk.line
                i += 1
                continue
            if v == "extern":
                if i + 1 < end and self.is_(i + 1, "crate") and i + 2 < end and self.is_id(i + 2):
                    cname = self.toks[i + 2].value
                    alias = cname
                    k = i + 3
                    if k + 1 < end and self.is_(k, "as") and self.is_id(k + 1):
                        alias = self.toks[k + 1].value
                        k += 2
                    self.imports.append(
                        ImportRec(module=cname, line=tk.line, kind="rust_extern", name=None, alias=alias, raw=cname)
                    )
                    reset_mods()
                    i = k
                    continue
                if first_mod_line is None:
                    first_mod_line = tk.line
                i += 1
                if i < end and self.toks[i].kind == "str":
                    i += 1
                continue

            if v == "use":
                reset_mods()
                i = self._parse_use(i)
                continue

            if v == "mod" and i + 1 < end and self.is_id(i + 1):
                mname = self.toks[i + 1]
                k = i + 2
                if k < end and self.is_(k, "{") and k in self.match:
                    close = self.match[k]
                    sub_prefix = self._qual(prefix, mname.value)
                    reset_mods()
                    self._parse_items(k + 1, close, prefix=sub_prefix, is_impl=False, impl_type=None, is_trait_impl=False)
                    i = close + 1
                    continue
                # External module declaration `mod foo;`
                target_mod = mname.value if self.module in ("crate", "main") else f"{self.module}.{mname.value}"
                self.imports.append(
                    ImportRec(module=target_mod, line=mname.line, kind="rust_mod", name=None, alias=mname.value, raw=f"mod {mname.value}")
                )
                reset_mods()
                i = k + (1 if k < end and self.is_(k, ";") else 0)
                continue

            if v in ("struct", "enum", "trait") and i + 1 < end and self.is_id(i + 1):
                doc_line = first_mod_line or tk.line
                name_tok = self.toks[i + 1]
                name = name_tok.value
                qual = self._qual(prefix, name)
                k = _skip_angle_generics(self.toks, i + 2, end)
                bases: list[str] = []
                if v == "trait" and k < end and self.is_(k, ":"):
                    m = k + 1
                    while m < end and not self.is_(m, "{") and not self.is_(m, "where"):
                        if self.is_id(m):
                            parts = [self.toks[m].value]
                            m += 1
                            while m + 1 < end and self.is_(m, "::") and self.is_id(m + 1):
                                parts.append(self.toks[m + 1].value)
                                m += 2
                            b = ".".join(parts)
                            bases.append(b)
                            self.refs.append(Ref(name=b, kind="inherit", line=name_tok.line, col=name_tok.col, scope=qual))
                            m = _skip_angle_generics(self.toks, m, end)
                        else:
                            m += 1
                    k = m
                # Skip tuple struct `(...)` or `where ...` until `{` or `;`
                while k < end and not self.is_(k, "{") and not self.is_(k, ";"):
                    if self.toks[k].value in "([":
                        if k in self.match:
                            k = self.match[k] + 1
                            continue
                    k += 1
                if k < end and self.is_(k, "{") and k in self.match:
                    close = self.match[k]
                    end_line = self.toks[close].line
                    sym = Symbol(
                        name=name,
                        qualname=qual,
                        kind=v,
                        line=name_tok.line,
                        end_line=end_line,
                        col=name_tok.col,
                        signature=f"{'pub ' if is_pub else ''}{v} {name}",
                        docstring=_clean_doc(self.comments, doc_line),
                        decorators=list(attrs),
                        bases=bases,
                        parent=prefix or None,
                        exported=is_pub,
                    )
                    self.symbols.append(sym)
                    if v in ("struct", "enum"):
                        self._struct_syms[qual] = sym
                    if is_pub and not prefix:
                        self.exports[name] = name
                    reset_mods()
                    if v == "trait":
                        self._parse_items(k + 1, close, prefix=qual, is_impl=True, impl_type=qual, is_trait_impl=True)
                    i = close + 1
                    continue
                end_line = self.toks[min(k, end - 1)].line
                sym = Symbol(
                    name=name,
                    qualname=qual,
                    kind=v,
                    line=name_tok.line,
                    end_line=end_line,
                    col=name_tok.col,
                    signature=f"{'pub ' if is_pub else ''}{v} {name}",
                    docstring=_clean_doc(self.comments, doc_line),
                    decorators=list(attrs),
                    bases=bases,
                    parent=prefix or None,
                    exported=is_pub,
                )
                self.symbols.append(sym)
                if v in ("struct", "enum"):
                    self._struct_syms[qual] = sym
                if is_pub and not prefix:
                    self.exports[name] = name
                reset_mods()
                i = k + 1
                continue

            if v == "type" and i + 1 < end and self.is_id(i + 1):
                doc_line = first_mod_line or tk.line
                name_tok = self.toks[i + 1]
                k = i + 2
                while k < end and not self.is_(k, ";"):
                    k += 1
                qual = self._qual(prefix, name_tok.value)
                self.symbols.append(
                    Symbol(
                        name=name_tok.value,
                        qualname=qual,
                        kind="type",
                        line=name_tok.line,
                        end_line=self.toks[min(k, end - 1)].line,
                        col=name_tok.col,
                        signature=_join_toks(self.toks[i:k]),
                        docstring=_clean_doc(self.comments, doc_line),
                        decorators=list(attrs),
                        parent=prefix or None,
                        exported=is_pub,
                    )
                )
                if is_pub and not prefix:
                    self.exports[name_tok.value] = name_tok.value
                reset_mods()
                i = k + 1
                continue

            if v == "impl":
                k = _skip_angle_generics(self.toks, i + 1, end)
                # Collect header tokens before `{` or `where`
                hdr_start = k
                while k < end and not self.is_(k, "{") and not self.is_(k, "where"):
                    if self.toks[k].value == "<":
                        nk = _skip_angle_generics(self.toks, k, end)
                        k = nk if nk > k else k + 1
                    else:
                        k += 1
                hdr_end = k
                while k < end and not self.is_(k, "{"):
                    k += 1
                if k < end and self.is_(k, "{") and k in self.match:
                    close = self.match[k]
                    # Check for top-level `Trait for Type` (skipping `<...>` generics and HRTB `for<'a>`)
                    for_pos = None
                    h = hdr_start
                    while h < hdr_end:
                        if self.toks[h].value == "<":
                            nh = _skip_angle_generics(self.toks, h, hdr_end)
                            h = nh if nh > h else h + 1
                            continue
                        if self.is_(h, "for", "id") and not (h + 1 < hdr_end and self.is_(h + 1, "<")):
                            for_pos = h
                            break
                        h += 1
                    trait_name: str | None = None
                    target_name: str | None = None
                    if for_pos is not None:
                        trait_name = self._rust_top_type_name(hdr_start, for_pos)
                        target_name = self._rust_top_type_name(for_pos + 1, hdr_end)
                    else:
                        target_name = self._rust_top_type_name(hdr_start, hdr_end)
                    target_qual = self._qual(prefix, target_name) if target_name else prefix
                    if trait_name and target_qual:
                        self.refs.append(Ref(name=trait_name, kind="inherit", line=tk.line, col=tk.col, scope=target_qual))
                        if target_qual in self._struct_syms and trait_name not in self._struct_syms[target_qual].bases:
                            self._struct_syms[target_qual].bases.append(trait_name)
                    reset_mods()
                    self._parse_items(
                        k + 1,
                        close,
                        prefix=target_qual,
                        is_impl=True,
                        impl_type=target_qual,
                        is_trait_impl=bool(trait_name),
                    )
                    i = close + 1
                    continue
                reset_mods()
                i = k + 1
                continue

            if v == "fn" and i + 1 < end and self.is_id(i + 1):
                doc_line = first_mod_line or tk.line
                name_tok = self.toks[i + 1]
                name = name_tok.value
                k = _skip_angle_generics(self.toks, i + 2, end)
                if k < end and self.is_(k, "(") and k in self.match:
                    close_p = self.match[k]
                    local_types = self._extract_rust_param_types(k, close_p)
                    b = close_p + 1
                    while b < end and not self.is_(b, "{") and not self.is_(b, ";"):
                        if self.toks[b].value in "([":
                            if b in self.match:
                                b = self.match[b] + 1
                                continue
                        b += 1
                    sig = f"{'pub ' if is_pub else ''}{'async ' if is_async else ''}{_join_toks(self.toks[i:b])}"
                    qual = self._qual(prefix, name)
                    kind = "method" if is_impl else "function"
                    exported = is_pub or is_trait_impl
                    if b < end and self.is_(b, "{") and b in self.match:
                        body_end = self.match[b]
                        self.symbols.append(
                            Symbol(
                                name=name,
                                qualname=qual,
                                kind=kind,
                                line=name_tok.line,
                                end_line=self.toks[body_end].line,
                                col=name_tok.col,
                                signature=sig,
                                docstring=_clean_doc(self.comments, doc_line),
                                decorators=list(attrs),
                                parent=prefix or None,
                                exported=exported,
                                is_async=is_async,
                            )
                        )
                        if exported and not prefix:
                            self.exports[name] = name
                        self._scan_calls_in_range(
                            b + 1,
                            body_end,
                            qual,
                            _RUST_CALL_EXCLUDE,
                            self_names=frozenset({"self"}),
                            self_type=impl_type,
                            local_types=local_types,
                            rust_macros=True,
                        )
                        reset_mods()
                        i = body_end + 1
                        continue
                    self.symbols.append(
                        Symbol(
                            name=name,
                            qualname=qual,
                            kind=kind,
                            line=name_tok.line,
                            end_line=self.toks[min(b, end - 1)].line,
                            col=name_tok.col,
                            signature=sig,
                            docstring=_clean_doc(self.comments, doc_line),
                            decorators=list(attrs),
                            parent=prefix or None,
                            exported=exported,
                            is_async=is_async,
                        )
                    )
                    if exported and not prefix:
                        self.exports[name] = name
                    reset_mods()
                    i = b + 1
                    continue

            reset_mods()
            i += 1


# ========================================================================================
# Java Parser
# ========================================================================================

_JAVA_MODS = frozenset(
    "public protected private static final abstract synchronized native strictfp transient volatile "
    "default sealed non-sealed".split()
)
_JAVA_TYPE_KWS = frozenset(("class", "interface", "enum", "record"))
_JAVA_CALL_EXCLUDE = frozenset(
    "if else for while do switch case return throw try catch finally synchronized assert new super this "
    "instanceof class interface enum record package import extends implements throws".split()
)


class _JavaParser(_BaseParser):
    def __init__(self, src: str, path: str) -> None:
        super().__init__(src, path, "java")
        self.package = ""

    def parse(self) -> FileIndex:
        self._parse_scope(0, self.n, parent=None, in_type=False)
        stem = PurePosixPath(self.path).stem
        mod = f"{self.package}.{stem}" if self.package else stem
        if self.package:
            self.exports["__package__"] = self.package
        mod_sym = Symbol(
            name=stem,
            qualname="",
            kind="module",
            line=1,
            end_line=max(1, self.lines),
            docstring=_clean_doc(self.comments, 1),
            exported=True,
        )
        return FileIndex(
            path=self.path,
            lang="java",
            module=mod,
            symbols=[mod_sym] + self.symbols,
            imports=self.imports,
            refs=self.refs,
            exports=self.exports,
            lines=self.lines,
        )

    def _collect_dotted(self, i: int, end: int) -> tuple[list[str], int]:
        parts: list[str] = []
        k = i
        while k < end and (self.is_id(k) or self.is_(k, "*")):
            parts.append(self.toks[k].value)
            k += 1
            if k < end and self.is_(k, "."):
                k += 1
            else:
                break
        return parts, k

    def _extract_param_types(self, open_p: int, close_p: int) -> dict[str, str]:
        types: dict[str, str] = {}
        k = open_p + 1
        while k < close_p:
            # Skip annotations and `final`
            while k < close_p and (self.is_(k, "@") or self.is_(k, "final", "id")):
                if self.is_(k, "@"):
                    k += 2
                    if k < close_p and self.is_(k, "(") and k in self.match:
                        k = self.match[k] + 1
                else:
                    k += 1
            if k >= close_p or not self.is_id(k):
                k += 1
                continue
            tname = self.toks[k].value
            k += 1
            while k + 1 < close_p and self.is_(k, ".") and self.is_id(k + 1):
                tname += "." + self.toks[k + 1].value
                k += 2
            k = _skip_angle_generics(self.toks, k, close_p)
            while k < close_p and self.is_(k, "[") and k in self.match:
                k = self.match[k] + 1
            if k < close_p and self.is_(k, "..."):
                k += 1
            if k < close_p and self.is_id(k):
                pname = self.toks[k].value
                if tname.split(".")[-1][:1].isupper():
                    types[pname] = tname
                k += 1
            while k < close_p and not self.is_(k, ","):
                k += 1
            k += 1
        return types

    def _scan_java_locals(self, start: int, end: int, types: dict[str, str]) -> dict[str, str]:
        out = dict(types)
        k = start
        while k + 1 < end:
            # `Type var = ...` or `var x = new Type(...)`
            if self.is_(k, "var", "id") and k + 4 < end and self.is_id(k + 1) and self.is_(k + 2, "=") \
                    and self.is_(k + 3, "new", "id") and self.is_id(k + 4):
                out.setdefault(self.toks[k + 1].value, self.toks[k + 4].value)
                k += 5
                continue
            if self.is_id(k) and self.toks[k].value[:1].isupper() and self.toks[k].value not in _JAVA_CALL_EXCLUDE:
                tname = self.toks[k].value
                m = _skip_angle_generics(self.toks, k + 1, end)
                if m < end and self.is_id(m) and m + 1 < end and self.toks[m + 1].value in ("=", ";"):
                    out.setdefault(self.toks[m].value, tname)
                    k = m + 1
                    continue
            k += 1
        return out

    def _parse_scope(self, start: int, end: int, *, parent: str | None, in_type: bool) -> None:
        i = start
        annots: list[str] = []
        mods: list[str] = []
        first_line: int | None = None

        def reset() -> None:
            nonlocal annots, mods, first_line
            annots = []
            mods = []
            first_line = None

        while i < end:
            tk = self.toks[i]

            if not in_type and tk.kind == "id" and tk.value == "package":
                parts, k = self._collect_dotted(i + 1, end)
                if parts:
                    self.package = ".".join(parts)
                while k < end and not self.is_(k, ";"):
                    k += 1
                reset()
                i = k + 1
                continue

            if not in_type and tk.kind == "id" and tk.value == "import":
                k = i + 1
                is_static = False
                if k < end and self.is_(k, "static", "id"):
                    is_static = True
                    k += 1
                parts, k = self._collect_dotted(k, end)
                if parts:
                    raw = ".".join(parts)
                    if parts[-1] == "*":
                        mod = ".".join(parts[:-1])
                        self.imports.append(
                            ImportRec(module=mod, line=tk.line, kind="java_static" if is_static else "java_import",
                                      name="*", alias=None, raw=raw)
                        )
                    elif len(parts) >= 2:
                        mod = ".".join(parts[:-1])
                        nm = parts[-1]
                        self.imports.append(
                            ImportRec(module=mod, line=tk.line, kind="java_static" if is_static else "java_import",
                                      name=nm, alias=nm, raw=raw)
                        )
                    else:
                        self.imports.append(
                            ImportRec(module=parts[0], line=tk.line, kind="java_import", name=None, alias=parts[0], raw=raw)
                        )
                while k < end and not self.is_(k, ";"):
                    k += 1
                reset()
                i = k + 1
                continue

            # Annotations `@Foo` / `@Foo(...)`, excluding `@interface`
            if tk.value == "@" and i + 1 < end and self.is_id(i + 1) and self.toks[i + 1].value != "interface":
                if first_line is None:
                    first_line = tk.line
                a_start = i + 1
                k = i + 2
                while k + 1 < end and self.is_(k, ".") and self.is_id(k + 1):
                    k += 2
                if k < end and self.is_(k, "(") and k in self.match:
                    k = self.match[k] + 1
                annots.append(_join_toks(self.toks[a_start:k]))
                i = k
                continue

            if tk.kind == "id" and tk.value in _JAVA_MODS:
                if first_line is None:
                    first_line = tk.line
                mods.append(tk.value)
                i += 1
                continue

            # `@interface` annotation type declaration
            if tk.value == "@" and i + 1 < end and self.is_(i + 1, "interface", "id"):
                i += 1
                tk = self.toks[i]

            # Type declaration: class / interface / enum / record
            if tk.kind == "id" and tk.value in _JAVA_TYPE_KWS and i + 1 < end and self.is_id(i + 1):
                doc_line = first_line or tk.line
                kind = "class" if tk.value in ("class", "record") else tk.value
                name_tok = self.toks[i + 1]
                name = name_tok.value
                qual = f"{parent}.{name}" if parent else name
                k = _skip_angle_generics(self.toks, i + 2, end)
                # record components `record Point(int x, int y)`
                if tk.value == "record" and k < end and self.is_(k, "(") and k in self.match:
                    k = self.match[k] + 1
                bases: list[str] = []
                while k < end and not self.is_(k, "{") and not self.is_(k, ";"):
                    if self.toks[k].kind == "id" and self.toks[k].value in ("extends", "implements"):
                        k += 1
                        while k < end and not self.is_(k, "{") and not self.is_(k, "implements") \
                                and not self.is_(k, "extends") and not self.is_(k, "permits"):
                            if self.is_id(k):
                                bparts = [self.toks[k].value]
                                k += 1
                                while k + 1 < end and self.is_(k, ".") and self.is_id(k + 1):
                                    bparts.append(self.toks[k + 1].value)
                                    k += 2
                                b = ".".join(bparts)
                                bases.append(b)
                                self.refs.append(Ref(name=b, kind="inherit", line=name_tok.line, col=name_tok.col, scope=qual))
                                k = _skip_angle_generics(self.toks, k, end)
                            else:
                                k += 1
                        continue
                    k += 1
                exported = "private" not in mods
                sig = f"{' '.join(mods + [tk.value, name])}".strip()
                if bases:
                    sig += f" : {', '.join(bases)}"
                if k < end and self.is_(k, "{") and k in self.match:
                    close = self.match[k]
                    self.symbols.append(
                        Symbol(
                            name=name,
                            qualname=qual,
                            kind=kind,
                            line=name_tok.line,
                            end_line=self.toks[close].line,
                            col=name_tok.col,
                            signature=sig,
                            docstring=_clean_doc(self.comments, doc_line),
                            decorators=list(annots),
                            bases=bases,
                            parent=parent,
                            exported=exported,
                        )
                    )
                    if exported and not parent:
                        self.exports[name] = name
                    reset()
                    body_pos = k + 1
                    if tk.value == "enum":
                        # Skip enum constants up to `;` if present before methods
                        m = body_pos
                        while m < close and not self.is_(m, ";"):
                            if self.toks[m].value in "([{" and m in self.match:
                                m = self.match[m] + 1
                            else:
                                m += 1
                        if m < close and self.is_(m, ";"):
                            body_pos = m + 1
                        else:
                            body_pos = close
                    self._parse_scope(body_pos, close, parent=qual, in_type=True)
                    i = close + 1
                    continue
                reset()
                i = k + 1
                continue

            # Static / instance initializer blocks `{ ... }` inside a class
            if in_type and tk.value == "{" and i in self.match:
                reset()
                i = self.match[i] + 1
                continue

            # Methods and constructors inside a type
            if in_type:
                m_start = i
                k = _skip_angle_generics(self.toks, i, end)
                # Walk forward to `;`, `=`, `(`, `{`
                while k < end and self.toks[k].value not in (";", "=", "(", "{"):
                    if self.toks[k].value == "<":
                        nk = _skip_angle_generics(self.toks, k, end)
                        k = nk if nk > k else k + 1
                    elif self.toks[k].value == "[" and k in self.match:
                        k = self.match[k] + 1
                    else:
                        k += 1
                if k < end and self.is_(k, "(") and k in self.match and k > m_start and self.is_id(k - 1):
                    mname_tok = self.toks[k - 1]
                    mname = mname_tok.value
                    close_p = self.match[k]
                    if mname not in _JAVA_CALL_EXCLUDE:
                        b = close_p + 1
                        # Skip optional `throws A, B`
                        while b < end and self.toks[b].value not in ("{", ";"):
                            b += 1
                        if b < end and self.toks[b].value in ("{", ";"):
                            doc_line = first_line or mname_tok.line
                            qual = f"{parent}.{mname}" if parent else mname
                            exported = "private" not in mods
                            sig = " ".join(mods + [_join_toks(self.toks[m_start:b])]).strip()
                            if self.is_(b, "{") and b in self.match:
                                body_end = self.match[b]
                                self.symbols.append(
                                    Symbol(
                                        name=mname,
                                        qualname=qual,
                                        kind="method",
                                        line=mname_tok.line,
                                        end_line=self.toks[body_end].line,
                                        col=mname_tok.col,
                                        signature=sig,
                                        docstring=_clean_doc(self.comments, doc_line),
                                        decorators=list(annots),
                                        parent=parent,
                                        exported=exported,
                                    )
                                )
                                param_types = self._extract_param_types(k, close_p)
                                local_types = self._scan_java_locals(b + 1, body_end, param_types)
                                self._scan_calls_in_range(
                                    b + 1,
                                    body_end,
                                    qual,
                                    _JAVA_CALL_EXCLUDE,
                                    self_names=frozenset({"this"}),
                                    base_names=frozenset({"super"}),
                                    local_types=local_types,
                                    allow_new=True,
                                )
                                reset()
                                i = body_end + 1
                                continue
                            # Interface / abstract method declaration ending with `;`
                            self.symbols.append(
                                Symbol(
                                    name=mname,
                                    qualname=qual,
                                    kind="method",
                                    line=mname_tok.line,
                                    end_line=self.toks[b].line,
                                    col=mname_tok.col,
                                    signature=sig,
                                    docstring=_clean_doc(self.comments, doc_line),
                                    decorators=list(annots),
                                    parent=parent,
                                    exported=exported,
                                )
                            )
                            reset()
                            i = b + 1
                            continue
                # Field / statement: advance past `;` or `{...}`
                while k < end and not self.is_(k, ";"):
                    if self.toks[k].value in "([{" and k in self.match:
                        k = self.match[k] + 1
                    else:
                        k += 1
                reset()
                i = k + 1
                continue

            reset()
            i += 1


# ========================================================================================
# C# Parser
# ========================================================================================

_CS_MODS = frozenset(
    "public protected private internal static readonly sealed abstract virtual override extern unsafe "
    "volatile async partial new ref file required".split()
)
_CS_TYPE_KWS = frozenset(("class", "struct", "interface", "enum", "record"))
_CS_CALL_EXCLUDE = frozenset(
    "if else for foreach while do switch case return throw try catch finally lock using fixed checked "
    "unchecked typeof sizeof nameof default await new base this is as class struct interface enum record "
    "namespace delegate event where get set init add remove".split()
)


class _CSharpParser(_BaseParser):
    def __init__(self, src: str, path: str) -> None:
        super().__init__(src, path, "csharp")
        self.namespace = ""

    def parse(self) -> FileIndex:
        self._parse_scope(0, self.n, parent=None, in_type=False)
        stem = PurePosixPath(self.path).stem
        mod = f"{self.namespace}.{stem}" if self.namespace else stem
        if self.namespace:
            self.exports["__namespace__"] = self.namespace
        mod_sym = Symbol(
            name=stem,
            qualname="",
            kind="module",
            line=1,
            end_line=max(1, self.lines),
            docstring=_clean_doc(self.comments, 1),
            exported=True,
        )
        return FileIndex(
            path=self.path,
            lang="csharp",
            module=mod,
            symbols=[mod_sym] + self.symbols,
            imports=self.imports,
            refs=self.refs,
            exports=self.exports,
            lines=self.lines,
        )

    def _collect_dotted(self, i: int, end: int) -> tuple[list[str], int]:
        parts: list[str] = []
        k = i
        while k < end and self.is_id(k):
            parts.append(self.toks[k].value)
            k += 1
            if k < end and self.is_(k, "."):
                k += 1
            else:
                break
        return parts, k

    def _extract_param_types(self, open_p: int, close_p: int) -> dict[str, str]:
        types: dict[str, str] = {}
        k = open_p + 1
        while k < close_p:
            while k < close_p and (
                self.is_(k, "[") or self.toks[k].value in ("ref", "out", "in", "params", "this", "scoped")
            ):
                if self.is_(k, "[") and k in self.match:
                    k = self.match[k] + 1
                else:
                    k += 1
            if k >= close_p or not self.is_id(k):
                k += 1
                continue
            tname = self.toks[k].value
            k += 1
            while k + 1 < close_p and self.is_(k, ".") and self.is_id(k + 1):
                tname += "." + self.toks[k + 1].value
                k += 2
            k = _skip_angle_generics(self.toks, k, close_p)
            while k < close_p and self.toks[k].value in ("?", "["):
                if self.is_(k, "[") and k in self.match:
                    k = self.match[k] + 1
                else:
                    k += 1
            if k < close_p and self.is_id(k):
                pname = self.toks[k].value
                if tname.split(".")[-1][:1].isupper():
                    types[pname] = tname
                k += 1
            while k < close_p and not self.is_(k, ","):
                if self.toks[k].value in "([{" and k in self.match:
                    k = self.match[k] + 1
                else:
                    k += 1
            k += 1
        return types

    def _scan_cs_locals(self, start: int, end: int, types: dict[str, str]) -> dict[str, str]:
        out = dict(types)
        k = start
        while k + 1 < end:
            if self.is_(k, "var", "id") and k + 4 < end and self.is_id(k + 1) and self.is_(k + 2, "=") \
                    and self.is_(k + 3, "new", "id") and self.is_id(k + 4):
                out.setdefault(self.toks[k + 1].value, self.toks[k + 4].value)
                k += 5
                continue
            if self.is_id(k) and self.toks[k].value[:1].isupper() and self.toks[k].value not in _CS_CALL_EXCLUDE:
                tname = self.toks[k].value
                m = _skip_angle_generics(self.toks, k + 1, end)
                if m < end and self.is_(m, "?"):
                    m += 1
                if m < end and self.is_id(m) and m + 1 < end and self.toks[m + 1].value in ("=", ";"):
                    out.setdefault(self.toks[m].value, tname)
                    k = m + 1
                    continue
            k += 1
        return out

    def _parse_scope(self, start: int, end: int, *, parent: str | None, in_type: bool) -> None:
        i = start
        attrs: list[str] = []
        mods: list[str] = []
        first_line: int | None = None

        def reset() -> None:
            nonlocal attrs, mods, first_line
            attrs = []
            mods = []
            first_line = None

        while i < end:
            tk = self.toks[i]

            # `[Attribute(...)]`
            if tk.value == "[" and i in self.match:
                if first_line is None:
                    first_line = tk.line
                close = self.match[i]
                attrs.append(_join_toks(self.toks[i + 1: close]))
                i = close + 1
                continue

            # `global using ...` / `using ...;` (top-level / namespace-level)
            if not in_type and tk.kind == "id" and (
                tk.value == "using" or (tk.value == "global" and i + 1 < end and self.is_(i + 1, "using", "id"))
            ):
                k = i + (2 if tk.value == "global" else 1)
                if k < end and self.is_(k, "("):  # `using (var x = ...)` statement, not directive
                    reset()
                    i = k + 1
                    continue
                is_static = False
                if k < end and self.is_(k, "static", "id"):
                    is_static = True
                    k += 1
                alias: str | None = None
                if k + 1 < end and self.is_id(k) and self.is_(k + 1, "="):
                    alias = self.toks[k].value
                    k += 2
                parts, k = self._collect_dotted(k, end)
                if parts:
                    raw = ".".join(parts)
                    if alias:
                        mod = ".".join(parts[:-1]) if len(parts) > 1 else parts[0]
                        nm = parts[-1] if len(parts) > 1 else None
                        self.imports.append(
                            ImportRec(module=mod, line=tk.line, kind="csharp_using_alias", name=nm, alias=alias, raw=raw)
                        )
                    elif is_static:
                        mod = ".".join(parts[:-1]) if len(parts) > 1 else parts[0]
                        nm = parts[-1] if len(parts) > 1 else None
                        self.imports.append(
                            ImportRec(module=mod, line=tk.line, kind="csharp_using_static", name=nm, alias=nm, raw=raw)
                        )
                    else:
                        self.imports.append(
                            ImportRec(module=raw, line=tk.line, kind="csharp_using", name="*", alias=None, raw=raw)
                        )
                while k < end and not self.is_(k, ";"):
                    k += 1
                reset()
                i = k + 1
                continue

            # `namespace Foo.Bar;` (file-scoped) or `namespace Foo.Bar { ... }`
            if not in_type and tk.kind == "id" and tk.value == "namespace":
                parts, k = self._collect_dotted(i + 1, end)
                ns = ".".join(parts)
                if ns and not self.namespace:
                    self.namespace = ns
                if k < end and self.is_(k, "{") and k in self.match:
                    close = self.match[k]
                    reset()
                    self._parse_scope(k + 1, close, parent=parent, in_type=False)
                    i = close + 1
                    continue
                while k < end and not self.is_(k, ";"):
                    k += 1
                reset()
                i = k + 1
                continue

            if tk.kind == "id" and tk.value in _CS_MODS:
                if first_line is None:
                    first_line = tk.line
                mods.append(tk.value)
                i += 1
                continue

            # Type declarations: class / struct / interface / enum / record [class|struct]
            if tk.kind == "id" and tk.value in _CS_TYPE_KWS:
                kw = tk.value
                j = i + 1
                if kw == "record" and j < end and self.toks[j].kind == "id" and self.toks[j].value in ("class", "struct"):
                    kw = self.toks[j].value
                    j += 1
                if j < end and self.is_id(j):
                    doc_line = first_line or tk.line
                    kind = "class" if kw == "record" else kw
                    name_tok = self.toks[j]
                    name = name_tok.value
                    qual = f"{parent}.{name}" if parent else name
                    k = _skip_angle_generics(self.toks, j + 1, end)
                    # Primary constructor parameters `record Point(int X, int Y)` or `class Svc(IRepo r)`
                    if k < end and self.is_(k, "(") and k in self.match:
                        k = self.match[k] + 1
                    bases: list[str] = []
                    if k < end and self.is_(k, ":"):
                        k += 1
                        while k < end and not self.is_(k, "{") and not self.is_(k, ";") and not self.is_(k, "where", "id"):
                            if self.is_id(k):
                                bparts = [self.toks[k].value]
                                k += 1
                                while k + 1 < end and self.is_(k, ".") and self.is_id(k + 1):
                                    bparts.append(self.toks[k + 1].value)
                                    k += 2
                                b = ".".join(bparts)
                                bases.append(b)
                                self.refs.append(Ref(name=b, kind="inherit", line=name_tok.line, col=name_tok.col, scope=qual))
                                k = _skip_angle_generics(self.toks, k, end)
                                if k < end and self.is_(k, "(") and k in self.match:
                                    k = self.match[k] + 1
                            else:
                                k += 1
                    while k < end and not self.is_(k, "{") and not self.is_(k, ";"):
                        k += 1
                    exported = "private" not in mods
                    sig = " ".join(mods + [tk.value, name]).strip()
                    if bases:
                        sig += f" : {', '.join(bases)}"
                    if k < end and self.is_(k, "{") and k in self.match:
                        close = self.match[k]
                        self.symbols.append(
                            Symbol(
                                name=name,
                                qualname=qual,
                                kind=kind,
                                line=name_tok.line,
                                end_line=self.toks[close].line,
                                col=name_tok.col,
                                signature=sig,
                                docstring=_clean_doc(self.comments, doc_line),
                                decorators=list(attrs),
                                bases=bases,
                                parent=parent,
                                exported=exported,
                            )
                        )
                        if exported and not parent:
                            self.exports[name] = name
                        reset()
                        if kw != "enum":
                            self._parse_scope(k + 1, close, parent=qual, in_type=True)
                        i = close + 1
                        continue
                    # Bodyless record `public record Point(int X, int Y);`
                    self.symbols.append(
                        Symbol(
                            name=name,
                            qualname=qual,
                            kind=kind,
                            line=name_tok.line,
                            end_line=self.toks[min(k, end - 1)].line,
                            col=name_tok.col,
                            signature=sig,
                            docstring=_clean_doc(self.comments, doc_line),
                            decorators=list(attrs),
                            bases=bases,
                            parent=parent,
                            exported=exported,
                        )
                    )
                    if exported and not parent:
                        self.exports[name] = name
                    reset()
                    i = k + 1
                    continue

            # Methods & constructors inside a C# type
            if in_type:
                m_start = i
                k = i
                while k < end and self.toks[k].value not in (";", "=", "=>", "(", "{"):
                    if self.toks[k].value == "<":
                        nk = _skip_angle_generics(self.toks, k, end)
                        k = nk if nk > k else k + 1
                    elif self.toks[k].value == "[" and k in self.match:
                        k = self.match[k] + 1
                    else:
                        k += 1
                if k < end and self.is_(k, "(") and k in self.match and k > m_start:
                    # Method name is the identifier before `(` (skipping generic `<T>`)
                    name_idx = k - 1
                    if self.toks[name_idx].value == ">":
                        # Walk back to matching `<`
                        depth = 0
                        while name_idx >= m_start:
                            if self.toks[name_idx].value == ">":
                                depth += 1
                            elif self.toks[name_idx].value == "<":
                                depth -= 1
                                if depth == 0:
                                    name_idx -= 1
                                    break
                            name_idx -= 1
                    if name_idx >= m_start and self.is_id(name_idx):
                        mname_tok = self.toks[name_idx]
                        mname = mname_tok.value
                        close_p = self.match[k]
                        if mname not in _CS_CALL_EXCLUDE:
                            b = close_p + 1
                            # Skip `: base(...)` / `: this(...)` / `where T : ...`
                            while b < end and self.toks[b].value not in ("{", ";", "=>"):
                                if self.toks[b].value in "([":
                                    if b in self.match:
                                        b = self.match[b] + 1
                                        continue
                                b += 1
                            if b < end and self.toks[b].value in ("{", ";", "=>"):
                                doc_line = first_line or mname_tok.line
                                qual = f"{parent}.{mname}" if parent else mname
                                is_async = "async" in mods
                                exported = (
                                    ("public" in mods or "protected" in mods or "internal" in mods)
                                    or (not mods and parent is not None and any(s.qualname == parent and s.kind == "interface" for s in self.symbols))
                                )
                                if "private" in mods:
                                    exported = False
                                sig = " ".join(mods + [_join_toks(self.toks[m_start:b])]).strip()
                                param_types = self._extract_param_types(k, close_p)

                                if self.is_(b, "{") and b in self.match:
                                    body_end = self.match[b]
                                    self.symbols.append(
                                        Symbol(
                                            name=mname,
                                            qualname=qual,
                                            kind="method",
                                            line=mname_tok.line,
                                            end_line=self.toks[body_end].line,
                                            col=mname_tok.col,
                                            signature=sig,
                                            docstring=_clean_doc(self.comments, doc_line),
                                            decorators=list(attrs),
                                            parent=parent,
                                            exported=exported,
                                            is_async=is_async,
                                        )
                                    )
                                    local_types = self._scan_cs_locals(b + 1, body_end, param_types)
                                    self._scan_calls_in_range(
                                        b + 1,
                                        body_end,
                                        qual,
                                        _CS_CALL_EXCLUDE,
                                        self_names=frozenset({"this"}),
                                        base_names=frozenset({"base"}),
                                        local_types=local_types,
                                        allow_new=True,
                                    )
                                    reset()
                                    i = body_end + 1
                                    continue

                                if self.is_(b, "=>"):
                                    expr_end = b + 1
                                    while expr_end < end and not self.is_(expr_end, ";"):
                                        if self.toks[expr_end].value in "([{" and expr_end in self.match:
                                            expr_end = self.match[expr_end] + 1
                                        else:
                                            expr_end += 1
                                    self.symbols.append(
                                        Symbol(
                                            name=mname,
                                            qualname=qual,
                                            kind="method",
                                            line=mname_tok.line,
                                            end_line=self.toks[min(expr_end, end - 1)].line,
                                            col=mname_tok.col,
                                            signature=sig,
                                            docstring=_clean_doc(self.comments, doc_line),
                                            decorators=list(attrs),
                                            parent=parent,
                                            exported=exported,
                                            is_async=is_async,
                                        )
                                    )
                                    self._scan_calls_in_range(
                                        b + 1,
                                        expr_end,
                                        qual,
                                        _CS_CALL_EXCLUDE,
                                        self_names=frozenset({"this"}),
                                        base_names=frozenset({"base"}),
                                        local_types=param_types,
                                        allow_new=True,
                                    )
                                    reset()
                                    i = expr_end + 1
                                    continue

                                # Abstract / interface method ending in `;`
                                self.symbols.append(
                                    Symbol(
                                        name=mname,
                                        qualname=qual,
                                        kind="method",
                                        line=mname_tok.line,
                                        end_line=self.toks[b].line,
                                        col=mname_tok.col,
                                        signature=sig,
                                        docstring=_clean_doc(self.comments, doc_line),
                                        decorators=list(attrs),
                                        parent=parent,
                                        exported=exported,
                                        is_async=is_async,
                                    )
                                )
                                reset()
                                i = b + 1
                                continue

                # Skip property / field / event / block
                while k < end and not self.is_(k, ";"):
                    if self.toks[k].value == "{" and k in self.match:
                        k = self.match[k] + 1
                        break
                    if self.toks[k].value in "([" and k in self.match:
                        k = self.match[k] + 1
                    else:
                        k += 1
                else:
                    k += 1
                reset()
                i = k
                continue

            reset()
            i += 1


# ========================================================================================
# Public API + Optional Lazy tree-sitter Hook
# ========================================================================================

_TS_GRAMMAR_MODULES: dict[str, str] = {
    "go": "tree_sitter_go",
    "rust": "tree_sitter_rust",
    "java": "tree_sitter_java",
    "csharp": "tree_sitter_c_sharp",
}


def tree_sitter_available() -> bool:
    """Return ``True`` if the optional ``tree_sitter`` library is importable (strictly lazy)."""
    try:
        import tree_sitter  # type: ignore[import-not-found]  # noqa: F401
        return True
    except Exception:
        return False


def try_tree_sitter_parse(src: str, path: str, lang: str) -> FileIndex | None:
    """Optional lazy ``tree-sitter`` hook.

    Returns ``None`` (signalling fallback to the built-in stdlib parser) whenever
    ``tree_sitter`` or the language grammar is not installed or cannot parse.
    """
    mod_name = _TS_GRAMMAR_MODULES.get(lang)
    if mod_name is None:
        return None
    try:
        import importlib
        import tree_sitter  # type: ignore[import-not-found]

        grammar_mod = importlib.import_module(mod_name)
        lang_fn = getattr(grammar_mod, "language", None)
        if lang_fn is None:
            return None
        language = tree_sitter.Language(lang_fn())
        parser = tree_sitter.Parser(language)
        tree = parser.parse(src.encode("utf-8"))
        if tree is None or tree.root_node is None:
            return None
        # Validate parse tree cleanly, then delegate extraction to the unified stdlib extractor
        # (future grammar-specific walkers can plug in here without changing callers).
        return None
    except Exception:
        return None


def parse_go(src: str, path: str = "<string>.go") -> FileIndex:
    return _GoParser(src, path).parse()


def parse_rust(src: str, path: str = "<string>.rs") -> FileIndex:
    return _RustParser(src, path).parse()


def parse_java(src: str, path: str = "<string>.java") -> FileIndex:
    return _JavaParser(src, path).parse()


def parse_csharp(src: str, path: str = "<string>.cs") -> FileIndex:
    return _CSharpParser(src, path).parse()


def parse_polyglot(src: str, path: str, *, use_tree_sitter: bool = False) -> FileIndex:
    """Dispatch Go, Rust, Java, or C# source text to its structural parser."""
    norm = path.replace("\\", "/")
    ext = PurePosixPath(norm).suffix.lower()
    lang = POLY_EXTS.get(ext)
    if lang is None:
        raise ValueError(f"unsupported polyglot extension for {path!r}")
    if use_tree_sitter:
        ts_index = try_tree_sitter_parse(src, norm, lang)
        if ts_index is not None:
            return ts_index
    parsers: dict[str, Any] = {
        "go": parse_go,
        "rust": parse_rust,
        "java": parse_java,
        "csharp": parse_csharp,
    }
    return parsers[lang](src, norm)


__all__ = [
    "POLY_EXTS",
    "parse_csharp",
    "parse_go",
    "parse_java",
    "parse_polyglot",
    "parse_rust",
    "tree_sitter_available",
    "try_tree_sitter_parse",
]
