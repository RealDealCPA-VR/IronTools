"""Budgeted selection: lazy-greedy (CELF) maximisation of a monotone submodular objective.

Objective for a set S of (chunk, level) pairs::

    F(S) = α · Σ_t w_t · (1 − Π_{c∈S} (1 − p_ct · φ(level_c)))      # query-term coverage, diminishing returns
         + β · Σ_{c∈S} r_c · φ(level_c)                                # modular relevance

``w_t`` are idf-weighted (synonym-expanded) query terms, ``p_ct`` the saturated term frequency of
``t`` in chunk ``c``, ``r_c`` the normalised relevance score, ``φ`` the fidelity of a compression
level. Cost is the token count of the rendered chunk (plus the import lines it needs and any
required companions). CELF runs both the cost-benefit and the plain-gain greedy and keeps the
better solution, which gives the classic (1 − 1/e)/2 guarantee for budgeted submodular
maximisation.
"""
from __future__ import annotations

import heapq
from collections import Counter
from dataclasses import dataclass, field

from .compress import render
from .model import FULL, LEVEL_NAMES, SIGNATURES, STRIPPED, SUMMARY, Chunk, Decision, ScoreBreakdown
from .scoring import chunk_terms

_SOURCE_HEADER = "\x00source-header"
FIDELITY = {FULL: 1.0, STRIPPED: 0.92, SIGNATURES: 0.55, SUMMARY: 0.2}


@dataclass
class SelectOptions:
    budget: int = 4000
    mode: str = "budget"              # "budget" (use the budget while it helps) | "minimal" (minimum sufficient)
    threshold: float = 0.1            # minimal mode: stop when marginal gain < threshold × the first pick's gain
    min_relevance: float = 0.08       # ignore chunks scoring below this fraction of the best score
    levels: tuple[int, ...] = (FULL, STRIPPED, SIGNATURES, SUMMARY)
    coverage_weight: float = 1.0
    relevance_weight: float = 1.0
    upgrade: bool = True              # spend leftover budget upgrading compressed chunks
    excluded: dict[str, str] = field(default_factory=dict)   # pre-excluded chunk id -> reason (e.g. duplicates)


def heading_overhead(c: Chunk, level: int, count) -> int:
    """Tokens the packer spends around a chunk (provenance heading, fences, blank lines)."""
    where = f"L{c.start_line}-{c.end_line}" if c.start_line else c.id.split("#", 1)[-1]
    heading = f"### {c.source}:{where} — {c.title} *(compressed)*"
    return count(heading) + (6 if level < SUMMARY else 2)


def source_overhead(source: str, count) -> int:
    return count(f"## {source}") + 2


@dataclass
class _Option:
    cid: str
    level: int
    gain: float
    cost: int
    companions: list[tuple[str, int]]


