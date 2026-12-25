"""Candidate functions used by the experiment-engine tests."""
from __future__ import annotations

import os
import random
import time


def good_sort(xs):
    return sorted(xs)


def slow_sort(xs):
    out = list(xs)
    for i in range(len(out)):  # O(n^2) selection sort
        m = min(range(i, len(out)), key=out.__getitem__)
        out[i], out[m] = out[m], out[i]
    return out


def wrong_sort(xs):
    return list(xs)


def inplace_sort(xs):
    xs.sort()  # mutates its input: the engine must hand every trial a fresh copy
    return xs


def crash(xs):
    os._exit(17)


def hang(xs):
    time.sleep(60)
    return xs


def raises(xs):
    raise RuntimeError("kaboom")


def roll(xs):
    return random.random()


def add(a, b):
    return a + b


def greet(name, punctuation="!"):
    return f"hi {name}{punctuation}"


def allocate(n):
    block = [0] * n
    return len(block)


def make_cases(seed, n=4):
    rng = random.Random(seed)
    return [{"id": f"c{i}", "input": [rng.randint(0, 99) for _ in range(20 + 10 * i)]} for i in range(n)]


def sorted_checker(case_input, output, expected):
    return output == sorted(case_input), "not sorted"


def length_metric(case_input, output, expected):
    return float(len(output)) if isinstance(output, list) else 0.0
