"""Lightweight JavaScript / TypeScript extraction.

A real lexer (comments, strings, template literals with nested ``${}`` expressions, regex
literals vs. division) feeds a pattern-based parser that recognises the declaration forms that
matter for indexing: ESM imports/exports/re-exports, CommonJS ``require``/``module.exports``,
function declarations, classes and their members, arrow functions and function expressions
assigned to variables, TypeScript interfaces/types/enums, and call sites.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from .model import FileIndex, ImportRec, Ref, Symbol

JS_EXTS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")

KEYWORDS = frozenset("""
break case catch class const continue debugger default delete do else export extends finally for function
if import in instanceof new return super switch this throw try typeof var void while with yield let static
enum await implements package protected interface private public async of get set as from type declare
abstract readonly namespace module keyof infer is asserts satisfies override accessor null true false undefined
""".split())

CALL_EXCLUDE = frozenset("""
if for while switch catch return typeof function class new delete void throw await yield super import in of
instanceof do else case export default extends const let var with
""".split())

REGEX_PREV_KEYWORDS = frozenset(
    "return typeof case do else in of new delete void throw instanceof yield await".split())

PUNCTS = sorted("""
>>>= ... === !== **= <<= >>= >>> &&= ||= ??= => == != <= >= && || ?? ?. ++ -- += -= *= /= %= &= |= ^= ** << >>
{ } ( ) [ ] ; , < > + - * / % & | ^ ! ~ ? : = . @ #
""".split(), key=len, reverse=True)

_IDENT_START = re.compile(r"[A-Za-z_$\u0080-\uffff]")
_IDENT = re.compile(r"[A-Za-z0-9_$\u0080-\uffff]+")
_NUMBER = re.compile(r"0[xX][0-9a-fA-F_]+n?|0[bB][01_]+n?|0[oO][0-7_]+n?|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?n?")


@dataclass
class Tok:
    kind: str  # id | num | str | tmpl | regex | punct
    value: str
    line: int
    col: int


@dataclass
class Comment:
    line: int
    end_line: int
    text: str
    block: bool
    jsdoc: bool


class Lexer:
    def __init__(self, src: str):
        self.src = src
        self.n = len(src)
        self.i = 0
        self.line = 1
        self.line_start = 0
        self.toks: list[Tok] = []
        self.comments: list[Comment] = []
        self.braces: list[str] = []
        self._after_tmpl_expr = False

    def _add(self, kind: str, value: str, line: int, start: int) -> None:
        self.toks.append(Tok(kind, value, line, start - self.line_start))
        self._after_tmpl_expr = False

    def _newlines(self, a: int, b: int) -> None:
        k = self.src.count("\n", a, b)
        if k:
            self.line += k
            self.line_start = self.src.rfind("\n", a, b) + 1

    def _regex_allowed(self, i: int) -> bool:
        if self._after_tmpl_expr:
            return True
        if not self.toks:
            return True
        t = self.toks[-1]
        if t.kind == "punct":
            if t.value in (")", "]", "++", "--", "<"):
                return False
            if t.value == "}" and self.src.startswith("/>", i):
                return False
            return True
        if t.kind == "id":
            return t.value in REGEX_PREV_KEYWORDS
        return False

    def _template(self, i: int) -> int:
        start, line = i, self.line
        src = self.src
        while i < self.n:
            ch = src[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                self._add("tmpl", src[start:i], line, start)
                self._newlines(start, i)
                return i + 1
            if ch == "$" and i + 1 < self.n and src[i + 1] == "{":
                self._add("tmpl", src[start:i], line, start)
                self._newlines(start, i)
                self.braces.append("tmpl")
                self._after_tmpl_expr = True
                return i + 2
            i += 1
        self._add("tmpl", src[start:], line, start)
        self._newlines(start, self.n)
        return self.n

    def run(self) -> "Lexer":
        src = self.src
        while self.i < self.n:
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
            if c == "#" and i == 0 and src.startswith("#!"):
                j = src.find("\n")
                self.i = self.n if j < 0 else j
                continue
            if src.startswith("//", i):
                j = src.find("\n", i)
                j = self.n if j < 0 else j
                self.comments.append(Comment(self.line, self.line, src[i + 2:j].strip(), False, False))
                self.i = j
                continue
            if src.startswith("/*", i):
                j = src.find("*/", i + 2)
                j = self.n if j < 0 else j + 2
                text = src[i:j]
                start_line = self.line
                self._newlines(i, j)
                self.comments.append(Comment(start_line, self.line, text, True, text.startswith("/**")))
                self.i = j
                continue
            if c in "\"'":
                j = i + 1
                while j < self.n and src[j] != c:
                    if src[j] == "\\":
                        if j + 2 < self.n and src[j + 1] == "\r" and src[j + 2] == "\n":
                            j += 3
                        else:
                            j += 2
                        continue
                    if src[j] == "\n":
                        break
                    j += 1
                self._add("str", src[i + 1:j], self.line, i)
                self._newlines(i, min(j, self.n))
                self.i = j + 1 if j < self.n and src[j] == c else j
                continue
            if c == "`":
                self.i = self._template(i + 1)
                continue
            if c == "}" and self.braces and self.braces[-1] == "tmpl":
                self.braces.pop()
                self.i = self._template(i + 1)
                continue
            if c == "{":
                self.braces.append("{")
                self._add("punct", "{", self.line, i)
                self.i += 1
                continue
            if c == "}":
                if self.braces:
                    self.braces.pop()
                self._add("punct", "}", self.line, i)
                self.i += 1
                continue
            if c == "/" and self._regex_allowed(i):
                j = i + 1
                in_class = False
                ok = False
                while j < self.n:
                    ch = src[j]
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == "\n":
                        break
                    if ch == "[":
                        in_class = True
                    elif ch == "]":
                        in_class = False
                    elif ch == "/" and not in_class:
                        ok = True
                        break
                    j += 1
                if ok:
                    j += 1
                    while j < self.n and src[j].isalpha():
                        j += 1
                    self._add("regex", src[i:j], self.line, i)
                    self.i = j
                    continue
            if c.isdigit() or (c == "." and i + 1 < self.n and src[i + 1].isdigit()):
                m = _NUMBER.match(src, i)
                if m and m.end() > i:
                    self._add("num", m.group(0), self.line, i)
                    self.i = m.end()
                    continue
            if _IDENT_START.match(c) or (c == "#" and i + 1 < self.n and _IDENT_START.match(src[i + 1])):
                m = _IDENT.match(src, i + 1 if c == "#" else i)
                end = m.end() if m else i + 1
                self._add("id", src[i:end], self.line, i)
                self.i = end
                continue
            for p in PUNCTS:
                if src.startswith(p, i):
                    self._add("punct", p, self.line, i)
                    self.i = i + len(p)
                    break
            else:
                self.i += 1
        return self


def tokenize(src: str) -> tuple[list[Tok], list[Comment]]:
    lx = Lexer(src).run()
    return lx.toks, lx.comments


def js_module_name(path: str) -> str:
    p = PurePosixPath(path.replace("\\", "/"))
    stem = p.name
    for ext in (".d.ts",) + JS_EXTS:
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
            break
    parent = p.parent.as_posix()
    if stem == "index":
        return parent if parent != "." else "index"
    return f"{parent}/{stem}" if parent != "." else stem


def _clean_jsdoc(text: str) -> str:
    text = text.strip()
    if text.startswith("/**"):
        text = text[3:]
    elif text.startswith("/*"):
        text = text[2:]
    if text.endswith("*/"):
        text = text[:-2]
    lines = [re.sub(r"^\s*\*\s?", "", l).rstrip() for l in text.split("\n")]
    return "\n".join(l for l in lines).strip()


def _join(toks: list[Tok]) -> str:
    out = ""
    prev = None
    for t in toks:
        v = t.value
        if t.kind == "str":
            v = repr(v)
        elif t.kind == "tmpl":
            v = "`" + v + "`"
        if prev is not None and not (v in (",", ")", "]", "[", ".", "?.", ":", ";", "?", "<", ">", "!")
                                     or prev in ("(", "[", ".", "?.", "...", "@", "<")):
            out += " "
        out += v
        prev = v
    return re.sub(r"\s+", " ", out).strip()


@dataclass
class _Decl:
    sym: Symbol
    start: int  # token index range covered by the declaration (for scoping)
    end: int


class JsParser:
    def __init__(self, src: str, path: str, lang: str):
        self.src = src
        self.path = path
        self.lang = lang
        self.toks, self.comments = tokenize(src)
        self.match: dict[int, int] = {}
        self.brace_depth: list[int] = [0] * len(self.toks)
        self._match_brackets()
        self.decls: list[_Decl] = []
        self.decl_name_idx: set[int] = set()
        self.imports: list[ImportRec] = []
        self.exports: dict[str, str] = {}
        self.calls: list[tuple[int, Ref]] = []
        self.names: list[tuple[int, Ref]] = []
        self.pending_export: dict[int, str] = {}  # token index of declaration keyword -> "named"/"default"
        self.jsdoc_by_end = {c.end_line: c for c in self.comments if c.jsdoc}

    # ------------------------------------------------------------------ utilities
    def _match_brackets(self) -> None:
        stack: list[int] = []
        pairs = {")": "(", "]": "[", "}": "{"}
        depth = 0
        for i, t in enumerate(self.toks):
            if t.kind == "punct" and t.value == "}":
                depth = max(0, depth - 1)
            self.brace_depth[i] = depth
            if t.kind != "punct":
                continue
            if t.value == "{":
                depth += 1
            if t.value in "([{":
                stack.append(i)
            elif t.value in ")]}":
                while stack and self.toks[stack[-1]].value != pairs[t.value]:
                    stack.pop()
                if stack:
                    j = stack.pop()
                    self.match[j] = i
                    self.match[i] = j

    def t(self, i: int) -> Tok | None:
        return self.toks[i] if 0 <= i < len(self.toks) else None

    def is_(self, i: int, value: str, kind: str | None = None) -> bool:
        t = self.t(i)
        return t is not None and t.value == value and (kind is None or t.kind == kind)

    def is_id(self, i: int) -> bool:
        t = self.t(i)
        return t is not None and t.kind == "id"

    def _doc_for(self, line: int) -> str:
        c = self.jsdoc_by_end.get(line - 1) or self.jsdoc_by_end.get(line)
        return _clean_jsdoc(c.text)[:2000] if c else ""

    def _statement_start_line(self, i: int) -> int:
        j = i
        while j - 1 >= 0 and self.toks[j - 1].kind == "id" and self.toks[j - 1].value in (
                "export", "default", "async", "declare", "abstract", "public", "private", "protected", "static",
                "readonly", "const", "let", "var"):
            j -= 1
        k = j
        while k - 1 >= 0 and self.toks[k - 1].value == ")" and (k - 1) in self.match:
            # decorators like @Component({...})
            o = self.match[k - 1]
            if o - 2 >= 0 and self.toks[o - 2].value == "@":
                k = o - 2
                continue
            break
        while k - 2 >= 0 and self.toks[k - 2].value == "@" and self.toks[k - 1].kind == "id":
            k -= 2
        return self.toks[k].line if k < len(self.toks) else self.toks[i].line

    def _skip_type_annotation(self, i: int, stop: tuple[str, ...], newline_from: int | None = None) -> int:
        """From a ':' after a parameter list, skip the TS type until one of ``stop`` at depth 0."""
        depth = 0
        while i < len(self.toks):
            t = self.toks[i]
            if newline_from is not None and depth == 0 and t.line > newline_from and \
                    not (self.toks[i - 1].kind == "punct" and self.toks[i - 1].value in ("|", "&", ":", ",", "<", "=>")) and \
                    not (t.kind == "punct" and t.value in ("|", "&")):
                return i
            if t.kind == "punct":
                if t.value == "{" and depth == 0 and "{" in stop:
                    if i in self.match:
                        prev_t = self.t(i - 1)
                        close_b = self.match[i]
                        nxt = self.t(close_b + 1)
                        if (prev_t is not None and prev_t.kind == "punct" and prev_t.value in (":", "|", "&")) or \
                                (nxt is not None and nxt.kind == "punct" and nxt.value in ("{", "|", "&", "[")
                                 and nxt.line == self.toks[close_b].line):
                            i = close_b + 1
                            continue
                    return i
                if t.value in ("(", "[", "{", "<"):
                    if t.value in "([{" and i in self.match:
                        i = self.match[i] + 1
                        continue
                    depth += 1 if t.value == "<" else 0
                elif t.value == ">" and depth:
                    depth -= 1
                elif depth == 0 and t.value in stop:
                    return i
                elif t.value == "=>" and depth == 0 and "=>" in stop:
                    return i
            i += 1
        return i

    _CONT_PREV = frozenset(
        "+ - * / % ** = == === != !== < > <= >= && || ?? ? : . ?. , & | ^ << >> >>> "
        "+= -= *= /= %= &= |= ^= **= <<= >>= >>>= &&= ||= ??= =>".split()
    )
    _CONT_PREV_KW = frozenset("return typeof new await yield in instanceof extends of delete void".split())
    _CONT_NEXT = frozenset(". ?. ? : && || ?? + - * / % | & => ( [".split())
    _CONT_NEXT_KW = frozenset("in instanceof extends of as satisfies".split())

    def _expr_end(self, i: int) -> int:
        """End token index of an expression starting at ``i`` (statement-ish boundary with ASI)."""
        start = i
        start_line = self.toks[i].line if i < len(self.toks) else 0
        while i < len(self.toks):
            t = self.toks[i]
            if i > start:
                prev = self.toks[i - 1]
                if t.line > prev.line:
                    prev_cont = (prev.kind == "punct" and prev.value in self._CONT_PREV) or \
                        (prev.kind == "id" and prev.value in self._CONT_PREV_KW)
                    next_cont = (t.kind == "punct" and t.value in self._CONT_NEXT) or \
                        (t.kind == "id" and t.value in self._CONT_NEXT_KW)
                    if not prev_cont and not next_cont:
                        return i - 1
            if t.kind == "punct" and t.value in "([{" and i in self.match:
                i = self.match[i] + 1
                continue
            if t.kind == "punct" and t.value in (";", ",", ")", "]", "}"):
                return i - 1
            if t.kind == "id" and t.value in ("const", "let", "var", "function", "class", "export", "import") \
                    and t.line > start_line:
                return i - 1
            i += 1
        return max(0, len(self.toks) - 1)

    def _add_decl(self, name: str, kind: str, name_idx: int, start: int, end: int, sig: str,
                  bases: list[str] | None = None, decl_kw_idx: int | None = None, is_async: bool = False) -> _Decl:
        t = self.toks[name_idx]
        end_tok = self.toks[min(end, len(self.toks) - 1)]
        line = self._statement_start_line(decl_kw_idx if decl_kw_idx is not None else name_idx)
        sym = Symbol(name=name, qualname=name, kind=kind, line=t.line, end_line=max(end_tok.line, t.line), col=t.col,
                     signature=sig, docstring=self._doc_for(line), bases=bases or [], is_async=is_async, exported=False)
        d = _Decl(sym, start, end)
        self.decls.append(d)
        self.decl_name_idx.add(name_idx)
        if decl_kw_idx is not None and decl_kw_idx in self.pending_export:
            how = self.pending_export[decl_kw_idx]
            self.exports["default" if how == "default" else name] = name
        return d

    # ------------------------------------------------------------------ main
    def parse(self) -> None:
        i = 0
        n = len(self.toks)
        while i < n:
            t = self.toks[i]
            prev = self.t(i - 1)
            after_dot = prev is not None and prev.kind == "punct" and prev.value in (".", "?.")
            if t.kind == "id" and not after_dot:
                v = t.value
                handler = {
                    "import": self._import, "export": self._export, "function": self._function,
                    "class": self._class, "const": self._var, "let": self._var, "var": self._var,
                    "interface": self._ts_decl, "type": self._ts_decl, "enum": self._ts_decl,
                    "module": self._module_exports, "exports": self._module_exports, "require": self._require_bare,
                    "async": self._async,
                }.get(v)
                if handler is not None:
                    nxt = handler(i)
                    if nxt is not None and nxt > i:
                        i = nxt
                        continue
            i += 1
        self._scan_calls()

    # ------------------------------------------------------------------ imports / exports
    def _import(self, i: int) -> int | None:
        if self.is_(i + 1, "("):
            if self.t(i + 2) and self.toks[i + 2].kind in ("str", "tmpl"):
                self.imports.append(ImportRec(module=self.toks[i + 2].value, line=self.toks[i].line, kind="dynamic",
                                              raw=self.toks[i + 2].value))
            return None
        if self.is_(i + 1, "."):
            return None
        j = i + 1
        if self.is_(j, "type") and not self.is_(j + 1, ",") and not self.is_(j + 1, "from"):
            j += 1
        line = self.toks[i].line
        if self.t(j) and self.toks[j].kind == "str":
            spec = self.toks[j].value
            self.imports.append(ImportRec(module=spec, line=line, kind="esm", raw=spec))
            return j + 1
        bindings: list[tuple[str | None, str]] = []  # (imported name, local)
        while j < len(self.toks) and not self.is_(j, "from") and not self.is_(j, ";"):
            tk = self.toks[j]
            if tk.value == "{" and j in self.match:
                k = j + 1
                end = self.match[j]
                while k < end:
                    if self.is_id(k):
                        if self.toks[k].value == "type" and self.is_id(k + 1):
                            k += 1
                        name = self.toks[k].value
                        local = name
                        if self.is_(k + 1, "as") and self.is_id(k + 2):
                            local = self.toks[k + 2].value
                            k += 2
                        bindings.append((name, local))
                    elif self.toks[k].kind == "str" and self.is_(k + 1, "as") and self.is_id(k + 2):
                        bindings.append((self.toks[k].value, self.toks[k + 2].value))
                        k += 2
                    k += 1
                j = end + 1
                continue
            if tk.value == "*" and self.is_(j + 1, "as") and self.is_id(j + 2):
                bindings.append(("*", self.toks[j + 2].value))
                j += 3
                continue
            if tk.kind == "id" and tk.value not in ("type",):
                bindings.append(("default", tk.value))
            j += 1
        if self.is_(j, "from") and self.t(j + 1) and self.toks[j + 1].kind == "str":
            spec = self.toks[j + 1].value
            for name, local in bindings:
                self.imports.append(ImportRec(module=spec, line=line, kind="esm", name=name, alias=local, raw=spec))
            if not bindings:
                self.imports.append(ImportRec(module=spec, line=line, kind="esm", raw=spec))
            self.decl_name_idx.update(range(i, j + 2))
            return j + 2
        return j

    def _export(self, i: int) -> int | None:
        j = i + 1
        line = self.toks[i].line
        if self.is_(j, "default"):
            k = j + 1
            if self.is_(k, "async"):
                k += 1
            if self.is_(k, "abstract"):
                k += 1
            if self.is_(k, "function") or self.is_(k, "class"):
                self.pending_export[k] = "default"
                if self.is_(k, "function") and (self.is_(k + 1, "(") or (self.is_(k + 1, "*") and self.is_(k + 2, "("))):
                    self._function(k, anonymous_name="default")
                    return k + 1
                if self.is_(k, "class") and (self.is_(k + 1, "{") or self.is_(k + 1, "extends")):
                    self._class(k)
                    return k + 1
                return k
            if self.is_id(k) and (self.is_(k + 1, ";") or (self.t(k + 1) and self.toks[k + 1].line > self.toks[k].line)
                                  or self.t(k + 1) is None):
                self.exports["default"] = self.toks[k].value
                return k + 1
            return k
        if self.is_(j, "*"):
            k = j + 1
            alias = None
            if self.is_(k, "as") and self.is_id(k + 1):
                alias = self.toks[k + 1].value
                k += 2
            if self.is_(k, "from") and self.t(k + 1) and self.toks[k + 1].kind == "str":
                spec = self.toks[k + 1].value
                self.imports.append(ImportRec(module=spec, line=line, kind="export_all", name=None, alias=alias, raw=spec))
                if alias:
                    self.exports[alias] = alias
                return k + 2
            return k
        if self.is_(j, "type") and self.is_(j + 1, "{"):
            j += 1
        if self.is_(j, "{") and j in self.match:
            end = self.match[j]
            pairs: list[tuple[str, str]] = []
            k = j + 1
            while k < end:
                if self.is_id(k) or self.toks[k].kind == "str":
                    name = self.toks[k].value
                    exported = name
                    if self.is_(k + 1, "as") and (self.is_id(k + 2) or (self.t(k + 2) and self.toks[k + 2].kind == "str")):
                        exported = self.toks[k + 2].value
                        k += 2
                    pairs.append((name, exported))
                k += 1
            k = end + 1
            self.decl_name_idx.update(range(j, end + 1))
            if self.is_(k, "from") and self.t(k + 1) and self.toks[k + 1].kind == "str":
                spec = self.toks[k + 1].value
                for name, exported in pairs:
                    self.imports.append(ImportRec(module=spec, line=line, kind="reexport", name=name, alias=exported, raw=spec))
                    self.exports[exported] = exported
                return k + 2
            for name, exported in pairs:
                self.exports[exported] = name
            return k
        # export <declaration>
        k = j
        while self.is_id(k) and self.toks[k].value in ("declare", "abstract", "async"):
            k += 1
        if self.is_(k, "const") and self.is_(k + 1, "enum"):
            k += 1
        if self.is_id(k) and self.toks[k].value in ("function", "class", "const", "let", "var", "interface", "type", "enum"):
            self.pending_export[k] = "named"
            return k
        return None

    def _require_target(self, i: int) -> str | None:
        """``require('x')`` at ``i`` -> 'x'."""
        if self.is_(i, "require") and self.is_(i + 1, "(") and self.t(i + 2) and self.toks[i + 2].kind == "str":
            return self.toks[i + 2].value
        return None

    def _require_bare(self, i: int) -> int | None:
        spec = self._require_target(i)
        if spec is not None and not (self.t(i - 1) and self.toks[i - 1].value == "="):
            self.imports.append(ImportRec(module=spec, line=self.toks[i].line, kind="require", raw=spec))
            return i + 4
        return None

    def _module_exports(self, i: int) -> int | None:
        # module.exports = X | module.exports = { a, b: c } | exports.name = ... | module.exports.name = ...
        j = i
        is_module = self.toks[i].value == "module"
        if is_module:
            if not (self.is_(i + 1, ".") and self.is_(i + 2, "exports")):
                return None
            j = i + 2
        elif self.t(i - 1) and self.toks[i - 1].value in ("const", "let", "var"):
            return None
        if is_module and self.is_(j + 1, "="):
            k = j + 2
            if self.is_(k, "{") and k in self.match:
                end = self.match[k]
                m = k + 1
                while m < end:
                    tk = self.toks[m]
                    if tk.kind == "punct" and tk.value in "([{" and m in self.match:
                        m = self.match[m] + 1
                        continue
                    if self.is_id(m) and (self.is_(m + 1, ",") or m + 1 == end):
                        self.exports[tk.value] = tk.value
                        self.decl_name_idx.add(m)
                    elif self.is_id(m) and self.is_(m + 1, ":") and self.is_id(m + 2) and \
                            (self.is_(m + 3, ",") or m + 3 == end):
                        self.exports[tk.value] = self.toks[m + 2].value
                        self.decl_name_idx.update((m, m + 2))
                        m += 2
                    elif self.is_id(m) and self.is_(m + 1, "("):
                        self.exports[tk.value] = tk.value
                    m += 1
                return k + 1
            if self.is_id(k) and self.toks[k].value not in ("function", "class", "require"):
                self.exports["default"] = self.toks[k].value
                return None
            if self.is_(k, "function") or self.is_(k, "class"):
                self.pending_export[k] = "default"
            return None
        if self.is_(j + 1, ".") and self.is_id(j + 2) and self.is_(j + 3, "="):
            name = self.toks[j + 2].value
            k = j + 4
            if self.is_id(k) and not self.toks[k].value in KEYWORDS:
                self.exports[name] = self.toks[k].value
            else:
                self.exports[name] = name
                fn = self._function_value(k, name, j + 2)
                if fn is not None:
                    return fn
            return k
        return None

    # ------------------------------------------------------------------ declarations
    def _params_sig(self, open_idx: int) -> str:
        close = self.match.get(open_idx, open_idx)
        return "(" + _join(self.toks[open_idx + 1:close]) + ")"

    def _body_after_params(self, close_paren: int) -> tuple[int, str]:
        """Return (index of '{' of the body or -1, return type text)."""
        k = close_paren + 1
        ret = ""
        if self.is_(k, ":"):
            stop = self._skip_type_annotation(k + 1, ("{", ";"))
            ret = _join(self.toks[k + 1:stop])
            k = stop
        if self.is_(k, "{"):
            return k, ret
        return -1, ret

    def _function(self, i: int, anonymous_name: str | None = None) -> int | None:
        j = i + 1
        is_async = self.is_(i - 1, "async")
        if self.is_(j, "*"):
            j += 1
        if self.is_id(j) and not self.is_(j, "("):
            name_idx = j
            name = self.toks[j].value
            j += 1
        elif anonymous_name and self.is_(j, "("):
            name_idx = i
            name = anonymous_name
        else:
            return None
        if self.is_(j, "<") :
            j = self._skip_generics(j)
        if not self.is_(j, "("):
            return None
        close = self.match.get(j)
        if close is None:
            return None
        body, ret = self._body_after_params(close)
        end = self.match.get(body, close) if body >= 0 else close
        sig = f"{'async ' if is_async else ''}function {name}{self._params_sig(j)}" + (f": {ret}" if ret else "")
        self._add_decl(name, "function", name_idx, i, end, sig, decl_kw_idx=i, is_async=is_async)
        return j + 1

    def _skip_generics(self, j: int) -> int:
        depth = 0
        while j < len(self.toks):
            v = self.toks[j].value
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
            j += 1
        return j

    def _async(self, i: int) -> int | None:
        if self.is_(i + 1, "function"):
            return i + 1
        return None

    def _class(self, i: int) -> int | None:
        j = i + 1
        if self.is_id(j) and self.toks[j].value not in ("extends", "implements"):
            name_idx = j
            name = self.toks[j].value
            j += 1
        else:
            # class expression: `const X = class ...` handled by _var; anonymous default export
            if self.pending_export.get(i) == "default":
                name_idx, name = i, "default"
            else:
                return None
        if self.is_(j, "<"):
            j = self._skip_generics(j)
        bases: list[str] = []
        while j < len(self.toks) and not self.is_(j, "{"):
            if self.toks[j].value in ("extends", "implements", ","):
                k = j + 1
                parts = []
                while (self.is_id(k) and self.toks[k].value not in ("extends", "implements")) or self.is_(k, "."):
                    parts.append(self.toks[k].value)
                    k += 1
                if parts:
                    bases.append("".join(parts))
                    self.calls.append((j + 1, Ref(name="".join(parts), kind="inherit", line=self.toks[j + 1].line,
                                                  col=self.toks[j + 1].col)))
                if self.is_(k, "<"):
                    k = self._skip_generics(k)
                j = k
                continue
            j += 1
        if not self.is_(j, "{") or j not in self.match:
            return None
        end = self.match[j]
        sig = f"class {name}" + (f" extends {bases[0]}" if bases else "")
        cls = self._add_decl(name, "class", name_idx, i, end, sig, bases=bases, decl_kw_idx=i)
        self._class_members(cls, j + 1, end)
        return j + 1

    _MODIFIERS = {"static", "public", "private", "protected", "readonly", "abstract", "override", "async", "get", "set",
                  "declare", "accessor"}

    def _class_members(self, cls: _Decl, start: int, end: int) -> None:
        k = start
        while k < end:
            member_start = k
            t = self.toks[k]
            if t.value in (";", ","):
                k += 1
                continue
            if t.value == "@":
                k += 2
                while self.is_(k, ".") and self.is_id(k + 1):
                    k += 2
                if self.is_(k, "(") and k in self.match:
                    k = self.match[k] + 1
                continue
            is_async = False
            while self.is_id(k) and self.toks[k].value in self._MODIFIERS and not self.is_(k + 1, "(") \
                    and not self.is_(k + 1, "=") and not self.is_(k + 1, ":") and not self.is_(k + 1, ";"):
                if self.toks[k].value == "async":
                    is_async = True
                k += 1
            if self.is_(k, "*"):
                k += 1
            name_idx: int | None
            if self.is_(k, "[") and k in self.match:  # computed name
                k = self.match[k] + 1
                name_idx = None
            elif self.t(k) and self.toks[k].kind in ("id", "str", "num"):
                name_idx = k
                k += 1
            else:
                k = member_start + 1
                continue
            if self.is_(k, "?") or self.is_(k, "!"):
                k += 1
            if self.is_(k, "<"):
                k = self._skip_generics(k)
            if self.is_(k, "(") and k in self.match:
                close = self.match[k]
                body, ret = self._body_after_params(close)
                mend = self.match.get(body, close) if body >= 0 else close
                if name_idx is not None:
                    name = self.toks[name_idx].value
                    sig = f"{'async ' if is_async else ''}{name}{self._params_sig(k)}" + (f": {ret}" if ret else "")
                    d = self._add_decl(name, "method", name_idx, name_idx, mend, sig, is_async=is_async)
                    d.sym.qualname = f"{cls.sym.name}.{name}"
                else:
                    self.decl_name_idx.add(k - 1)
                k = mend + 1
                continue
            if name_idx is not None:
                self.decl_name_idx.add(name_idx)
            if self.is_(k, ":"):
                k = self._skip_type_annotation(k + 1, (";", "=", "}"), newline_from=self.toks[k].line)
            if self.is_(k, "="):
                fn_end = self._function_value(k + 1, self.toks[name_idx].value if name_idx is not None else "?",
                                              name_idx, kind="method")
                if fn_end is not None and name_idx is not None:
                    d = self.decls[-1]
                    d.sym.qualname = f"{cls.sym.name}.{self.toks[name_idx].value}"
                    k = max(fn_end, d.end + 1)
                    continue
                k = self._expr_end(k + 1) + 1
            if k <= member_start:
                k = member_start + 1

    def _function_value(self, k: int, name: str, name_idx: int | None, kind: str = "function",
                        decl_kw_idx: int | None = None) -> int | None:
        """Recognise an arrow function / function expression starting at token ``k``."""
        start = k
        is_async = False
        if self.is_(k, "async"):
            is_async = True
            k += 1
        if self.is_(k, "function"):
            j = k + 1
            if self.is_(j, "*"):
                j += 1
            if self.is_id(j):
                j += 1
            if self.is_(j, "(") and j in self.match:
                close = self.match[j]
                body, ret = self._body_after_params(close)
                end = self.match.get(body, close) if body >= 0 else close
                sig = f"{'async ' if is_async else ''}function {name}{self._params_sig(j)}"
                if name_idx is not None:
                    self._add_decl(name, kind, name_idx, start, end, sig, decl_kw_idx=decl_kw_idx, is_async=is_async)
                return j + 1
            return None
        if self.is_(k, "<"):
            k = self._skip_generics(k)
        params = ""
        if self.is_(k, "(") and k in self.match:
            close = self.match[k]
            after = close + 1
            if self.is_(after, ":"):
                after = self._skip_type_annotation(after + 1, ("=>", ";"))
            if not self.is_(after, "=>"):
                return None
            params = self._params_sig(k)
            arrow = after
        elif self.is_id(k) and self.is_(k + 1, "=>"):
            params = f"({self.toks[k].value})"
            arrow = k + 1
        else:
            return None
        if self.is_(arrow + 1, "{") and (arrow + 1) in self.match:
            end = self.match[arrow + 1]
        else:
            end = self._expr_end(arrow + 1)
        sig = f"const {name} = {'async ' if is_async else ''}{params} =>" if kind == "function" else \
            f"{name} = {'async ' if is_async else ''}{params} =>"
        if name_idx is not None:
            self._add_decl(name, kind, name_idx, start, end, sig, decl_kw_idx=decl_kw_idx, is_async=is_async)
        return arrow + 1

    def _var(self, i: int) -> int | None:
        j = i + 1
        line = self.toks[i].line
        if self.is_(j, "{") and j in self.match:
            end = self.match[j]
            if self.is_(end + 1, "="):
                spec = self._require_target(end + 2)
                if spec is not None:
                    k = j + 1
                    while k < end:
                        if self.is_id(k):
                            name = self.toks[k].value
                            local = name
                            if self.is_(k + 1, ":") and self.is_id(k + 2):
                                local = self.toks[k + 2].value
                                k += 2
                            self.imports.append(ImportRec(module=spec, line=line, kind="require", name=name, alias=local, raw=spec))
                        k += 1
                    return end + 6
            return None
        if not self.is_id(j):
            return None
        name_idx = j
        name = self.toks[j].value
        k = j + 1
        if self.is_(k, "!"):
            k += 1
        if self.is_(k, ":"):
            k = self._skip_type_annotation(k + 1, ("=", ";", ","))
        if not self.is_(k, "="):
            return None
        k += 1
        spec = self._require_target(k)
        if spec is not None:
            self.imports.append(ImportRec(module=spec, line=line, kind="require", name=None, alias=name, raw=spec))
            self.decl_name_idx.add(name_idx)
            return k + 4
        if self.is_(k, "class"):
            res = self._class_expr(k, name, name_idx, i)
            if res is not None:
                return res
        fn = self._function_value(k, name, name_idx, decl_kw_idx=i)
        if fn is not None:
            return fn
        if self._top_level(i):
            end = self._expr_end(k)
            text = _join(self.toks[k:min(end + 1, k + 12)])
            sig = f"{self.toks[i].value} {name} = {text if len(text) <= 60 else text[:57] + '...'}"
            self._add_decl(name, "variable", name_idx, i, end, sig, decl_kw_idx=i)
            return k
        return None

    def _class_expr(self, k: int, name: str, name_idx: int, kw_idx: int) -> int | None:
        j = k + 1
        if self.is_id(j) and self.toks[j].value not in ("extends", "implements"):
            j += 1
        bases = []
        while j < len(self.toks) and not self.is_(j, "{"):
            if self.toks[j].value == "extends" and self.is_id(j + 1):
                m = j + 1
                parts = []
                while (self.is_id(m) and self.toks[m].value not in ("extends", "implements")) or self.is_(m, "."):
                    parts.append(self.toks[m].value)
                    m += 1
                if parts:
                    bname = "".join(parts)
                    bases.append(bname)
                    self.calls.append((j + 1, Ref(name=bname, kind="inherit", line=self.toks[j + 1].line,
                                                  col=self.toks[j + 1].col)))
                j = m
                continue
            j += 1
        if j not in self.match:
            return None
        end = self.match[j]
        cls = self._add_decl(name, "class", name_idx, kw_idx, end, f"class {name}", bases=bases, decl_kw_idx=kw_idx)
        self._class_members(cls, j + 1, end)
        return j + 1

    def _top_level(self, i: int) -> bool:
        return 0 <= i < len(self.brace_depth) and self.brace_depth[i] == 0

    def _ts_decl(self, i: int) -> int | None:
        v = self.toks[i].value
        prev = self.t(i - 1)
        if prev is not None and not (prev.kind == "punct" and prev.value in (";", "}", "{")) and \
                prev.value not in ("export", "declare", "const") and prev.line == self.toks[i].line:
            return None
        if not self.is_id(i + 1):
            return None
        name_idx = i + 1
        name = self.toks[i + 1].value
        j = i + 2
        if self.is_(j, "<"):
            j = self._skip_generics(j)
        if v == "type":
            if not self.is_(j, "="):
                return None
            end = self._expr_end(j + 1)
            sig = f"type {name} = " + _join(self.toks[j + 1:min(end + 1, j + 15)])
            self._add_decl(name, "type", name_idx, i, end, sig[:120], decl_kw_idx=i)
            return j + 1
        while j < len(self.toks) and not self.is_(j, "{") and j - i < 40:
            j += 1
        if not self.is_(j, "{") or j not in self.match:
            return None
        end = self.match[j]
        kind = "interface" if v == "interface" else "enum"
        self._add_decl(name, kind, name_idx, i, end, f"{v} {name}", decl_kw_idx=i)
        return end + 1 if kind == "interface" else j + 1

    # ------------------------------------------------------------------ calls and references
    _BAD_TYPE_ARG_PUNCTS = frozenset("; && || == === != !== <= >= = += -= *= /= %= ++ --".split())

    def _generic_call_paren(self, lt_idx: int) -> int | None:
        """If ``lt_idx`` starts a TypeScript ``<TypeArgs>(`` call, return the index of ``(``."""
        if not self.is_(lt_idx, "<"):
            return None
        depth = 0
        j = lt_idx
        limit = min(len(self.toks), lt_idx + 80)
        start_line = self.toks[lt_idx].line
        while j < limit:
            t = self.toks[j]
            if t.line - start_line > 8:
                return None
            if t.kind == "punct":
                if t.value in self._BAD_TYPE_ARG_PUNCTS:
                    return None
                if t.value in "([{" and j in self.match:
                    j = self.match[j] + 1
                    continue
                if t.value == "<":
                    depth += 1
                elif t.value == ">":
                    depth -= 1
                    if depth == 0:
                        return j + 1 if self.is_(j + 1, "(") else None
                elif t.value == ">>":
                    depth -= 2
                    if depth <= 0:
                        return j + 1 if depth == 0 and self.is_(j + 1, "(") else None
            j += 1
        return None

    def _scan_calls(self) -> None:
        toks = self.toks
        for i, t in enumerate(toks):
            if t.kind != "id" or i in self.decl_name_idx:
                continue
            prev = self.t(i - 1)
            if prev is not None and prev.kind == "punct" and prev.value in (".", "?."):
                continue  # part of a chain; handled from its head
            # collect chain a.b.c
            parts = [t.value]
            k = i
            while self.t(k + 1) and toks[k + 1].value in (".", "?.") and self.is_id(k + 2):
                parts.append(toks[k + 2].value)
                k += 2
            last = k
            open_idx: int | None = None
            if self.is_(last + 1, "("):
                open_idx = last + 1
            elif self.is_(last + 1, "?.") and self.is_(last + 2, "("):
                open_idx = last + 2
            elif self.is_(last + 1, "<"):
                open_idx = self._generic_call_paren(last + 1)
            head = parts[0]
            if open_idx is not None:
                if head in CALL_EXCLUDE and len(parts) == 1:
                    continue
                if head in ("require",) and len(parts) == 1:
                    continue
                close = self.match.get(open_idx)
                if close is not None and len(parts) == 1:
                    after = close + 1
                    if self.is_(after, "{") or (self.is_(after, ":") and prev is not None and prev.value in ("{", ",", ";", "}")):
                        continue  # method shorthand definition
                kind = "new" if prev is not None and prev.value == "new" else "call"
                self.calls.append((i, Ref(name=".".join(parts), kind=kind, line=t.line, col=t.col)))
            else:
                if head in KEYWORDS:
                    continue
                nxt = self.t(last + 1)
                if nxt is not None and nxt.value == ":" and prev is not None and prev.value in ("{", ","):
                    continue  # object key
                if nxt is not None and nxt.value == "=>":
                    continue  # arrow parameter
                self.names.append((i, Ref(name=".".join(parts), kind="attribute" if len(parts) > 1 else "name",
                                          line=t.line, col=t.col)))

    # ------------------------------------------------------------------ assembly
    def _local_types(self, start: int, end: int) -> dict[str, str]:
        """Best-effort variable types inside a function: ``x: Cls`` and ``const x = new Cls(...)``."""
        types: dict[str, str] = {}
        toks = self.toks
        for k in range(start, min(end, len(toks) - 2)):
            t = toks[k]
            if t.kind != "id":
                continue
            colon = k + 2 if self.is_(k + 1, "?") else k + 1
            if self.is_(colon, ":") and self.is_id(colon + 1) and toks[colon + 1].value[:1].isupper() \
                    and not self.is_(colon + 2, ".") and self.t(k - 1) is not None \
                    and toks[k - 1].value in ("(", ",", "let", "const", "var"):
                types.setdefault(t.value, toks[colon + 1].value)
            elif t.value in ("const", "let", "var") and self.is_id(k + 1) and self.is_(k + 2, "=") \
                    and self.is_(k + 3, "new") and self.is_id(k + 4) and toks[k + 4].value[:1].isupper():
                types.setdefault(toks[k + 1].value, toks[k + 4].value)
        return types

    def build(self, module: str) -> FileIndex:
        self.parse()
        fi = FileIndex(path=self.path, lang=self.lang, module=module, lines=self.src.count("\n") + 1)
        decls = sorted(self.decls, key=lambda d: (d.start, -(d.end - d.start)))
        # parents / qualnames via active enclosing stack (O(D * depth))
        active_parents: list[_Decl] = []
        for d in decls:
            if active_parents:
                active_parents = [p for p in active_parents if p.end >= d.start]
            parent = None
            for p in active_parents:
                if p.start <= d.start and d.end <= p.end and (p.start, p.end) != (d.start, d.end):
                    if parent is None or (p.end - p.start) < (parent.end - parent.start):
                        parent = p
            if parent is not None:
                if d.sym.kind == "method" and "." in d.sym.qualname:
                    d.sym.parent = parent.sym.qualname
                    if not d.sym.qualname.startswith(parent.sym.qualname + "."):
                        d.sym.qualname = f"{parent.sym.qualname}.{d.sym.name}"
                else:
                    d.sym.parent = parent.sym.qualname
                    d.sym.qualname = f"{parent.sym.qualname}.{d.sym.name}"
            if d.sym.kind in ("function", "method", "class"):
                active_parents.append(d)
        # exports
        top = {d.sym.name: d for d in decls if d.sym.parent is None}
        exported_locals = set(self.exports.values())
        for d in decls:
            if d.sym.parent is None:
                d.sym.exported = d.sym.name in exported_locals
        for d in decls:
            if d.sym.parent is not None:
                root = d.sym.qualname.split(".")[0]
                d.sym.exported = bool(top.get(root) and top[root].sym.exported and top[root].sym.kind == "class")
        # comments inside symbol spans (line comments) for search (sweep O((C + D) * depth))
        line_comments = sorted((c for c in self.comments if not c.jsdoc), key=lambda c: c.line)
        if line_comments and decls:
            decls_by_line = sorted(decls, key=lambda d: (d.sym.line, -(d.sym.end_line - d.sym.line)))
            starts_by_line: dict[int, _Decl] = {}
            for d in decls:
                starts_by_line.setdefault(d.sym.line, d)
            c_active: list[_Decl] = []
            d_ptr = 0
            for c in line_comments:
                while d_ptr < len(decls_by_line) and decls_by_line[d_ptr].sym.line <= c.line:
                    c_active.append(decls_by_line[d_ptr])
                    d_ptr += 1
                if c_active:
                    c_active = [d for d in c_active if d.sym.end_line >= c.line]
                best = min(c_active, key=lambda d: d.sym.end_line - d.sym.line) if c_active else None
                if best is None:
                    best = starts_by_line.get(c.end_line + 1)
                if best is not None:
                    text = _clean_jsdoc(c.text) if c.block else c.text
                    best.sym.comments = (best.sym.comments + " " + text).strip()[:2000]
        # scope assignment for calls/names via sorted sweep (O((R + D) * depth))
        ranges = [d for d in decls if d.sym.kind in ("function", "method", "class")]
        imported = {imp.alias for imp in self.imports if imp.alias}
        known = set(top) | imported
        type_cache: dict[int, dict[str, str]] = {}

        def _sweep_scopes(items: list[tuple[int, Ref]], is_calls: bool) -> list[Ref]:
            ordered = sorted(items, key=lambda x: x[0])
            r_ptr = 0
            active: list[_Decl] = []
            out: list[Ref] = []
            for idx, ref in ordered:
                if not is_calls:
                    head = ref.name.split(".")[0]
                    if head not in known and head != "this":
                        continue
                while r_ptr < len(ranges) and ranges[r_ptr].start <= idx:
                    active.append(ranges[r_ptr])
                    r_ptr += 1
                if active:
                    active = [d for d in active if d.end >= idx]
                best = min(active, key=lambda d: d.end - d.start) if active else None
                ref.scope = best.sym.qualname if best else None
                if is_calls:
                    head, _, rest = ref.name.partition(".")
                    if rest and head not in known and head not in ("this", "super"):
                        enclosing = sorted((d for d in active if d.sym.kind != "class"), key=lambda d: d.end - d.start)
                        for d in enclosing:
                            key = id(d)
                            if key not in type_cache:
                                type_cache[key] = self._local_types(d.start, d.end)
                            if head in type_cache[key]:
                                ref.name = f"{type_cache[key][head]}.{rest}"
                                break
                out.append(ref)
            return out

        refs = _sweep_scopes(self.calls, True) + _sweep_scopes(self.names, False)
        refs.sort(key=lambda r: (r.line, r.col))
        doc = ""
        if self.comments and self.comments[0].jsdoc and self.comments[0].line <= 2:
            doc = _clean_jsdoc(self.comments[0].text)
        module_sym = Symbol(name=module.rsplit("/", 1)[-1], qualname="", kind="module", line=1, end_line=fi.lines,
                            signature=f"module {module}", docstring=doc[:2000])
        fi.symbols = [module_sym] + [d.sym for d in sorted(decls, key=lambda d: (d.sym.line, d.sym.col))]
        fi.imports = self.imports
        fi.refs = refs
        fi.exports = dict(self.exports)
        return fi


def parse_js(source: str, path: str, module: str | None = None) -> FileIndex:
    norm_path = path.replace("\\", "/")
    lang = "typescript" if norm_path.endswith((".ts", ".tsx", ".mts", ".cts")) else "javascript"
    mod = module or js_module_name(norm_path)
    try:
        return JsParser(source, norm_path, lang).build(mod)
    except RecursionError as e:  # pragma: no cover - defensive
        lines = source.count("\n") + 1
        return FileIndex(path=norm_path, lang=lang, module=mod, error=f"parse error: {e}", lines=lines,
                         symbols=[Symbol(name=mod.rsplit("/", 1)[-1], qualname="", kind="module", line=1,
                                         end_line=lines, signature=f"module {mod}")])
