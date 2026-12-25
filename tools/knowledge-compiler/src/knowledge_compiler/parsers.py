"""Parsers for Markdown, reStructuredText and plain text.

Every parser returns a :class:`~knowledge_compiler.doctree.Document`. The parsers are
line-based block parsers: they recognise the structural elements the extractor needs
(headings, lists with nested content, fenced/literal code with a language, tables and
admonitions) and keep 1-based source line numbers for provenance.
"""
from __future__ import annotations

import re
from pathlib import Path

from .doctree import (
    Admonition,
    Block,
    CodeBlock,
    Document,
    ListBlock,
    ListItem,
    Paragraph,
    Quote,
    Section,
    Table,
    build_tree,
)

ADMONITION_KINDS = {
    "warning": "warning", "warn": "warning", "danger": "danger", "caution": "caution",
    "important": "important", "note": "note", "tip": "tip", "info": "info", "hint": "tip",
    "attention": "warning", "error": "danger", "notice": "note",
}

_FENCE_RE = re.compile(r"^(\s*)(`{3,}|~{3,})\s*(.*)$")
_ATX_RE = re.compile(r"^ {0,3}(#{1,6})(?:\s+(.*?))?\s*#*\s*$")
_SETEXT_RE = re.compile(r"^ {0,3}(=+|-+)\s*$")
_MD_LIST_RE = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])(\s+)(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_HR_RE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_ADMON_PARA_RE = re.compile(
    r"^\s*(?:[\u26a0\u2757\u2139\ufe0f\U0001f4a1\U0001f6d1]\s*)?(\*\*|__)?"
    r"(warning|danger|caution|important|note|tip|info|attention|hint)\b"
    r"\s*(:)?\s*(\*\*|__)?\s*([:!\-\u2014])?\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_GH_ALERT_RE = re.compile(r"^\s*\[!(\w+)\]\s*(.*)$")
_MKDOCS_ADMON_RE = re.compile(r"^(\s*)(?:!!!|\?\?\?\+?)\s*(\w+)(?:\s+\"(.*?)\")?\s*$")
_COLON_ADMON_RE = re.compile(r"^\s*:::+\s*\{?(\w+)\}?\s*(.*)$")


def _indent(line: str) -> int:
    expanded = _expand(line)
    return len(expanded) - len(expanded.lstrip(" ")) if expanded.strip() else 10**6


def _expand(line: str) -> str:
    return line.replace("\t", "    ")


def _dedent(lines: list[str], n: int) -> list[str]:
    out = []
    for ln in lines:
        k = 0
        while k < n and k < len(ln) and ln[k] == " ":
            k += 1
        out.append(ln[k:])
    return out


def _admon_kind(word: str) -> str | None:
    return ADMONITION_KINDS.get(word.strip().lower())


# --------------------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------------------


class MarkdownParser:
    list_re = _MD_LIST_RE

    def parse(self, text: str, path: str = "<string>") -> Document:
        lines = [_expand(l) for l in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        flat: list[tuple[Section, list[Block]]] = []
        cur = Section(title="", level=0, line=0)
        buf: list[str] = []
        buf_start = 1
        in_fence: str | None = None
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            if in_fence is not None:
                buf.append(line)
                m = _FENCE_RE.match(line)
                if m and m.group(2)[0] == in_fence[0] and len(m.group(2)) >= len(in_fence) and not m.group(3).strip():
                    in_fence = None
                i += 1
                continue
            fm = _FENCE_RE.match(line)
            if fm:
                in_fence = fm.group(2)
                buf.append(line)
                i += 1
                continue
            hm = _ATX_RE.match(line)
            setext = (
                i + 1 < n
                and line.strip()
                and _SETEXT_RE.match(lines[i + 1])
                and not self.list_re.match(line)
                and not line.lstrip().startswith((">", "|"))
                and (i == 0 or not lines[i - 1].strip())
                and _indent(line) < 4
            )
            if hm or setext:
                flat.append((cur, self.parse_blocks(buf, buf_start)))
                if hm:
                    title = (hm.group(2) or "").strip()
                    cur = Section(title=_strip_md(title), level=len(hm.group(1)), line=i + 1)
                    i += 1
                else:
                    level = 1 if lines[i + 1].strip().startswith("=") else 2
                    cur = Section(title=_strip_md(line.strip()), level=level, line=i + 1)
                    i += 2
                buf = []
                buf_start = i + 1
                continue
            buf.append(line)
            i += 1
        flat.append((cur, self.parse_blocks(buf, buf_start)))
        return build_tree(flat, path, "markdown", text)

    # -- blocks -----------------------------------------------------------------------
    def parse_blocks(self, lines: list[str], base: int) -> list[Block]:
        blocks: list[Block] = []
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            stripped = line.strip()
            if not stripped:
                i += 1
                continue
            if stripped.startswith("<!--"):
                while i < n and "-->" not in lines[i]:
                    i += 1
                i += 1
                continue
            fm = _FENCE_RE.match(line)
            if fm:
                i = self._fence(lines, i, base, fm, blocks)
                continue
            mk = _MKDOCS_ADMON_RE.match(line)
            if mk:
                ind = len(mk.group(1))
                body: list[str] = []
                j = i + 1
                while j < n and (not lines[j].strip() or _indent(lines[j]) > ind):
                    body.append(lines[j])
                    j += 1
                inner = self.parse_blocks(_dedent(body, ind + 4), base + i + 1)
                kind = _admon_kind(mk.group(2)) or "note"
                text = _blocks_text(inner)
                if mk.group(3):
                    text = (mk.group(3) + ": " + text).strip()
                blocks.append(Admonition(kind=kind, text=text, blocks=inner, line=base + i))
                i = j
                continue
            cm = _COLON_ADMON_RE.match(line)
            if cm and _admon_kind(cm.group(1)):
                j = i + 1
                body = []
                while j < n and not lines[j].strip().startswith(":::"):
                    body.append(lines[j])
                    j += 1
                inner = self.parse_blocks(body, base + i + 1)
                text = _blocks_text(inner)
                if cm.group(2).strip():
                    text = (cm.group(2).strip() + ": " + text).strip()
                blocks.append(Admonition(kind=_admon_kind(cm.group(1)) or "note", text=text, blocks=inner, line=base + i))
                i = j + 1
                continue
            if stripped.startswith(">"):
                j = i
                body = []
                while j < n and lines[j].strip().startswith(">"):
                    s = lines[j].strip()[1:]
                    body.append(s[1:] if s.startswith(" ") else s)
                    j += 1
                blocks.append(self._quote(body, base + i))
                i = j
                continue
            if "|" in line and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]) and "-" in lines[i + 1]:
                j = i + 2
                rows = []
                while j < n and "|" in lines[j] and lines[j].strip():
                    rows.append(_split_row(lines[j]))
                    j += 1
                blocks.append(Table(headers=_split_row(line), rows=rows, line=base + i))
                i = j
                continue
            if _HR_RE.match(line):
                i += 1
                continue
            lm = self.list_re.match(line)
            if lm:
                i = self._list(lines, i, base, blocks)
                continue
            if _indent(line) >= 4:
                j = i
                body = []
                while j < n and (not lines[j].strip() or _indent(lines[j]) >= 4):
                    body.append(lines[j])
                    j += 1
                while body and not body[-1].strip():
                    body.pop()
                blocks.append(CodeBlock(code="\n".join(_dedent(body, 4)), lang="", line=base + i))
                i = j
                continue
            # paragraph
            j = i
            body = []
            while j < n and lines[j].strip():
                if j > i and (
                    _FENCE_RE.match(lines[j])
                    or self.list_re.match(lines[j])
                    or lines[j].strip().startswith(">")
                    or ("|" in lines[j] and j + 1 < n and _TABLE_SEP_RE.match(lines[j + 1]))
                ):
                    break
                body.append(lines[j].strip())
                j += 1
            text = "\n".join(body)
            blocks.append(self._para(text, base + i))
            i = j
        return blocks

    def _para(self, text: str, line: int) -> Block:
        am = _ADMON_PARA_RE.match(text)
        if am and (am.group(1) or am.group(3) or am.group(4) or am.group(5)):
            kind = _admon_kind(am.group(2))
            if kind:
                return Admonition(kind=kind, text=_strip_md(am.group(6).strip()), line=line)
        return Paragraph(text=text, line=line)

    def _fence(self, lines: list[str], i: int, base: int, fm: re.Match, blocks: list[Block]) -> int:
        ind = len(fm.group(1))
        fence = fm.group(2)
        info = fm.group(3).strip()
        j = i + 1
        body = []
        n = len(lines)
        while j < n:
            m = _FENCE_RE.match(lines[j])
            if m and m.group(2)[0] == fence[0] and len(m.group(2)) >= len(fence) and not m.group(3).strip():
                break
            body.append(lines[j])
            j += 1
        lang = info.split()[0] if info else ""
        lang = lang.strip("{}.").lower()
        blocks.append(CodeBlock(code="\n".join(_dedent(body, ind)), lang=lang, line=base + i, info=info))
        return j + 1

    def _quote(self, body: list[str], line: int) -> Block:
        first = body[0] if body else ""
        gh = _GH_ALERT_RE.match(first)
        if gh and _admon_kind(gh.group(1)):
            rest = ([gh.group(2)] if gh.group(2).strip() else []) + body[1:]
            inner = self.parse_blocks(rest, line + 1)
            return Admonition(kind=_admon_kind(gh.group(1)) or "note", text=_blocks_text(inner), blocks=inner, line=line)
        inner = self.parse_blocks(body, line)
        if inner and isinstance(inner[0], Admonition):
            first_ad = inner[0]
            rest_blocks = inner[1:]
            text = "\n".join(t for t in [first_ad.text, _blocks_text(rest_blocks)] if t)
            return Admonition(kind=first_ad.kind, text=text, blocks=first_ad.blocks + rest_blocks, line=line)
        return Quote(text=_blocks_text(inner), blocks=inner, line=line)

    def _list(self, lines: list[str], i: int, base: int, blocks: list[Block]) -> int:
        n = len(lines)
        lm = self.list_re.match(lines[i])
        assert lm
        list_indent = len(lm.group(1))
        ordered = self._is_ordered(lm.group(2))
        lst = ListBlock(ordered=ordered, line=base + i)
        while i < n:
            lm = self.list_re.match(lines[i])
            if not lm or len(lm.group(1)) != list_indent or self._is_ordered(lm.group(2)) != ordered:
                break
            marker = lm.group(2)
            content_indent = list_indent + len(marker) + len(lm.group(3))
            if len(lm.group(3)) > 4:
                content_indent = list_indent + len(marker) + 1
            item_lines = [lm.group(4)]
            start = i
            j = i + 1
            prev_blank = False
            in_fence: str | None = None
            while j < n:
                ln = lines[j]
                if in_fence is not None:
                    item_lines.append(ln)
                    m = _FENCE_RE.match(ln)
                    if m and m.group(2)[0] == in_fence[0] and len(m.group(2)) >= len(in_fence) and not m.group(3).strip():
                        in_fence = None
                    j += 1
                    continue
                if not ln.strip():
                    item_lines.append("")
                    prev_blank = True
                    j += 1
                    continue
                ind = _indent(ln)
                if ind > list_indent and ind >= min(content_indent, list_indent + 2):
                    fm = _FENCE_RE.match(ln)
                    if fm:
                        in_fence = fm.group(2)
                    item_lines.append(ln)
                    prev_blank = False
                    j += 1
                    continue
                if not prev_blank and not self.list_re.match(ln) and not _FENCE_RE.match(ln) and ind > list_indent - 1 and not _ATX_RE.match(ln):
                    # lazy continuation of the item paragraph
                    item_lines.append(" " * content_indent + ln.strip())
                    j += 1
                    continue
                break
            while item_lines and not item_lines[-1].strip():
                item_lines.pop()
            first = item_lines[0]
            rest = _dedent(item_lines[1:], content_indent)
            inner = self.parse_blocks([first] + rest, base + start)
            text = ""
            if inner and isinstance(inner[0], Paragraph) and inner[0].line == base + start:
                text = inner[0].text
                inner = inner[1:]
            number = None
            if ordered:
                digits = re.sub(r"\D", "", marker)
                number = int(digits) if digits else None
            lst.items.append(ListItem(text=text, blocks=inner, line=base + start, number=number))
            i = j
            # allow blank lines between items of the same list
        blocks.append(lst)
        return i

    @staticmethod
    def _is_ordered(marker: str) -> bool:
        return marker[0].isdigit() or marker.startswith("#") or marker.startswith("(")


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.strip().replace("\\|", "|") for c in cells]


