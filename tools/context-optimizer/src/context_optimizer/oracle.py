"""Oracle mode: find a minimal sufficient subset with delta debugging (Zeller's ddmin).

The judge is any callable ``judge(chunks) -> bool`` telling whether a subset is sufficient for the
task — a test suite run against a model's answer, a human, or (in evaluation) "all gold chunks are
present". ``ddmin`` returns a *1-minimal* subset: removing any single remaining chunk makes it
insufficient.
"""
from __future__ import annotations

from typing import Callable, Sequence, TypeVar

T = TypeVar("T")


def ddmin(items: Sequence[T], judge: Callable[[list[T]], bool], max_tests: int = 10000) -> list[T]:
    """Minimise ``items`` while ``judge`` stays true. ``judge(items)`` must be true."""
    cache: dict[tuple[int, ...], bool] = {}
    tests = 0
    index = list(range(len(items)))

    def test(idx: list[int]) -> bool:
        nonlocal tests
        key = tuple(idx)
        if key not in cache:
            tests += 1
            if tests > max_tests:
                raise RuntimeError(f"ddmin exceeded {max_tests} judge calls")
            cache[key] = bool(judge([items[i] for i in idx]))
        return cache[key]

    if not test(index):
        raise ValueError("the full set is not sufficient according to the judge")
    if test([]):
        return []
    current = index
    n = 2
    while len(current) >= 2:
        size = len(current)
        chunk = max(1, size // n)
        subsets = [current[i:i + chunk] for i in range(0, size, chunk)]
        reduced = False
        for s in subsets:                       # try each subset alone
            if test(s):
                current, n, reduced = s, 2, True
                break
        if not reduced:
            for s in subsets:                   # try each complement
                comp = [i for i in current if i not in s]
                if comp and test(comp):
                    current, n, reduced = comp, max(n - 1, 2), True
                    break
        if not reduced:
            if n >= size:
                break
            n = min(size, n * 2)
    return [items[i] for i in current]


def minimal_sufficient(chunks: Sequence[T], judge: Callable[[list[T]], bool],
                       start: Sequence[T] | None = None) -> list[T] | None:
    """1-minimal sufficient subset, searching from ``start`` (e.g. an optimizer selection) when it
    is sufficient, else from all ``chunks``. ``None`` when even the full pool is insufficient."""
    seen: dict[tuple[int, ...], bool] = {}

    def cached_judge(sub: list[T]) -> bool:
        key = tuple(id(x) for x in sub)
        if key not in seen:
            seen[key] = bool(judge(sub))
        return seen[key]

    if start is not None:
        start_list = list(start)
        if cached_judge(start_list):
            return ddmin(start_list, cached_judge)
    full_list = list(chunks)
    if not cached_judge(full_list):
        return None
    return ddmin(full_list, cached_judge)