class Selector:
    def __init__(self, chunks: list[Chunk], scores: dict[str, ScoreBreakdown], query: dict[str, float],
                 idf, count_tokens, opts: SelectOptions):
        self.chunks = {c.id: c for c in chunks}
        self.order = {c.id: i for i, c in enumerate(chunks)}
        self.scores = scores
        self.opts = opts
        self.count = count_tokens
        mx = max((s.total for s in scores.values()), default=0.0) or 1.0
        # sharpened relevance: the best chunks dominate mediocre ones of similar size
        self.norm = {cid: s.total / mx for cid, s in scores.items()}
        self.rel = {cid: v ** 2 for cid, v in self.norm.items()}
        wq = {t: qw * idf(t) for t, qw in query.items()}
        tot = sum(wq.values()) or 1.0
        self.wq = {t: v / tot for t, v in wq.items() if v > 0}
        self.p: dict[str, dict[str, float]] = {}
        for c in chunks:
            tf = Counter(chunk_terms(c))
            self.p[c.id] = {t: min(0.95, tf[t] / (tf[t] + 1.0)) for t in self.wq if tf.get(t)}
        self._render: dict[tuple[str, int], str] = {}
        self._cost: dict[tuple[str, int], int] = {}

    # ------------------------------------------------------------------ helpers
    def text(self, cid: str, level: int) -> str:
        key = (cid, level)
        if key not in self._render:
            self._render[key] = render(self.chunks[cid], level)
        return self._render[key]

    def tokens(self, cid: str, level: int) -> int:
        """Tokens of the chunk at ``level`` as packed: text plus its provenance heading and fences."""
        key = (cid, level)
        if key not in self._cost:
            self._cost[key] = self.count(self.text(cid, level)) + heading_overhead(self.chunks[cid], level, self.count)
        return self._cost[key]

    def distinct_levels(self, cid: str) -> list[int]:
        out, seen = [], set()
        for lv in sorted(self.opts.levels):
            t = self.text(cid, lv)
            if t in seen or not t.strip():
                continue
            seen.add(t)
            out.append(lv)
        return out

    def import_cost(self, cid: str, level: int, paid: dict[str, set[str]]) -> tuple[int, list[str]]:
        """Per-source overhead not yet paid for: the ``## source`` heading and needed import lines."""
        c = self.chunks[cid]
        have = paid.get(c.source, set())
        cost = 0
        new: list[str] = []
        if _SOURCE_HEADER not in have:
            new.append(_SOURCE_HEADER)
            cost += source_overhead(c.source, self.count)
        if level < SUMMARY and c.meta.get("imports"):
            imps = [i for i in c.meta["imports"] if i not in have]
            if imps:
                new += imps
                cost += sum(self.count(i) for i in imps) + 2
        return cost, new

    # ------------------------------------------------------------------ objective
    def value_delta(self, cid: str, level: int, state: "_State") -> float:
        """F(S ∪ {cid@level}) − F(S), treating an existing lower-fidelity copy as replaced."""
        old = state.levels.get(cid)
        phi = FIDELITY[level]
        phi_old = FIDELITY[old] if old is not None else 0.0
        if phi <= phi_old:
            return 0.0
        cov = 0.0
        for t, pt in self.p[cid].items():
            u = state.uncovered[t]
            q_old = 1 - pt * phi_old
            q_new = 1 - pt * phi
            cov += self.wq[t] * (u / q_old) * (q_old - q_new)
        rel = self.rel.get(cid, 0.0) * (phi - phi_old)
        return self.opts.coverage_weight * cov + self.opts.relevance_weight * rel

    def objective(self, levels: dict[str, int]) -> float:
        uncovered = {t: 1.0 for t in self.wq}
        rel = 0.0
        for cid, lv in levels.items():
            phi = FIDELITY[lv]
            for t, pt in self.p[cid].items():
                uncovered[t] *= (1 - pt * phi)
            rel += self.rel.get(cid, 0.0) * phi
        cov = sum(self.wq[t] * (1 - u) for t, u in uncovered.items())
        return self.opts.coverage_weight * cov + self.opts.relevance_weight * rel

    # ------------------------------------------------------------------ options
    def best_option(self, cid: str, state: "_State", remaining: int, by_ratio: bool) -> _Option | None:
        """The most detailed level of ``cid`` (with its companions) that fits ``remaining``."""
        companions = [x for x in self.chunks[cid].companions if x in self.chunks and x not in state.levels]
        comp_level = {x: self._cheapest_useful(x) for x in companions}
        comp_cost = 0
        comp_gain = 0.0
        paid = {k: set(v) for k, v in state.paid.items()}
        for x in companions:
            ic, new = self.import_cost(x, comp_level[x], paid)
            paid.setdefault(self.chunks[x].source, set()).update(new)
            comp_cost += self.tokens(x, comp_level[x]) + ic
            comp_gain += self.value_delta(x, comp_level[x], state)
        current = state.levels.get(cid)
        for lv in self.distinct_levels(cid):
            if current is not None and lv >= current:
                break
            ic, _ = self.import_cost(cid, lv, paid)
            base = self.tokens(cid, lv) + ic
            if current is not None:
                base -= self.tokens(cid, current)
            cost = base + comp_cost
            if cost > remaining:
                continue
            gain = self.value_delta(cid, lv, state) + comp_gain
            return _Option(cid, lv, gain, max(cost, 1), [(x, comp_level[x]) for x in companions])
        return None

    def _cheapest_useful(self, cid: str) -> int:
        """Companions are packed at the most compact allowed level that still shows code."""
        levels = self.distinct_levels(cid)
        useful = [x for x in levels if x <= SIGNATURES]
        if useful:
            return useful[-1]
        if levels:
            return levels[0]
        return self.opts.levels[0] if self.opts.levels else FULL

    # ------------------------------------------------------------------ greedy
    def greedy(self, candidates: list[str], by_ratio: bool) -> "_State":
        state = _State({t: 1.0 for t in self.wq})
        budget = self.opts.budget
        heap: list[tuple[float, int, str]] = []
        for cid in candidates:
            opt = self.best_option(cid, state, budget, by_ratio)
            if opt is None:
                state.reasons[cid] = self._no_fit_reason(cid, budget)
                continue
            key = opt.gain / opt.cost if by_ratio else opt.gain
            heapq.heappush(heap, (-key, self.order[cid], cid))
        first_gain = None
        while heap:
            neg, _, cid = heapq.heappop(heap)
            if cid in state.levels:
                continue
            remaining = budget - state.used
            opt = self.best_option(cid, state, remaining, by_ratio)
            if opt is None:
                state.reasons[cid] = self._no_fit_reason(cid, remaining)
                continue
            if opt.gain <= 1e-9:
                state.reasons[cid] = "adds nothing new (fully covered by selected chunks)"
                continue
            key = opt.gain / opt.cost if by_ratio else opt.gain
            if heap and key < -heap[0][0] - 1e-12:
                heapq.heappush(heap, (-key, self.order[cid], cid))  # stale: re-insert with fresh key (lazy greedy)
                continue
            if self.opts.mode == "minimal" and first_gain is not None and \
                    opt.gain < self.opts.threshold * first_gain:
                state.stopped = True
                state.reasons[cid] = (f"marginal gain {opt.gain:.4f} below threshold "
                                      f"({self.opts.threshold:g} × first gain {first_gain:.4f})")
                for _, _, rest in heap:
                    state.reasons.setdefault(rest, "not needed: minimum-sufficient stop reached")
                break
            self._take(opt, state, why=None)
            first_gain = first_gain if first_gain is not None else opt.gain
        if self.opts.upgrade and self.opts.mode != "minimal":
            self._upgrade(state)
        state.value = self.objective(state.levels)
        return state

    def _take(self, opt: _Option, state: "_State", why: str | None) -> None:
        for x, lv in opt.companions:
            ic, new = self.import_cost(x, lv, state.paid)
            state.paid.setdefault(self.chunks[x].source, set()).update(new)
            state.used += self.tokens(x, lv) + ic
            state.value += self.value_delta(x, lv, state)
            self._apply_cov(x, lv, state)
            state.why[x] = f"required companion of {opt.cid}"
            state.gains[x] = 0.0
        ic, new = self.import_cost(opt.cid, opt.level, state.paid)
        state.paid.setdefault(self.chunks[opt.cid].source, set()).update(new)
        prev = state.levels.get(opt.cid)
        state.used += self.tokens(opt.cid, opt.level) + ic - (self.tokens(opt.cid, prev) if prev is not None else 0)
        g = self.value_delta(opt.cid, opt.level, state)
        state.value += g
        self._apply_cov(opt.cid, opt.level, state)
        state.gains[opt.cid] = state.gains.get(opt.cid, 0.0) + g
        if prev is None:
            state.picks.append(opt.cid)
        if why:
            state.why[opt.cid] = why

    def _apply_cov(self, cid: str, level: int, state: "_State") -> None:
        old = state.levels.get(cid)
        phi = FIDELITY[level]
        phi_old = FIDELITY[old] if old is not None else 0.0
        for t, pt in self.p[cid].items():
            state.uncovered[t] = state.uncovered[t] / (1 - pt * phi_old) * (1 - pt * phi)
        state.levels[cid] = level

    def _upgrade(self, state: "_State") -> None:
        while True:
            best = None
            for cid in state.picks:
                if state.levels[cid] == FULL:
                    continue
                opt = self.best_option(cid, state, self.opts.budget - state.used, True)
                if opt is None or opt.gain <= 1e-9:
                    continue
                key = (opt.gain / opt.cost, -self.order[cid])
                if best is None or key > best[0]:
                    best = (key, opt)
            if best is None:
                return
            self._take(best[1], state, why=None)

    def _no_fit_reason(self, cid: str, remaining: int) -> str:
        levels = self.distinct_levels(cid)
        if levels:
            smallest, lv = min((self.tokens(cid, x), x) for x in levels)
            lv_name = LEVEL_NAMES[lv]
        else:
            smallest, lv_name = 0, "full"
        rem = max(remaining, 0)
        extra = " (plus companions/headers)" if smallest <= rem else ""
        return f"over budget: smallest form ({lv_name}) needs {smallest} tokens{extra}, {rem} left"

    # ------------------------------------------------------------------ entry point
    def run(self) -> tuple["_State", dict[str, str]]:
        excluded = dict(self.opts.excluded)
        best = max(self.norm.values(), default=0.0)
        candidates = []
        for cid in self.chunks:
            if cid in excluded:
                continue
            if self.norm.get(cid, 0.0) <= 0 or self.norm[cid] < self.opts.min_relevance * best:
                excluded[cid] = (f"low relevance (score {self.scores[cid].total:.3f} < "
                                 f"{self.opts.min_relevance:g} × best)")
                continue
            candidates.append(cid)
        a = self.greedy(candidates, by_ratio=True)
        b = self.greedy(candidates, by_ratio=False)
        best = a if a.value >= b.value - 1e-12 else b
        best.strategy = "cost-benefit" if best is a else "plain-gain"
        return best, excluded


