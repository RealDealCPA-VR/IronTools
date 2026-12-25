"""Hybrid semantic search: BM25F over identifier sub-tokens and docs, blended with vectors."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

from .embeddings import cosine, unpack
from .textutil import expand_query

FIELDS = ("name_t", "qual_t", "sig_t", "doc_t", "comment_t")
DEFAULT_BOOSTS = {"name_t": 3.0, "qual_t": 1.0, "sig_t": 1.5, "doc_t": 1.0, "comment_t": 0.6}
KIND_PRIOR = {"function": 1.0, "method": 1.0, "class": 1.05, "struct": 1.05, "interface": 0.95, "trait": 0.95,
              "type": 0.9, "enum": 0.9, "variable": 0.8, "attribute": 0.75, "module": 0.85}


@dataclass
class SearchHit:
    symbol_id: int
    score: float
    lexical: float
    vector: float
    name: str
    qualname: str
    kind: str
    repo: str
    path: str
    line: int
    end_line: int
    signature: str
    docstring: str
    matched: list[str] = field(default_factory=list)
    snippet: list[tuple[int, str]] = field(default_factory=list)

    @property
    def location(self) -> str:
        return f"{self.repo}:{self.path}:{self.line}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["location"] = self.location
        return d


class Searcher:
    def __init__(self, index, boosts: dict[str, float] | None = None, k1: float = 1.2, b: float = 0.75):
        self.index = index
        self.c = index.conn
        self.boosts = dict(DEFAULT_BOOSTS)
        if boosts:
            self.boosts.update(boosts)
        self.k1 = k1
        self.b = b
        self._cache_gen: str | None = None
        self._docs: dict[int, dict[str, list[str]]] = {}
        self._inverted: dict[str, set[int]] = {}

    # ------------------------------------------------------------------ corpus
    def _stats(self) -> tuple[int, list[float]]:
        st = self.index.store.get_json("search_stats", {"n": 0, "avg": [1, 1, 1, 1, 1]})
        return int(st["n"]), [a or 1.0 for a in st["avg"]]

    def _load_all(self) -> None:
        gen = self.index.store.get_meta("generation")
        if gen == self._cache_gen and self._docs:
            return
        self._docs.clear()
        self._inverted.clear()
        for r in self.c.execute("SELECT symbol_id, name_t, qual_t, sig_t, doc_t, comment_t FROM search_doc"):
            doc = {f: (r[f] or "").split() for f in FIELDS}
            self._docs[r["symbol_id"]] = doc
            for f in FIELDS:
                for t in doc[f]:
                    self._inverted.setdefault(t, set()).add(r["symbol_id"])
        self._cache_gen = gen

    def _candidates(self, terms: Sequence[str], use_fts: bool) -> tuple[set[int], dict[str, int]]:
        """Candidate symbol ids and document frequencies for ``terms``."""
        if use_fts and self.index.store.fts:
            df: dict[str, int] = {}
            ids: set[int] = set()
            for t in terms:
                safe = t.strip().replace('"', '""')
                if not safe:
                    df[t] = 0
                    continue
                rows = self.c.execute("SELECT rowid FROM symbol_fts WHERE symbol_fts MATCH ?", (f'"{safe}"',)).fetchall()
                df[t] = len(rows)
                ids.update(r[0] for r in rows)
            return ids, df
        self._load_all()
        ids = set()
        df = {}
        for t in terms:
            posting = self._inverted.get(t, set())
            df[t] = len(posting)
            ids |= posting
        return ids, df

    def _docs_for(self, ids: Sequence[int]) -> dict[int, dict[str, list[str]]]:
        if self._docs and self._cache_gen == self.index.store.get_meta("generation"):
            return {i: self._docs[i] for i in ids if i in self._docs}
        out: dict[int, dict[str, list[str]]] = {}
        ids = list(ids)
        for k in range(0, len(ids), 500):
            chunk = ids[k:k + 500]
            q = ",".join("?" * len(chunk))
            for r in self.c.execute(f"SELECT symbol_id, name_t, qual_t, sig_t, doc_t, comment_t FROM search_doc "
                                    f"WHERE symbol_id IN ({q})", chunk):
                out[r["symbol_id"]] = {f: (r[f] or "").split() for f in FIELDS}
        return out

    # ------------------------------------------------------------------ scoring
    def bm25(self, query: str, use_synonyms: bool = True, use_fts: bool = True) -> tuple[dict[int, float], dict[int, list[str]]]:
        qterms = expand_query(query, use_synonyms)
        if not qterms:
            return {}, {}
        n, avg = self._stats()
        ids, _ = self._candidates(list(qterms), use_fts)
        docs = self._docs_for(sorted(ids))
        # Exact document frequency over loaded docs guarantees identical scores with or without FTS5.
        df = {t: sum(1 for doc in docs.values() if any(t in doc[f] for f in FIELDS)) for t in qterms}
        scores: dict[int, float] = {}
        matched: dict[int, list[str]] = {}
        for sid, doc in docs.items():
            total = 0.0
            hits = []
            for t, qw in qterms.items():
                tf_comb = 0.0
                for k, f in enumerate(FIELDS):
                    tf = doc[f].count(t)
                    if tf:
                        norm = 1 - self.b + self.b * (len(doc[f]) / avg[k])
                        tf_comb += self.boosts[f] * tf / norm
                if tf_comb <= 0:
                    continue
                d = df.get(t, 0)
                idf = math.log(1 + max(0.0, (n - d + 0.5) / (d + 0.5)))
                total += qw * idf * (tf_comb * (self.k1 + 1)) / (tf_comb + self.k1)
                hits.append(t)
            if total > 0:
                scores[sid] = total
                matched[sid] = hits
        return scores, matched

    def _allowed_ids(self, kinds: Sequence[str] | None, repo: str | None, lang: str | None) -> set[int] | None:
        if not kinds and not repo and not lang:
            return None
        where: list[str] = []
        params: list[str] = []
        if kinds:
            where.append(f"s.kind IN ({','.join('?' * len(kinds))})")
            params.extend(kinds)
        if repo:
            where.append("r.name = ?")
            params.append(repo)
        if lang:
            where.append("f.lang = ?")
            params.append(lang)
        sql = ("SELECT s.id FROM symbol s JOIN file f ON f.id = s.file_id JOIN repo r ON r.id = f.repo_id "
               "WHERE " + " AND ".join(where))
        return {int(r[0]) for r in self.c.execute(sql, params)}

    def search(self, query: str, limit: int = 10, kinds: Sequence[str] | None = None, repo: str | None = None,
               lang: str | None = None, alpha: float = 0.3, use_synonyms: bool = True, use_fts: bool = True,
               snippet_lines: int = 6) -> list[SearchHit]:
        if not 0.0 <= alpha <= 1.0:
            raise ValueError(f"alpha must be between 0 and 1, got {alpha}")
        if limit <= 0 or not query.strip():
            return []
        allowed = self._allowed_ids(kinds, repo, lang)
        if allowed is not None and not allowed:
            return []
        lex, matched = self.bm25(query, use_synonyms, use_fts)
        if allowed is not None:
            lex = {s: v for s, v in lex.items() if s in allowed}
        stored_emb = self.index.store.get_meta("embedder")
        use_vec = alpha > 0 and (stored_emb is None or stored_emb == self.index.embedder.name)
        qvec = self.index.embedder.embed([query])[0] if use_vec else None
        cand = sorted(lex, key=lambda s: -lex[s])[:300]
        vec_scores: dict[int, float] = {}
        if qvec is not None and any(qvec):
            rows = self.c.execute("SELECT symbol_id, vec FROM embedding").fetchall()
            for r in rows:
                sid = int(r[0])
                if allowed is not None and sid not in allowed:
                    continue
                v = cosine(qvec, unpack(r[1]))
                if v > 0:
                    vec_scores[sid] = v
            extra = sorted((s for s in vec_scores if s not in lex), key=lambda s: -vec_scores[s])[:max(limit, 20)]
            cand = list(dict.fromkeys(cand + extra))
        if not cand:
            return []
        max_lex = max(lex.values()) if lex else 1.0
        meta = self._meta(cand)
        qnorm = query.strip().lower().replace("_", "").replace("-", "")
        results: list[SearchHit] = []
        for sid in cand:
            m = meta.get(sid)
            if m is None:
                continue
            if kinds and m["kind"] not in kinds:
                continue
            if repo and m["repo"] != repo:
                continue
            if lang and m["lang"] != lang:
                continue
            l_score = lex.get(sid, 0.0) / max_lex if max_lex else 0.0
            v_score = vec_scores.get(sid, 0.0)
            score = (1 - alpha) * l_score + alpha * v_score
            if score <= 0:
                continue
            score *= KIND_PRIOR.get(m["kind"], 1.0)
            if m["name"].lower().replace("_", "") == qnorm:
                score *= 1.5
            results.append(SearchHit(
                symbol_id=sid, score=round(score, 6), lexical=round(l_score, 6), vector=round(v_score, 6),
                name=m["name"], qualname=m["qualname"] or m["module"], kind=m["kind"], repo=m["repo"], path=m["path"],
                line=m["line"], end_line=m["end_line"], signature=m["signature"] or "", docstring=m["docstring"] or "",
                matched=matched.get(sid, []),
            ))
        results.sort(key=lambda h: (-h.score, h.repo, h.path, h.line))
        results = results[:limit]
        for h in results:
            h.snippet = self._snippet(meta[h.symbol_id], snippet_lines)
        return results

    def _meta(self, ids: Sequence[int]) -> dict[int, dict]:
        out: dict[int, dict] = {}
        ids = list(ids)
        for k in range(0, len(ids), 500):
            chunk = ids[k:k + 500]
            q = ",".join("?" * len(chunk))
            for r in self.c.execute(
                    f"SELECT s.id, s.name, s.qualname, s.kind, s.line, s.end_line, s.signature, s.docstring, "
                    f"f.path, f.lang, f.module, r.name AS repo, r.root FROM symbol s JOIN file f ON f.id = s.file_id "
                    f"JOIN repo r ON r.id = f.repo_id WHERE s.id IN ({q})", chunk):
                out[r["id"]] = dict(r)
        return out

    @staticmethod
    def _snippet(m: dict, n: int) -> list[tuple[int, str]]:
        if n <= 0:
            return []
        p = Path(m["root"]) / m["path"]
        try:
            lines = p.read_text(encoding="utf-8-sig", errors="replace").split("\n")
        except OSError:
            text = (m["signature"] or "") + ("\n" + m["docstring"].split("\n")[0] if m["docstring"] else "")
            return [(m["line"], l) for l in text.split("\n") if l]
        start = max(1, m["line"])
        end = min(len(lines), max(start, m["end_line"] or start), start + n - 1)
        return [(i, lines[i - 1].rstrip()) for i in range(start, end + 1)]


def search(index, query: str, **kwargs) -> list[SearchHit]:
    return Searcher(index).search(query, **kwargs)
