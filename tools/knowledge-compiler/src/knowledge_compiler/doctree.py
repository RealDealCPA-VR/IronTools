"""Document tree produced by the parsers.

A :class:`Document` is a tree of :class:`Section` objects. Each section has a title, a level
(0 for the implicit root) and an ordered list of blocks. Blocks are plain dataclasses so the
extractor can pattern-match on them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator, Union


@dataclass
class Paragraph:
    text: str
    line: int = 0


@dataclass
class CodeBlock:
    code: str
    lang: str = ""
    line: int = 0
    info: str = ""


@dataclass
class ListItem:
    text: str
    blocks: list["Block"] = field(default_factory=list)
    line: int = 0
    number: int | None = None

    def iter_blocks(self) -> Iterator["Block"]:
        """Yield nested blocks depth-first (including blocks of nested lists)."""
        for b in self.blocks:
            yield b
            if isinstance(b, ListBlock):
                for it in b.items:
                    yield from it.iter_blocks()

    def full_text(self) -> str:
        parts = [self.text]
        for b in self.blocks:
            if isinstance(b, Paragraph):
                parts.append(b.text)
            elif isinstance(b, Admonition):
                parts.append(b.text)
        return "\n".join(p for p in parts if p)


@dataclass
class ListBlock:
    ordered: bool
    items: list[ListItem] = field(default_factory=list)
    line: int = 0


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]] = field(default_factory=list)
    line: int = 0

    def records(self) -> list[dict[str, str]]:
        keys = [h.strip().lower() for h in self.headers]
        out = []
        for r in self.rows:
            cells = list(r) + [""] * (len(keys) - len(r))
            out.append({k: cells[i].strip() for i, k in enumerate(keys)})
        return out


@dataclass
class Admonition:
    kind: str  # warning, danger, caution, note, tip, important, info
    text: str
    blocks: list["Block"] = field(default_factory=list)
    line: int = 0


@dataclass
class Quote:
    text: str
    blocks: list["Block"] = field(default_factory=list)
    line: int = 0


Block = Union[Paragraph, CodeBlock, ListBlock, Table, Admonition, Quote]


@dataclass
class Section:
    title: str
    level: int
    line: int = 0
    blocks: list[Block] = field(default_factory=list)
    children: list["Section"] = field(default_factory=list)
    parent: "Section | None" = field(default=None, repr=False, compare=False)

    def walk(self) -> Iterator["Section"]:
        yield self
        for c in self.children:
            yield from c.walk()

    def path(self) -> list[str]:
        parts: list[str] = []
        s: Section | None = self
        while s is not None:
            if s.level > 0:
                parts.append(s.title)
            s = s.parent
        return list(reversed(parts))

    def text(self) -> str:
        """All paragraph-like text directly in this section."""
        out = []
        for b in self.blocks:
            if isinstance(b, (Paragraph, Admonition, Quote)):
                out.append(b.text)
            elif isinstance(b, ListBlock):
                out.extend(i.full_text() for i in b.items)
        return "\n".join(out)


@dataclass
class Document:
    path: str
    format: str
    root: Section
    source: str = ""

    def sections(self) -> Iterator[Section]:
        return self.root.walk()

    @property
    def title(self) -> str:
        for s in self.root.children:
            return s.title
        return self.path


def build_tree(flat: list[tuple[Section, list[Block]]], path: str, fmt: str, source: str) -> Document:
    """Assemble a document from a flat list of (section, blocks) in reading order."""
    root = Section(title="", level=0, line=0)
    stack = [root]
    for sec, blocks in flat:
        if sec.level == 0:
            root.blocks.extend(blocks)
            continue
        sec.blocks = blocks
        while stack and stack[-1].level >= sec.level:
            stack.pop()
        parent = stack[-1] if stack else root
        sec.parent = parent
        parent.children.append(sec)
        stack.append(sec)
    return Document(path=path, format=fmt, root=root, source=source)