def _strip_md(text: str) -> str:
    """Remove emphasis markers but keep inline code backticks."""
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\((?:[^)]+)\)", r"\1", text)
    return text


def _blocks_text(blocks: list[Block]) -> str:
    out = []
    for b in blocks:
        if isinstance(b, (Paragraph, Admonition, Quote)):
            out.append(b.text)
        elif isinstance(b, ListBlock):
            out.extend(it.full_text() for it in b.items)
    return "\n".join(o for o in out if o)


# --------------------------------------------------------------------------------------
# reStructuredText
# --------------------------------------------------------------------------------------

_RST_ADORN = re.compile(r"^([=\-~^\"'`#*+_:.])\1{2,}\s*$")
_RST_DIRECTIVE = re.compile(r"^(\s*)\.\.\s+([\w:-]+)::\s*(.*)$")
_RST_LIST_RE = re.compile(r"^(\s*)([-*+\u2022]|\d{1,9}[.)]|#\.|\(\d+\))(\s+)(.*)$")
_RST_SIMPLE_TABLE = re.compile(r"^\s*=+(\s+=+)+\s*$")
_RST_GRID_BORDER = re.compile(r"^\s*\+([-=]+\+)+\s*$")


class RstParser(MarkdownParser):
    list_re = _RST_LIST_RE

    def parse(self, text: str, path: str = "<string>") -> Document:
        lines = [_expand(l) for l in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        styles: list[tuple[str, bool]] = []
        flat: list[tuple[Section, list[Block]]] = []
        cur = Section(title="", level=0, line=0)
        buf: list[str] = []
        buf_start = 1
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            heading = None
            # overline + title + underline
            if _RST_ADORN.match(line) and i + 2 < n and lines[i + 1].strip() and _RST_ADORN.match(lines[i + 2]) \
                    and lines[i + 2].strip()[0] == line.strip()[0]:
                heading = (lines[i + 1].strip(), (line.strip()[0], True), 3)
            elif line.strip() and not line.startswith(" ") and i + 1 < n and _RST_ADORN.match(lines[i + 1]) \
                    and len(lines[i + 1].strip()) >= max(3, len(line.strip()) - 1) and not _RST_SIMPLE_TABLE.match(lines[i + 1]) \
                    and (i == 0 or not lines[i - 1].strip()):
                heading = (line.strip(), (lines[i + 1].strip()[0], False), 2)
            if heading:
                title, style, consumed = heading
                if style not in styles:
                    styles.append(style)
                flat.append((cur, self.parse_blocks(buf, buf_start)))
                cur = Section(title=_rst_inline(title), level=styles.index(style) + 1, line=i + 1)
                i += consumed
                buf = []
                buf_start = i + 1
                continue
            buf.append(line)
            i += 1
        flat.append((cur, self.parse_blocks(buf, buf_start)))
        return build_tree(flat, path, "rst", text)

    def parse_blocks(self, lines: list[str], base: int) -> list[Block]:
        blocks: list[Block] = []
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            dm = _RST_DIRECTIVE.match(line)
            if dm:
                ind = len(dm.group(1))
                name = dm.group(2).lower()
                arg = dm.group(3).strip()
                j = i + 1
                body = []
                while j < n and (not lines[j].strip() or _indent(lines[j]) > ind):
                    body.append(lines[j])
                    j += 1
                while body and not body[-1].strip():
                    body.pop()
                body_ind = min((_indent(b) for b in body if b.strip()), default=ind + 3)
                body = _dedent(body, body_ind)
                if name in ("code-block", "code", "sourcecode"):
                    k = 0
                    while k < len(body) and body[k].strip().startswith(":"):
                        k += 1
                    code_lines = body[k:]
                    while code_lines and not code_lines[0].strip():
                        code_lines.pop(0)
                    blocks.append(CodeBlock(code="\n".join(code_lines), lang=arg.split()[0].lower() if arg else "", line=base + i))
                elif _admon_kind(name) or name == "admonition":
                    inner = self.parse_blocks(body, base + i + 1)
                    text = _blocks_text(inner)
                    if arg:
                        text = (arg + (" " + text if text else "")).strip()
                    blocks.append(Admonition(kind=_admon_kind(name) or "note", text=_rst_inline(text), blocks=inner, line=base + i))
                i = j
                continue
            if line.strip().startswith(".. "):
                # comment or unsupported directive/target: skip with its indented body
                j = i + 1
                while j < n and (not lines[j].strip() or _indent(lines[j]) > _indent(line)):
                    j += 1
                i = j
                continue
            if _RST_SIMPLE_TABLE.match(line):
                i = self._simple_table(lines, i, base, blocks)
                continue
            if _RST_GRID_BORDER.match(line):
                i = self._grid_table(lines, i, base, blocks)
                continue
            if self.list_re.match(line):
                i = self._list(lines, i, base, blocks)
                continue
            if _indent(line) >= 2:
                j = i
                body = []
                ind0 = _indent(line)
                while j < n and (not lines[j].strip() or _indent(lines[j]) >= ind0):
                    body.append(lines[j])
                    j += 1
                while body and not body[-1].strip():
                    body.pop()
                blocks.append(Quote(text=_rst_inline(" ".join(b.strip() for b in body)), line=base + i))
                i = j
                continue
            # paragraph
            j = i
            body = []
            while j < n and lines[j].strip() and _indent(lines[j]) <= _indent(line):
                if j > i and (self.list_re.match(lines[j]) or _RST_DIRECTIVE.match(lines[j])):
                    break
                body.append(lines[j].strip())
                j += 1
            text = "\n".join(body)
            literal = text.endswith("::")
            if literal:
                text = text[:-2].rstrip() if text.endswith(" ::") or text == "::" else text[:-1]
            if text.strip():
                blocks.append(self._para(_rst_inline(text), base + i))
            i = j
            if literal:
                while i < n and not lines[i].strip():
                    i += 1
                body = []
                start = i
                while i < n and (not lines[i].strip() or _indent(lines[i]) > 0):
                    body.append(lines[i])
                    i += 1
                while body and not body[-1].strip():
                    body.pop()
                if body:
                    ind = min(_indent(b) for b in body if b.strip())
                    blocks.append(CodeBlock(code="\n".join(_dedent(body, ind)), lang="", line=base + start))
        return blocks

    def _simple_table(self, lines: list[str], i: int, base: int, blocks: list[Block]) -> int:
        border = lines[i]
        spans = [(m.start(), m.end()) for m in re.finditer(r"=+", border)]
        n = len(lines)
        rows: list[list[str]] = []
        j = i + 1
        borders_seen = 1
        header: list[str] | None = None
        while j < n:
            ln = lines[j]
            if _RST_SIMPLE_TABLE.match(ln):
                borders_seen += 1
                if header is None and rows:
                    header = rows[0]
                    rows = []
                j += 1
                if borders_seen >= 3 or (j < n and not lines[j].strip()):
                    break
                continue
            if not ln.strip():
                j += 1
                break
            cells = []
            for k, (s, e) in enumerate(spans):
                end = spans[k + 1][0] if k + 1 < len(spans) else len(ln)
                cells.append(_rst_inline(ln[s:end].strip()))
            rows.append(cells)
            j += 1
        if header is None:
            header, rows = (rows[0], rows[1:]) if rows else ([], [])
        blocks.append(Table(headers=header, rows=rows, line=base + i))
        return j

    def _grid_table(self, lines: list[str], i: int, base: int, blocks: list[Block]) -> int:
        n = len(lines)
        j = i
        rows: list[list[str]] = []
        header: list[str] | None = None
        current: list[list[str]] = []
        while j < n and lines[j].strip() and (lines[j].strip().startswith("+") or lines[j].strip().startswith("|")):
            ln = lines[j].strip()
            if ln.startswith("+"):
                if current:
                    ncols = max(len(c) for c in current)
                    merged = [" ".join(c[k] if k < len(c) else "" for c in current).strip() for k in range(ncols)]
                    rows.append([_rst_inline(x) for x in merged])
                    current = []
                if "=" in ln and header is None and rows:
                    header = rows.pop()
            else:
                current.append([c.strip() for c in ln.strip("|").split("|")])
            j += 1
        if header is None:
            header, rows = (rows[0], rows[1:]) if rows else ([], [])
        blocks.append(Table(headers=header, rows=rows, line=base + i))
        return j


def _rst_inline(text: str) -> str:
    text = re.sub(r"``(.+?)``", r"`\1`", text)
    text = re.sub(r":\w+:`([^`]+)`", r"`\1`", text)
    text = re.sub(r"`([^`<]+?)\s*<[^>]+>`_+", r"\1", text)
    return _strip_md(text)


# --------------------------------------------------------------------------------------
# Plain text
# --------------------------------------------------------------------------------------

_STEP_LINE = re.compile(r"^(\s*)(?:step\s+)?(\d{1,3})\s*[.):]\s+(.*)$", re.IGNORECASE)


class TextParser:
    """Plain text: converted to Markdown with heuristics, then parsed as Markdown."""

    def to_markdown(self, text: str) -> str:
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        out: list[str] = []
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            s = line.strip()
            prev_blank = i == 0 or not lines[i - 1].strip()
            next_line = lines[i + 1] if i + 1 < n else ""
            # underlined headings are valid markdown setext already
            if s and prev_blank and not line.startswith(" ") and len(s) < 80 and (
                (s.isupper() and any(c.isalpha() for c in s) and not s.startswith("$"))
                or (s.endswith(":") and not _STEP_LINE.match(line) and (not next_line.strip() or _STEP_LINE.match(next_line)))
            ):
                out.append("# " + s.rstrip(":").title() if s.isupper() else "## " + s.rstrip(":"))
                i += 1
                continue
            sm = _STEP_LINE.match(line)
            if sm:
                out.append(f"{sm.group(1)}{sm.group(2)}. {sm.group(3)}")
                i += 1
                continue
            if s.startswith("$ "):
                ind = line[: len(line) - len(line.lstrip())]
                last = next((o for o in reversed(out) if o.strip()), "")
                if not ind and (_STEP_LINE.match(last) or last.startswith(" ")):
                    ind = "   "
                out.append(ind + "```console")
                while i < n and lines[i].strip():
                    out.append(ind + lines[i].strip())
                    i += 1
                out.append(ind + "```")
                continue
            out.append(line)
            i += 1
        return "\n".join(out)

    def parse(self, text: str, path: str = "<string>") -> Document:
        doc = MarkdownParser().parse(self.to_markdown(text), path)
        doc.format = "text"
        doc.source = text
        return doc


def parse_text(text: str, fmt: str = "markdown", path: str = "<string>") -> Document:
    text = text.lstrip("\ufeff")
    fmt = fmt.lower()
    if fmt in ("md", "markdown"):
        return MarkdownParser().parse(text, path)
    if fmt in ("rst", "restructuredtext"):
        return RstParser().parse(text, path)
    if fmt in ("txt", "text", "plain"):
        return TextParser().parse(text, path)
    raise ValueError(f"unknown document format: {fmt}")


def detect_format(path: str | Path) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in (".md", ".markdown", ".mdx"):
        return "markdown"
    if suffix in (".rst", ".rest"):
        return "rst"
    return "text"


def parse_file(path: str | Path, fmt: str | None = None) -> Document:
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    return parse_text(text, fmt or detect_format(p), str(p))
