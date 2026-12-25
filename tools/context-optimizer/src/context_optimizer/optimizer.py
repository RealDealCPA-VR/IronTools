"""High-level API: chunk, score, deduplicate, select and pack in one call."""
from __future__ import annotations

from dataclasses import replace as _replace
import random
from pathlib import Path
from typing import Sequence

from .chunking import ChunkOptions, chunk_sources
from .dedup import clusters, near_duplicates
from .model import FULL, LEVEL_NAMES, Chunk, Decision, Selection, Source
from .pack import explain, manifest, pack_markdown
from .scoring import Scorer, Weights
from .select import SelectOptions, Selector, decisions_from, heading_overhead, source_overhead
from .sources import load_sources
from .tokens import CachedEstimator, HeuristicEstimator, TokenEstimator

STRATEGIES = ("optimizer", "bm25", "random", "full")


class ContextOptimizer:
    """``ContextOptimizer().optimize(task, ["src/", "docs/"], budget=3000)`` -> :class:`Selection`."""

    def __init__(self, estimator: TokenEstimator | None = None, weights: Weights | None = None,
                 chunk_options: ChunkOptions | None = None, dedup_threshold: float = 0.7, seed: int = 0):
        self.estimator = CachedEstimator(estimator or HeuristicEstimator())
        self.weights = weights or Weights()
        self.chunk_options = _replace(chunk_options, estimator=chunk_options.estimator or self.estimator) \
            if chunk_options is not None else ChunkOptions(estimator=self.estimator)
        self.dedup_threshold = dedup_threshold
        self.seed = seed

    # ------------------------------------------------------------------ inputs
    def load(self, paths: Sequence[str | Path], base: str | Path | None = None,
             excludes: Sequence[str] = ()) -> list[Source]:
        return load_sources(paths, base, excludes)

    def chunk(self, sources: Sequence[Source]) -> list[Chunk]:
        return chunk_sources(list(sources), self.chunk_options)

    def _as_chunks(self, pool) -> list[Chunk]:
        if isinstance(pool, (str, Path)):
            pool = [pool]
        else:
            pool = list(pool)
        if not pool:
            return []
        if isinstance(pool[0], Chunk):
            return pool
        if isinstance(pool[0], Source):
            return self.chunk(pool)
        return self.chunk(self.load(pool))

    # ------------------------------------------------------------------ main entry
    def optimize(self, task: str, pool, budget: int, mode: str = "budget", strategy: str = "optimizer",
                 threshold: float = 0.1, min_relevance: float = 0.08, levels: Sequence[int] | None = None,
                 dedup: bool = True) -> Selection:
        if strategy not in STRATEGIES:
            raise ValueError(f"unknown strategy {strategy!r} ({', '.join(STRATEGIES)})")
        if mode not in ("budget", "minimal"):
            raise ValueError(f"unknown mode {mode!r} (budget, minimal)")
        if budget <= 0:
            raise ValueError("budget must be positive")
        if levels is not None:
            level_tuple = tuple(sorted(set(levels)))
            if not level_tuple or any(lv not in LEVEL_NAMES for lv in level_tuple):
                raise ValueError(f"invalid compression levels {levels!r} (valid: 0..3)")
        else:
            level_tuple = None
        chunks = self._as_chunks(pool)
        scorer = Scorer(chunks, self.weights)
        scores = scorer.score(task)
        dup_excluded: dict[str, str] = {}
        if dedup and strategy == "optimizer" and len(chunks) > 1:
            dup_excluded = self._dedup(chunks, scores)
            if dup_excluded:  # rescore so duplicates do not dilute dependency credit
                scorer = Scorer(chunks, self.weights, ignore_definitions=set(dup_excluded))
                scores = scorer.score(task)
        total = self.full_tokens(chunks)
        if strategy != "optimizer":
            return self._baseline(task, chunks, scores, scorer, budget, strategy, total)
        excluded: dict[str, str] = dict(dup_excluded)
        opts = SelectOptions(budget=budget, mode=mode, threshold=threshold, min_relevance=min_relevance,
                             excluded=excluded)
        if level_tuple is not None:
            opts.levels = level_tuple
        selector = Selector(chunks, scores, scorer.query(task), scorer.idf, self.estimator.count, opts)
        state, excluded = selector.run()
        decisions = decisions_from(selector, state, excluded)
        chosen = [c for c in chunks if c.id in state.levels]
        rendered = {c.id: selector.text(c.id, state.levels[c.id]) for c in chosen}
        sel = Selection(task=task, budget=budget, strategy=f"optimizer/{mode}/{state.strategy}", chunks=chosen,
                        levels=dict(state.levels), rendered=rendered, decisions=decisions,
                        all_chunks={c.id: c for c in chunks}, total_tokens=total, objective=state.value)
        sel.tokens_used = self.estimator.count(pack_markdown(sel, header=False)) if chosen else 0
        self._repair(sel, selector)
        return sel

    def _repair(self, sel: Selection, selector: Selector) -> None:
        """Guarantee the packed body fits the budget (estimates are per chunk; packing can differ slightly)."""
        while sel.chunks and sel.tokens_used > sel.budget:
            victim = min(sel.chunks, key=lambda c: (sel.decisions[c.id].gain, sel.decisions[c.id].score, -c.order))
            lv = sel.levels[victim.id]
            lower = [x for x in selector.distinct_levels(victim.id) if x > lv]
            d = sel.decisions[victim.id]
            if lower:
                sel.levels[victim.id] = lower[0]
                sel.rendered[victim.id] = selector.text(victim.id, lower[0])
                d.level, d.tokens = lower[0], selector.tokens(victim.id, lower[0])
                d.reasons.append("compressed further to fit the budget after packing")
            else:
                sel.chunks.remove(victim)
                del sel.levels[victim.id]
                del sel.rendered[victim.id]
                d.included, d.tokens, d.reason = False, 0, "dropped: packed output exceeded the budget"
            sel.tokens_used = self.estimator.count(pack_markdown(sel, header=False)) if sel.chunks else 0
        sel.objective = selector.objective(sel.levels)

    def full_tokens(self, chunks: list[Chunk]) -> int:
        """Tokens of the whole pool packed verbatim (the "send everything" baseline)."""
        if not chunks:
            return 0
        everything = Selection(task="", budget=0, strategy="full", chunks=list(chunks),
                               levels={c.id: FULL for c in chunks}, rendered={c.id: c.text for c in chunks},
                               decisions={}, all_chunks={})
        return self.estimator.count(pack_markdown(everything, header=False))

    def _dedup(self, chunks: list[Chunk], scores) -> dict[str, str]:
        pairs = near_duplicates([(c.id, c.text) for c in chunks], threshold=self.dedup_threshold)
        sims = {(a, b): s for a, b, s in pairs}
        out: dict[str, str] = {}
        order = {c.id: i for i, c in enumerate(chunks)}
        for group in clusters(pairs):
            keep = max(group, key=lambda cid: (scores[cid].total, -order[cid]))
            for cid in sorted(group):
                if cid == keep:
                    continue
                sim = sims.get((cid, keep)) or sims.get((keep, cid))
                note = f" (similarity {sim:.2f})" if sim else ""
                out[cid] = f"near-duplicate of {keep}{note}"
        return out

    def _baseline(self, task, chunks, scores, scorer, budget, strategy, total) -> Selection:
        """Reference strategies for evaluation: bm25 ranking, seeded random order, or everything."""
        pos = {c.id: i for i, c in enumerate(chunks)}
        if strategy == "bm25":
            raw = scorer.bm25(scorer.query(task))
            order = sorted(chunks, key=lambda c: (-raw[c.id], pos[c.id]))
            order = [c for c in order if raw[c.id] > 0]
        elif strategy == "random":
            order = list(chunks)
            random.Random(self.seed).shuffle(order)
        else:
            order = list(chunks)
        order_ids = {c.id for c in order}
        order_pos = {c.id: i for i, c in enumerate(order)}
        chosen: list[Chunk] = []
        used = 0
        decisions: dict[str, Decision] = {}
        seen_sources: set[str] = set()
        count = self.estimator.count
        for c in order:
            t = count(c.text) + heading_overhead(c, FULL, count)
            extra = 0 if c.source in seen_sources else source_overhead(c.source, count)
            if c.kind == "code":
                extra += sum(count(i) for i in c.meta.get("imports", []))
            if strategy == "full" or used + t + extra <= budget:
                chosen.append(c)
                seen_sources.add(c.source)
                used += t + extra
                decisions[c.id] = Decision(c.id, True, FULL, t, t, scores[c.id].total, 0.0, f"{strategy} order",
                                           [], scores[c.id].to_dict())
        for c in chunks:
            if c.id not in decisions:
                t = self.estimator.count(c.text)
                decisions[c.id] = Decision(c.id, False, FULL, 0, t, scores[c.id].total, 0.0,
                                           "budget exhausted" if strategy != "bm25" or c.id in order_ids else "no term match",
                                           [], scores[c.id].to_dict())
        chosen.sort(key=lambda c: pos[c.id])
        sel = Selection(task=task, budget=budget, strategy=strategy, chunks=chosen,
                        levels={c.id: FULL for c in chosen}, rendered={c.id: c.text for c in chosen},
                        decisions=decisions, all_chunks={c.id: c for c in chunks}, total_tokens=total)
        sel.tokens_used = self.estimator.count(pack_markdown(sel, header=False)) if chosen else 0
        while strategy != "full" and sel.chunks and sel.tokens_used > budget:  # packing differs slightly from estimates
            last = max(sel.chunks, key=lambda c: order_pos[c.id])
            sel.chunks.remove(last)
            del sel.levels[last.id], sel.rendered[last.id]
            d = sel.decisions[last.id]
            d.included, d.tokens, d.reason = False, 0, "budget exhausted"
            sel.tokens_used = self.estimator.count(pack_markdown(sel, header=False)) if sel.chunks else 0
        return sel

    # ------------------------------------------------------------------ outputs
    def pack(self, sel: Selection, header: bool = True) -> str:
        return pack_markdown(sel, header=header)

    def manifest(self, sel: Selection) -> dict:
        return manifest(sel, estimator=self.estimator.name)

    def explain(self, sel: Selection) -> str:
        return explain(sel)
