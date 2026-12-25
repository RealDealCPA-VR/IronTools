"""Near-duplicate detection: word-shingle MinHash with LSH banding."""
from __future__ import annotations

import hashlib
import random
import re
from typing import Sequence

_P = (1 << 61) - 1
_WORDS = re.compile(r"\w+")


def shingles(text: str, k: int = 5) -> set[int]:
    words = [w.lower() for w in _WORDS.findall(text)]
    if not words:
        return set()
    k = max(1, min(k, len(words)))
    out = set()
    for i in range(len(words) - k + 1):
        h = hashlib.blake2b(" ".join(words[i:i + k]).encode(), digest_size=8).digest()
        out.add(int.from_bytes(h, "little") % _P)
    return out


class MinHasher:
    def __init__(self, num_perm: int = 64, seed: int = 1):
        rnd = random.Random(seed)
        self.num_perm = num_perm
        self.params = [(rnd.randrange(1, _P), rnd.randrange(0, _P)) for _ in range(num_perm)]

    def signature(self, sh: set[int]) -> tuple[int, ...]:
        if not sh:
            return tuple([_P] * self.num_perm)
        return tuple(min((a * x + b) % _P for x in sh) for a, b in self.params)

    @staticmethod
    def similarity(s1: Sequence[int], s2: Sequence[int]) -> float:
        if not s1:
            return 0.0
        return sum(1 for a, b in zip(s1, s2) if a == b) / len(s1)


def jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b) if (a or b) else 0.0


def near_duplicates(items: Sequence[tuple[str, str]], threshold: float = 0.8, k: int = 5, num_perm: int = 64,
                    bands: int = 16, seed: int = 1, min_words: int = 8) -> list[tuple[str, str, float]]:
    """Pairs ``(id_a, id_b, similarity)`` of near-duplicate texts (``items`` are ``(id, text)``).

    Candidate pairs come from LSH banding over MinHash signatures; each candidate is confirmed
    with the exact shingle Jaccard similarity. Texts with fewer than ``min_words`` words are
    only matched when identical (after whitespace normalisation).
    """
    mh = MinHasher(num_perm, seed)
    bands = max(1, min(bands, num_perm))
    rows = max(1, num_perm // bands)
    sh: dict[str, set[int]] = {}
    sigs: dict[str, tuple[int, ...]] = {}
    exact: dict[str, list[str]] = {}
    small: set[str] = set()
    for cid, text in items:
        norm = " ".join(text.split())
        exact.setdefault(hashlib.sha1(norm.encode()).hexdigest(), []).append(cid)
        if len(_WORDS.findall(text)) < min_words:
            small.add(cid)
            continue
        sh[cid] = shingles(text, k)
        sigs[cid] = mh.signature(sh[cid])
    pairs: dict[tuple[str, str], float] = {}
    for ids in exact.values():
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pairs[(ids[i], ids[j])] = 1.0
    buckets: dict[tuple[int, tuple[int, ...]], list[str]] = {}
    for cid, sig in sigs.items():
        for band in range(bands):
            key = (band, sig[band * rows:(band + 1) * rows])
            buckets.setdefault(key, []).append(cid)
    order = {cid: i for i, (cid, _) in enumerate(items)}
    for ids in buckets.values():
        if len(ids) < 2:
            continue
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = sorted((ids[i], ids[j]), key=order.__getitem__)
                if (a, b) in pairs:
                    continue
                sim = jaccard(sh[a], sh[b])
                if sim >= threshold:
                    pairs[(a, b)] = sim
    return sorted(((a, b, round(s, 4)) for (a, b), s in pairs.items()), key=lambda x: (order[x[0]], order[x[1]]))


def clusters(pairs: Sequence[tuple[str, str, float]]) -> list[set[str]]:
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _ in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[str, set[str]] = {}
    for x in list(parent):
        groups.setdefault(find(x), set()).add(x)
    return [g for g in groups.values() if len(g) > 1]
