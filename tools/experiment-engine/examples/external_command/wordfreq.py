"""In-process implementations of the same word-frequency task, plus the case generator."""
from __future__ import annotations

import random
import re
from collections import Counter

WORDS = ("the quick brown fox jumps over lazy dog invoice ledger payment vendor approval budget audit "
         "agent model latency token cache trace retry timeout").split()


def count_counter(text: str) -> dict:
    words = re.findall(r"[a-z']+", text.lower())
    counts = Counter(words)
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return {"words": len(words), "unique": len(counts), "top": [list(t) for t in top]}


def count_dict(text: str) -> dict:
    counts: dict[str, int] = {}
    total = 0
    for raw in text.lower().split():
        for w in re.findall(r"[a-z']+", raw):
            counts[w] = counts.get(w, 0) + 1
            total += 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return {"words": total, "unique": len(counts), "top": [list(t) for t in top]}


def make_cases(seed: int, n: int = 6) -> list[dict]:
    rng = random.Random(seed)
    cases = []
    for i in range(n):
        size = [50, 200, 1000, 3000, 8000, 15000][i % 6]
        text = " ".join(rng.choice(WORDS) for _ in range(size))
        cases.append({"id": f"text-{size}", "input": text, "expected": count_counter(text)})
    return cases
