"""Five sorting implementations for the sorting shoot-out, plus the seeded case generator."""
from __future__ import annotations

import heapq
import random


def builtin_sorted(items):
    return sorted(items)


def insertion_sort(items):
    a = list(items)
    for i in range(1, len(a)):
        x = a[i]
        j = i - 1
        while j >= 0 and a[j] > x:
            a[j + 1] = a[j]
            j -= 1
        a[j + 1] = x
    return a


def merge_sort(items):
    a = list(items)
    if len(a) <= 1:
        return a
    mid = len(a) // 2
    left, right = merge_sort(a[:mid]), merge_sort(a[mid:])
    out, i, j = [], 0, 0
    while i < len(left) and j < len(right):
        if left[i] <= right[j]:
            out.append(left[i])
            i += 1
        else:
            out.append(right[j])
            j += 1
    out.extend(left[i:])
    out.extend(right[j:])
    return out


def quick_sort(items):
    """Randomised three-way quicksort (uses the engine-seeded global RNG)."""
    a = list(items)
    if len(a) <= 1:
        return a
    pivot = a[random.randrange(len(a))]
    return quick_sort([x for x in a if x < pivot]) + [x for x in a if x == pivot] + quick_sort([x for x in a if x > pivot])


def heap_sort(items):
    h = list(items)
    heapq.heapify(h)
    return [heapq.heappop(h) for _ in range(len(h))]


def make_cases(seed, sizes=(50, 300, 1200)):
    """Random, sorted, reversed and duplicate-heavy lists of several sizes."""
    rng = random.Random(seed)
    cases = []
    for n in sizes:
        rand = [rng.randint(-10_000, 10_000) for _ in range(n)]
        shapes = {
            "random": rand,
            "sorted": sorted(rand),
            "reversed": sorted(rand, reverse=True),
            "dupes": [rng.randint(0, 9) for _ in range(n)],
        }
        for shape, data in shapes.items():
            cases.append({"id": f"{shape}-{n}", "input": data, "expected": sorted(data), "tags": [shape]})
    return cases
