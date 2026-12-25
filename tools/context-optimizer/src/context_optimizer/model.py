"""Core data model."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# chunk kinds and the source kinds they come from
CODE = "code"
DOC = "doc"
CHAT = "chat"
LOG = "log"
TOOL = "tool_output"
TRACE = "trace"
TEXT = "text"
KINDS = (CODE, DOC, CHAT, LOG, TOOL, TRACE, TEXT)

# compression levels
FULL = 0
STRIPPED = 1
SIGNATURES = 2
SUMMARY = 3
LEVEL_NAMES = {FULL: "full", STRIPPED: "stripped", SIGNATURES: "signatures", SUMMARY: "summary"}
LEVEL_BY_NAME = {v: k for k, v in LEVEL_NAMES.items()}


@dataclass
class Source:
    """One candidate input (a file, a chat log, a trace, ...)."""

    path: str            # display path / identifier (posix style, relative when possible)
    kind: str            # one of KINDS
    text: str = ""
    lang: str = ""       # python, javascript, markdown, ...
    mtime: float = 0.0   # for recency
    data: Any = None     # parsed payload for structured sources (chat messages, trace events)
    order: int = 0       # position in the pool (stable tie-breaks)


@dataclass
class Chunk:
    """A unit of context that can be selected, compressed and packed."""

    id: str
    source: str
    kind: str
    text: str
    lang: str = ""
    start_line: int = 0
    end_line: int = 0
    title: str = ""                  # e.g. "def compute_total(...)", "## Install", "user turn 3"
    symbol: str = ""                 # qualified name for code chunks
    defines: list[str] = field(default_factory=list)   # names defined here
    uses: list[str] = field(default_factory=list)      # identifiers referenced here
    companions: list[str] = field(default_factory=list)  # chunk ids that must accompany this one
    recency: float = 0.0             # 0..1, 1 = newest
    order: int = 0
    meta: dict = field(default_factory=dict)

    @property
    def location(self) -> str:
        if self.start_line:
            return f"{self.source}:{self.start_line}-{self.end_line}"
        return self.source

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ScoreBreakdown:
    bm25: float = 0.0
    identifiers: float = 0.0
    mentions: float = 0.0
    recency: float = 0.0
    prior: float = 0.0
    dependency: float = 0.0
    evidence: float = 0.0
    total: float = 0.0
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        for k, v in list(d.items()):
            if isinstance(v, float):
                d[k] = round(v, 4)
        return d


@dataclass
class Decision:
    """Why a chunk was included or excluded."""

    chunk_id: str
    included: bool
    level: int = FULL
    tokens: int = 0
    full_tokens: int = 0
    score: float = 0.0
    gain: float = 0.0
    reason: str = ""
    reasons: list[str] = field(default_factory=list)
    breakdown: dict = field(default_factory=dict)

    def to_dict(self, chunk: Chunk | None = None) -> dict:
        d = {"id": self.chunk_id, "included": self.included, "level": LEVEL_NAMES[self.level], "tokens": self.tokens,
             "full_tokens": self.full_tokens, "score": round(self.score, 4), "gain": round(self.gain, 4),
             "reason": self.reason, "reasons": list(self.reasons), "breakdown": self.breakdown}
        if chunk is not None:
            d.update({"source": chunk.source, "kind": chunk.kind, "title": chunk.title,
                      "lines": [chunk.start_line, chunk.end_line] if chunk.start_line else None})
        return d


@dataclass
class Selection:
    task: str
    budget: int
    strategy: str
    chunks: list[Chunk]                    # included, in pack order
    levels: dict[str, int]                 # chunk id -> level
    rendered: dict[str, str]               # chunk id -> text at chosen level
    decisions: dict[str, Decision]         # every candidate chunk
    all_chunks: dict[str, Chunk]
    tokens_used: int = 0
    total_tokens: int = 0                  # tokens of the whole pool at full level
    objective: float = 0.0

    @property
    def savings(self) -> float:
        return 1.0 - (self.tokens_used / self.total_tokens) if self.total_tokens else 0.0

    @property
    def included_ids(self) -> list[str]:
        return [c.id for c in self.chunks]
