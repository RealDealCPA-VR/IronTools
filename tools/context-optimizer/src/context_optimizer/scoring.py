"""Relevance scoring with an explainable breakdown."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from .model import CHAT, CODE, DOC, LOG, TEXT, TOOL, TRACE, Chunk, ScoreBreakdown
from .textutil import expand, mentions, split_identifier, terms

DEFAULT_PRIORS = {CODE: 0.6, DOC: 0.5, CHAT: 0.4, TOOL: 0.45, LOG: 0.35, TRACE: 0.4, TEXT: 0.3}
_PROBLEM = re.compile(r"\b(errors?|exceptions?|fail(s|ed|ing|ures?)?|bugs?|crash(es|ed)?|traceback|broken|timeouts?|"
                      r"timed out|wrong|incorrect|regression|not (working|being|sent|delivered|arriving)|stopped|"
                      r"missing|doesn't|isn't|won't|cannot|can't)\b", re.I)


_WEIGHT_FIELDS = frozenset({"bm25", "identifiers", "mentions", "recency", "prior", "evidence", "dependency",
                             "dependency_hops"})


@dataclass
class Weights:
    bm25: float = 0.45
    identifiers: float = 0.25
    mentions: float = 0.6
    recency: float = 0.05
    prior: float = 0.1
    evidence: float = 0.25         # bonus for error-bearing chunks when the task reports a problem
    dependency: float = 0.5        # fraction of a chunk's score propagated to what it uses
    dependency_hops: int = 2
    priors: dict = field(default_factory=lambda: dict(DEFAULT_PRIORS))

    @classmethod
    def parse(cls, spec: str | None) -> "Weights":
        """``"bm25=0.5,mentions=1"`` -> Weights."""
        w = cls()
        if not spec:
            return w
        for part in spec.split(","):
            if not part.strip():
                continue
            if "=" not in part:
                raise ValueError(f"expected key=value in weight spec {part!r}")
            k, _, v = part.partition("=")
            k = k.strip()
            if k.startswith("prior."):
                kind = k[6:].strip()
                if not kind:
                    raise ValueError(f"missing kind in weight {k!r}")
                w.priors[kind] = float(v)
            elif k in _WEIGHT_FIELDS:
                val = int(v) if k == "dependency_hops" else float(v)
                if k == "dependency_hops" and val < 0:
                    raise ValueError("dependency_hops must be non-negative")
                setattr(w, k, val)
            else:
                raise ValueError(f"unknown weight {k!r}")
        return w


def chunk_terms(c: Chunk) -> list[str]:
    """Terms of a chunk for lexical matching: text, title, symbol and path parts."""
    extra = f"{c.title} {c.symbol} {c.source.replace('/', ' ').replace('.', ' ')}"
    return terms(c.text) + terms(extra)


class Scorer:
    def __init__(self, chunks: list[Chunk], weights: Weights | None = None, k1: float = 1.2, b: float = 0.75,
                 ignore_definitions: set[str] | frozenset = frozenset()):
        self.chunks = chunks
        self.w = weights or Weights()
        self.k1, self.b = k1, b
        self.tf: dict[str, Counter] = {c.id: Counter(chunk_terms(c)) for c in chunks}
        self.len = {cid: sum(tf.values()) for cid, tf in self.tf.items()}
        self.avg = (sum(self.len.values()) / len(self.len)) if self.len else 1.0
        self.df: Counter = Counter()
        for tf in self.tf.values():
            self.df.update(tf.keys())
        self.n = len(chunks)
        mt = [c.meta.get("mtime", 0.0) for c in chunks if c.meta.get("mtime")]
        self.mt_lo, self.mt_hi = (min(mt), max(mt)) if mt else (0.0, 0.0)
        self.defined_by: dict[str, list[str]] = {}
        for c in chunks:
            if c.id in ignore_definitions:  # e.g. near-duplicates: do not split dependency credit with them
                continue
            for d in c.defines:
                key = d.split(".")[-1].lower()
                if len(key) > 1:
                    self.defined_by.setdefault(key, []).append(c.id)
        self.by_id = {c.id: c for c in chunks}

    def idf(self, t: str) -> float:
        d = self.df.get(t, 0)
        return math.log(1 + (self.n - d + 0.5) / (d + 0.5))

    def query(self, task: str) -> dict[str, float]:
        return expand(terms(task))

    def bm25(self, q: dict[str, float]) -> dict[str, float]:
        out = {}
        for cid, tf in self.tf.items():
            s = 0.0
            norm = 1 - self.b + self.b * (self.len[cid] / self.avg if self.avg else 1)
            for t, qw in q.items():
                f = tf.get(t)
                if f:
                    s += qw * self.idf(t) * f * (self.k1 + 1) / (f + self.k1 * norm)
            out[cid] = s
        return out

    def score(self, task: str) -> dict[str, ScoreBreakdown]:
        q = self.query(task)
        raw = self.bm25(q)
        mx = max(raw.values(), default=0.0) or 1.0
        ment = mentions(task)
        task_terms = set(terms(task))
        task_idf_total = sum(self.idf(t) for t in task_terms) or 1.0
        problem = bool(_PROBLEM.search(task))
        out: dict[str, ScoreBreakdown] = {}
        for c in self.chunks:
            sb = ScoreBreakdown()
            sb.bm25 = raw[c.id] / mx
            if sb.bm25 > 0.5:
                top = sorted((t for t in q if self.tf[c.id].get(t)), key=lambda t: -self.idf(t))[:4]
                sb.reasons.append(f"matches {', '.join(top)}")
            # identifier overlap: task terms that name things this chunk defines (strong) or uses (weak)
            def_terms = {p for d in c.defines for p in (terms(d) + [d.split('.')[-1].lower()])}
            use_terms = {p for u in c.uses[:400] for p in split_identifier(u)}
            hit_def = task_terms & def_terms
            hit_use = (task_terms & use_terms) - hit_def
            sb.identifiers = min(1.0, (sum(self.idf(t) for t in hit_def) + 0.3 * sum(self.idf(t) for t in hit_use))
                                 / task_idf_total)
            if hit_def:
                sb.reasons.append(f"defines {', '.join(sorted(hit_def)[:4])}")
            # explicit mentions
            m = 0.0
            for p in ment["paths"]:
                pl = p.lower().lstrip("./")
                src = c.source.lower()
                if src == pl or src.endswith("/" + pl) or (("/" not in pl) and src.rsplit("/", 1)[-1] == pl):
                    m = max(m, 1.0 if c.meta.get("role") != "header" else 0.6)
                    sb.reasons.append(f"file `{p}` mentioned")
            for s in ment["symbols"]:
                sl = s.lower()
                names = {d.lower() for d in c.defines} | {d.split(".")[-1].lower() for d in c.defines}
                if c.symbol:
                    names.add(c.symbol.lower())
                    names.add(c.symbol.split(".")[-1].lower())
                if sl in names:
                    m = max(m, 1.0)
                    sb.reasons.append(f"defines mentioned `{s}`")
                elif c.kind == DOC and sl in (c.title or "").lower():
                    m = max(m, 0.6)
                    sb.reasons.append(f"section mentions `{s}`")
                elif sl in {u.lower() for u in c.uses}:
                    m = max(m, 0.3)
            sb.mentions = m
            # recency
            if c.recency:
                sb.recency = c.recency
            elif self.mt_hi > self.mt_lo:
                sb.recency = (c.meta.get("mtime", self.mt_lo) - self.mt_lo) / (self.mt_hi - self.mt_lo)
            else:
                sb.recency = 0.5
            # type prior (+ problem-focused boost for error-bearing operational chunks)
            prior = self.w.priors.get(c.kind, 0.3)
            if c.meta.get("role") == "header":
                prior *= 0.7
            sb.prior = prior
            if problem and c.meta.get("errors") and sb.bm25 > 0.2:
                sb.evidence = min(1.0, 0.5 + 0.25 * c.meta["errors"])
                sb.reasons.append("error evidence for a problem report")
            relevance_gate = 1.0 if (sb.bm25 > 0 or sb.identifiers > 0 or sb.mentions > 0) else 0.0
            sb.total = (self.w.bm25 * sb.bm25 + self.w.identifiers * sb.identifiers + self.w.mentions * sb.mentions
                        + self.w.evidence * sb.evidence
                        + relevance_gate * (self.w.recency * sb.recency + self.w.prior * sb.prior))
            out[c.id] = sb
        self._propagate(out)
        return out

    def _propagate(self, scores: dict[str, ScoreBreakdown]) -> None:
        """Dependency closure: what a relevant chunk uses becomes relevant too (decaying per hop)."""
        if self.w.dependency <= 0:
            return
        base = {cid: sb.total for cid, sb in scores.items()}
        frontier = dict(base)
        for hop in range(self.w.dependency_hops):
            nxt: dict[str, float] = {}
            for cid, s in frontier.items():
                if s <= 0.05:
                    continue
                c = self.by_id[cid]
                used = {u.split(".")[-1].lower() for u in c.uses}
                if c.kind == CODE:
                    for imp in c.meta.get("imports", []):
                        used |= {x.lower() for x in re.findall(r"[A-Za-z_]\w*", imp)}
                for name in used:
                    targets = [t for t in self.defined_by.get(name, []) if t != cid]
                    if not targets or len(targets) > 6:
                        continue
                    share = self.w.dependency * s / len(targets)
                    for t in targets:
                        if share > nxt.get(t, 0.0):
                            nxt[t] = share
                            if share > scores[t].dependency:
                                scores[t].reasons.append(f"used by {self.by_id[cid].symbol or cid} (`{name}`)")
            for t, v in nxt.items():
                if v > scores[t].dependency:
                    scores[t].dependency = v
            frontier = nxt
        for cid, sb in scores.items():
            sb.total = base[cid] + sb.dependency
            # keep reasons short and unique
            seen = []
            for r in sb.reasons:
                if r and r not in seen:
                    seen.append(r)
            sb.reasons = seen[:6]
