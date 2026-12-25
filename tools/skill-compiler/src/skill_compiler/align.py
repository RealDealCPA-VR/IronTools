"""Multi-trace alignment: progressive LCS over node signatures.

The first trace seeds a list of *slots*; each further trace is aligned to the current slot
list with a longest-common-subsequence on signatures. Matched nodes join the slot,
unmatched nodes become new slots at the right position, and slots a trace does not match
are absent for that trace. Slots present in every trace are required; others optional.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .loops import LoopNode, Node


@dataclass
class Slot:
    sig: str
    instances: dict[int, Node] = field(default_factory=dict)

    @property
    def is_loop(self) -> bool:
        return self.sig.startswith("loop(")

    def present(self) -> set[int]:
        return set(self.instances)

    def first(self) -> Node:
        return self.instances[min(self.instances)]


def lcs_pairs(a: list[str], b: list[str]) -> list[tuple[int, int]]:
    """Index pairs of one longest common subsequence (prefers earliest matches)."""
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            dp[i][j] = dp[i + 1][j + 1] + 1 if a[i] == b[j] else max(dp[i + 1][j], dp[i][j + 1])
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < n and j < m:
        if a[i] == b[j]:
            pairs.append((i, j))
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def align(traces: list[list[Node]]) -> list[Slot]:
    if not traces:
        return []
    slots = [Slot(n.sig, {0: n}) for n in traces[0]]
    for t, nodes in enumerate(traces[1:], start=1):
        pairs = lcs_pairs([s.sig for s in slots], [n.sig for n in nodes])
        merged: list[Slot] = []
        pi = pj = 0
        for i, j in pairs + [(len(slots), len(nodes))]:
            merged.extend(slots[pi:i])
            merged.extend(Slot(n.sig, {t: n}) for n in nodes[pj:j])
            if i < len(slots):
                slots[i].instances[t] = nodes[j]
                merged.append(slots[i])
            pi, pj = i + 1, j + 1
        slots = merged
    return slots


def consistency(slots: list[Slot], n_traces: int) -> float:
    """Fraction of slots present in every trace."""
    if not slots:
        return 0.0
    return sum(1 for s in slots if len(s.instances) == n_traces) / len(slots)


def describe_alignment(slots: list[Slot], n_traces: int) -> list[str]:
    rows = []
    for s in slots:
        marks = "".join("x" if t in s.instances else "." for t in range(n_traces))
        extra = ""
        if s.is_loop:
            its = [len(n.iterations) for n in s.instances.values() if isinstance(n, LoopNode)]
            extra = f" iterations={its}"
        rows.append(f"[{marks}] {s.sig}{extra}")
    return rows
