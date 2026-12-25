"""Rendering a selection: packed markdown with provenance, manifest JSON, explanations."""
from __future__ import annotations

from .model import CODE, FULL, LEVEL_NAMES, SUMMARY, Selection

MANIFEST_FORMAT = "context-optimizer/manifest"
MANIFEST_VERSION = 1


def _fence(text: str) -> str:
    longest = 0
    run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    return "`" * max(3, longest + 1)


def pack_order(sel: Selection) -> list:
    """Group chunks by source (in pool order) and order them by position inside each source."""
    return sorted(sel.chunks, key=lambda c: (c.order // 10000, c.start_line, c.order))


def pack_markdown(sel: Selection, header: bool = True) -> str:
    out: list[str] = []
    if header:
        out.append("# Context")
        out.append("")
        out.append(f"> **Task:** {sel.task.strip()}")
        out.append(f"> {len(sel.chunks)} chunks from {len({c.source for c in sel.chunks})} sources · "
                   f"{sel.tokens_used} / {sel.budget} tokens · strategy `{sel.strategy}`")
        out.append("")
    current_source = None
    imports_done: set[tuple[str, str]] = set()
    for c in pack_order(sel):
        if c.source != current_source:
            current_source = c.source
            out.append(f"## {c.source}")
            out.append("")
        level = sel.levels[c.id]
        where = f"L{c.start_line}-{c.end_line}" if c.start_line else c.id.split("#", 1)[-1]
        title = f" — {c.title}" if c.title else ""
        tag = "" if level == FULL else f" *({LEVEL_NAMES[level]})*"
        out.append(f"### {c.source}:{where}{title}{tag}")
        body = sel.rendered[c.id]
        if level == SUMMARY:
            out.append("")
            out.append(body)
            out.append("")
            continue
        if c.kind == CODE and c.meta.get("imports"):
            needed = [i for i in c.meta["imports"] if (c.source, i) not in imports_done]
            for i in needed:
                imports_done.add((c.source, i))
            missing = [i for i in needed if i not in body]
            if missing:
                body = "\n".join(missing) + "\n" + ("...\n" if c.start_line > 1 else "") + body
        if c.kind == CODE and c.meta.get("role") == "header":
            for ln in body.splitlines():
                s = ln.strip()
                if s:
                    imports_done.add((c.source, s))
        fence = _fence(body)
        lang = c.lang if c.kind == CODE else ("markdown" if c.lang in ("markdown", "rst") else "text")
        out.append("")
        out.append(f"{fence}{lang}")
        out.append(body)
        out.append(fence)
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def manifest(sel: Selection, estimator: str = "", extra: dict | None = None) -> dict:
    inc, exc = [], []
    for c in pack_order(sel):
        inc.append(sel.decisions[c.id].to_dict(c))
    for cid, d in sorted(sel.decisions.items(), key=lambda kv: (-kv[1].score, kv[0])):
        if not d.included:
            exc.append(d.to_dict(sel.all_chunks[cid]))
    m = {
        "format": MANIFEST_FORMAT,
        "version": MANIFEST_VERSION,
        "task": sel.task,
        "budget": sel.budget,
        "strategy": sel.strategy,
        "estimator": estimator,
        "tokens_used": sel.tokens_used,
        "total_tokens": sel.total_tokens,
        "savings": round(sel.savings, 4),
        "objective": round(sel.objective, 4),
        "included": inc,
        "excluded": exc,
    }
    if extra:
        m.update(extra)
    return m


def explain(sel: Selection, max_excluded: int = 25) -> str:
    lines = [f"Task: {sel.task.strip()}",
             f"Selected {len(sel.chunks)} of {len(sel.all_chunks)} chunks: {sel.tokens_used} of {sel.budget} tokens "
             f"(full pool {sel.total_tokens} tokens, {sel.savings:.0%} saved), strategy {sel.strategy}.",
             "", "Included:"]
    for c in pack_order(sel):
        d = sel.decisions[c.id]
        lvl = LEVEL_NAMES[d.level]
        lines.append(f"  + {c.id}  [{c.kind}, {lvl}, {d.tokens} tok, score {d.score:.3f}]  {c.title}")
        why = [d.reason] + [r for r in d.reasons if r != d.reason]
        for r in why[:4]:
            lines.append(f"      - {r}")
    excluded = [d for d in sel.decisions.values() if not d.included]
    excluded.sort(key=lambda d: (-d.score, d.chunk_id))
    lines.append("")
    lines.append(f"Excluded ({len(excluded)}):")
    for d in excluded[:max_excluded]:
        lines.append(f"  - {d.chunk_id}  [score {d.score:.3f}, {d.full_tokens} tok]  {d.reason}")
    if len(excluded) > max_excluded:
        lines.append(f"  … {len(excluded) - max_excluded} more (see the manifest)")
    return "\n".join(lines) + "\n"