@dataclass
class _State:
    uncovered: dict[str, float]
    levels: dict[str, int] = field(default_factory=dict)
    used: int = 0
    value: float = 0.0
    paid: dict[str, set[str]] = field(default_factory=dict)
    picks: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    why: dict[str, str] = field(default_factory=dict)
    gains: dict[str, float] = field(default_factory=dict)
    stopped: bool = False
    strategy: str = ""


def decisions_from(selector: Selector, state: _State, excluded: dict[str, str]) -> dict[str, Decision]:
    out: dict[str, Decision] = {}
    for cid, c in selector.chunks.items():
        sb = selector.scores[cid]
        full = selector.tokens(cid, FULL)
        if cid in state.levels:
            lv = state.levels[cid]
            reasons = list(sb.reasons)
            reason = state.why.get(cid) or (reasons[0] if reasons else "contributes query-term coverage")
            if lv != FULL:
                reasons.append(f"compressed to {LEVEL_NAMES[lv]} to fit the budget")
            out[cid] = Decision(cid, True, lv, selector.tokens(cid, lv), full, sb.total, state.gains.get(cid, 0.0),
                                reason, reasons, sb.to_dict())
        else:
            reason = excluded.get(cid) or state.reasons.get(cid) or "lower marginal gain than the selected chunks"
            out[cid] = Decision(cid, False, FULL, 0, full, sb.total, 0.0, reason, list(sb.reasons), sb.to_dict())
    return out

