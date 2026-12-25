"""Evaluation harness: recall/precision/tokens/savings of selection strategies on labelled tasks."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from .model import FULL, SIGNATURES, STRIPPED, Chunk, Selection

# credit for a gold item covered at each compression level
LEVEL_CREDIT = {FULL: 1.0, STRIPPED: 1.0, SIGNATURES: 0.5}


@dataclass
class EvalTask:
    id: str
    task: str
    sources: list[str]
    budget: int
    gold: list[str]
    mode: str = "budget"


@dataclass
class TaskResult:
    task_id: str
    strategy: str
    recall: float
    precision: float
    tokens: int
    budget: int
    full_tokens: int
    savings: float
    covered: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    selected: int = 0

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("recall", "precision", "savings"):
            d[k] = round(d[k], 4)
        return d


def load_dataset(path: str | Path) -> tuple[list[EvalTask], Path]:
    """``{"tasks": [{"id", "task", "sources", "budget", "gold", "mode"?}], "sources"?: [...]}``.

    Source paths are relative to the dataset file; a top-level ``sources`` list is the default
    pool for tasks without their own.
    """
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    default_sources = data.get("sources", [])
    default_budget = int(data.get("budget", 2000))
    tasks = []
    for i, t in enumerate(data["tasks"]):
        tasks.append(EvalTask(id=str(t.get("id", i + 1)), task=t["task"], sources=list(t.get("sources") or default_sources),
                              budget=int(t.get("budget", default_budget)), gold=list(t["gold"]),
                              mode=t.get("mode", "budget")))
    return tasks, p.parent


def gold_matches(spec: str, chunk: Chunk) -> bool:
    """Does ``chunk`` satisfy a gold spec?

    * exact chunk id (``path#L10-20``, ``chat.json#turn-3``)
    * ``path::symbol`` — a chunk of that file defining the symbol (``Class.method`` or ``method``)
    * ``path:START-END`` — a chunk of that file overlapping the line range
    * ``path#heading`` — a document section whose heading path contains the text
    * ``path`` — any chunk of that file
    """
    if spec == chunk.id:
        return True
    src = chunk.source.replace("\\", "/")

    def same_file(path: str) -> bool:
        path = path.strip().replace("\\", "/").lstrip("./")
        return src == path or src.endswith("/" + path)

    if "::" in spec:
        path, sym = spec.split("::", 1)
        if not same_file(path):
            return False
        names = set(chunk.defines) | ({chunk.symbol} if chunk.symbol else set())
        return sym in names or any(n.endswith("." + sym) for n in names)
    m = re.match(r"^(.*):(\d+)-(\d+)$", spec)
    if m:
        if not same_file(m.group(1)) or not chunk.start_line:
            return False
        a, b = int(m.group(2)), int(m.group(3))
        return chunk.start_line <= b and chunk.end_line >= a
    if "#" in spec:
        path, frag = spec.split("#", 1)
        if not same_file(path):
            return False
        return frag.lower() in (chunk.title or "").lower() or chunk.id.endswith("#" + frag)
    return same_file(spec)


def score_selection(sel: Selection, gold: Sequence[str], strategy: str, task_id: str) -> TaskResult:
    covered, missed = [], []
    credit = 0.0
    for g in gold:
        best = 0.0
        for c in sel.chunks:
            if gold_matches(g, c):
                best = max(best, LEVEL_CREDIT.get(sel.levels.get(c.id, FULL), 0.0))
        credit += best
        (covered if best > 0 else missed).append(g)
    relevant = sum(1 for c in sel.chunks if any(gold_matches(g, c) for g in gold))
    recall = credit / len(gold) if gold else 1.0
    precision = relevant / len(sel.chunks) if sel.chunks else 0.0
    return TaskResult(task_id, strategy, recall, precision, sel.tokens_used, sel.budget, sel.total_tokens,
                      sel.savings, covered, missed, len(sel.chunks))


def evaluate(optimizer, tasks: Sequence[EvalTask], base: Path, strategies: Sequence[str] = ("optimizer", "bm25", "random", "full"),
             mode: str | None = None, oracle: bool = False) -> dict:
    """Run every strategy on every task; returns per-task results and per-strategy means."""
    from .oracle import minimal_sufficient

    results: list[TaskResult] = []
    oracle_rows = []
    for t in tasks:
        chunks = optimizer.chunk(optimizer.load([base / s for s in t.sources], base=base))
        for strat in strategies:
            sel = optimizer.optimize(t.task, chunks, t.budget, mode=mode or t.mode, strategy=strat)
            results.append(score_selection(sel, t.gold, strat, t.id))
        if oracle:
            def judge(subset: list[Chunk], gold=t.gold) -> bool:
                return all(any(gold_matches(g, c) for c in subset) for g in gold)
            minimal = minimal_sufficient(chunks, judge)
            toks = sum(optimizer.estimator.count(c.text) for c in minimal) if minimal is not None else None
            oracle_rows.append({"task_id": t.id, "chunks": [c.id for c in minimal] if minimal is not None else None,
                                "tokens": toks})
    summary = {}
    for strat in strategies:
        rows = [r for r in results if r.strategy == strat]
        n = len(rows) or 1
        summary[strat] = {
            "recall": round(sum(r.recall for r in rows) / n, 4),
            "precision": round(sum(r.precision for r in rows) / n, 4),
            "tokens": round(sum(r.tokens for r in rows) / n, 1),
            "savings": round(sum(r.savings for r in rows) / n, 4),
            "perfect": sum(1 for r in rows if r.recall >= 0.999),
            "tasks": len(rows),
        }
    out = {"strategies": list(strategies), "summary": summary, "results": [r.to_dict() for r in results]}
    if oracle:
        out["oracle"] = oracle_rows
    return out


def format_table(report: dict, per_task: bool = False) -> str:
    rows = [("strategy", "recall", "precision", "avg tokens", "savings", "perfect")]
    for strat in report["strategies"]:
        s = report["summary"][strat]
        rows.append((strat, f"{s['recall']:.2f}", f"{s['precision']:.2f}", f"{s['tokens']:.0f}", f"{s['savings']:.0%}",
                     f"{s['perfect']}/{s['tasks']}"))
    out = _table(rows)
    if per_task:
        trows = [("task", "strategy", "recall", "precision", "tokens", "budget", "missed")]
        for r in report["results"]:
            trows.append((r["task_id"], r["strategy"], f"{r['recall']:.2f}", f"{r['precision']:.2f}", str(r["tokens"]),
                          str(r["budget"]), ", ".join(r["missed"]) or "-"))
        out += "\n" + _table(trows)
    if report.get("oracle"):
        orows = [("task", "oracle minimal chunks", "tokens")]
        for o in report["oracle"]:
            orows.append((o["task_id"], str(len(o["chunks"])) if o["chunks"] is not None else "insufficient",
                          str(o["tokens"]) if o["tokens"] is not None else "-"))
        out += "\n" + _table(orows)
    return out


def _table(rows: list[tuple]) -> str:
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    lines = []
    for k, r in enumerate(rows):
        lines.append("| " + " | ".join(str(v).ljust(widths[i]) for i, v in enumerate(r)) + " |")
        if k == 0:
            lines.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    return "\n".join(lines) + "\n"


Judge = Callable[[list[Chunk]], bool]
