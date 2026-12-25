"""Rationale mining: which words in free-text rationales are characteristic of each decision?

Uses the weighted log-odds ratio with an informative Dirichlet prior (Monroe, Colaresi &
Quinn, 2008, "Fightin' Words"): for decision *i* against all other decisions,

    delta_w = log((y_iw + a_w) / (n_i + a0 - y_iw - a_w)) - log((y_jw + a_w) / (n_j + a0 - y_jw - a_w))
    z_w     = delta_w / sqrt(1 / (y_iw + a_w) + 1 / (y_jw + a_w))

with the prior ``a_w`` proportional to the word's frequency in the whole corpus. Terms with a
large z that do not correspond to any existing feature hint at a *missing feature* (e.g.
"duplicate" behind many rejections when there is no duplicate-check column).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any, Iterable, Sequence

STOPWORDS = set("""a an the and or of to in on for with by at from is are was were be been it its this that as
not no but if then than so too very can could should would will may might must has have had do does did
i we you he she they them our your their my me us about above after again all am any because before being
below between both during each few further here how into more most other out over own same some such there
these those through under until up when where which while who whom why""".split())
_TOKEN = re.compile(r"[^\W\d_](?:[^\W_]|')*|\d+", re.UNICODE)


def tokenize(text: str, *, bigrams: bool = True) -> list[str]:
    words = [w for w in _TOKEN.findall(str(text).lower()) if w not in STOPWORDS and len(w) > 1]
    if not bigrams:
        return words
    return words + [f"{a} {b}" for a, b in zip(words, words[1:])]


@dataclass
class Term:
    term: str
    decision: str
    z: float
    delta: float
    count_in_decision: int
    count_elsewhere: int
    covered_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def log_odds(texts: Sequence[str | None], labels: Sequence[str], *, prior_scale: float = 1.0,
             min_count: int = 3, bigrams: bool = True) -> dict[str, list[Term]]:
    """Per decision, all terms sorted by z-score (descending)."""
    if not math.isfinite(prior_scale) or prior_scale <= 0:
        raise ValueError(f"prior_scale must be finite and > 0, got {prior_scale!r}")
    if min_count < 1:
        raise ValueError(f"min_count must be >= 1, got {min_count!r}")
    per: dict[str, Counter[str]] = {}
    for t, y in zip(texts, labels):
        if not t:
            continue
        per.setdefault(y, Counter()).update(tokenize(t, bigrams=bigrams))
    total: Counter[str] = Counter()
    for c in per.values():
        total.update(c)
    corpus = sum(total.values())
    if not corpus:
        return {}
    a0 = prior_scale * corpus
    alpha = {w: prior_scale * total[w] for w in total}
    out: dict[str, list[Term]] = {}
    for dec, counts in per.items():
        n_i = sum(counts.values())
        n_j = corpus - n_i
        terms = []
        for w, tw in total.items():
            if tw < min_count:
                continue
            yi = counts.get(w, 0)
            yj = tw - yi
            aw = alpha[w]
            denom_i = n_i + a0 - yi - aw
            denom_j = n_j + a0 - yj - aw
            if denom_i <= 0 or denom_j <= 0:
                delta = 0.0
                z = 0.0
            else:
                li = math.log((yi + aw) / denom_i)
                lj = math.log((yj + aw) / denom_j)
                delta = li - lj
                var = 1.0 / (yi + aw) + 1.0 / (yj + aw)
                z = delta / math.sqrt(var)
            terms.append(Term(w, dec, z, delta, yi, yj))
        out[dec] = sorted(terms, key=lambda t: -t.z)
    return out


def _vocab_of_features(feature_names: Iterable[str], values: Iterable[str]) -> set[str]:
    vocab: set[str] = set()
    for name in feature_names:
        for part in re.split(r"[._\s-]+", name.lower()):
            if part:
                vocab.add(part)
                vocab.add(part.rstrip("s"))
    for v in values:
        for part in re.split(r"[._\s-]+", str(v).lower()):
            if part:
                vocab.add(part)
    return vocab


def mine(texts: Sequence[str | None], labels: Sequence[str], *, feature_names: Iterable[str] = (),
         feature_values: Iterable[str] = (), predictions: Sequence[str] | None = None, top: int = 10,
         z_threshold: float = 1.96, min_count: int = 3, min_unexplained: float = 0.5) -> dict[str, Any]:
    """Top terms per decision plus suggestions for features the data does not have yet.

    With *predictions* (what the current tree decides for each row) a term is suggested as a
    missing feature when it is characteristic of a decision **and** the tree mostly fails on the
    cases that mention it (share of mis-predicted rows >= *min_unexplained*): the rationale
    names a reason the features cannot see. Without predictions, a term is suggested when
    no feature name or categorical value covers it.
    """
    scores = log_odds(texts, labels, min_count=min_count)
    vocab = _vocab_of_features(feature_names, feature_values)
    label_words = {w for lab in set(labels) for w in re.split(r"[._\s-]+", lab.lower()) if w}
    feature_list = list(feature_names)
    top_terms: dict[str, list[Term]] = {}
    suggestions = []
    tokens = [set(tokenize(t, bigrams=False)) if t else set() for t in texts]
    for dec, terms in sorted(scores.items()):
        chosen = [t for t in terms if t.z >= z_threshold][:top]
        for t in chosen:
            words = [w for w in t.term.split() if not w.isdigit()]
            hit = next((w for w in words if w in vocab or w.rstrip("s") in vocab), None)
            if hit:
                t.covered_by = next((f for f in feature_list if hit in f.lower()), hit)
        top_terms[dec] = chosen
        for t in (x for x in terms if x.z >= z_threshold):
            if " " in t.term or t.term.isdigit() or t.term in label_words or t.term.rstrip("s") in label_words:
                continue
            rows = [i for i, tk in enumerate(tokens) if t.term in tk and labels[i] == dec]
            if len(rows) < min_count:
                continue
            entry = {"term": t.term, "decision": dec, "z": round(t.z, 2), "mentions": len(rows)}
            if predictions is not None:
                missed = sum(1 for i in rows if predictions[i] != dec)
                share = missed / len(rows)
                if share < min_unexplained:
                    continue
                entry["unexplained"] = round(share, 3)
                entry["suggestion"] = (f"Rationales mentioning '{t.term}' are characteristic of '{dec}' (z={t.z:.1f}), "
                                       f"but the tree gets {missed} of those {len(rows)} cases wrong: add a column that "
                                       f"captures '{t.term}'.")
            else:
                hit = t.term in vocab or t.term.rstrip("s") in vocab
                if hit:
                    continue
                entry["suggestion"] = (f"Consider a feature capturing '{t.term}': it is strongly associated with "
                                       f"'{dec}' (z={t.z:.1f}, {len(rows)} rationales) but no existing column "
                                       f"describes it.")
            suggestions.append(entry)
    suggestions.sort(key=lambda s: (-s.get("unexplained", 0) * s["mentions"], -s["z"]))
    return {"top_terms": {d: [t.to_dict() for t in ts] for d, ts in top_terms.items()}, "suggestions": suggestions,
            "documents": sum(1 for t in texts if t), "used_predictions": predictions is not None}
