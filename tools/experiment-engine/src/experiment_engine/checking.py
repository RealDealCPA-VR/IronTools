"""Correctness checking of candidate outputs."""
from __future__ import annotations

import json
import math
from typing import Any, Callable

from .spec import load_callable


def _jsonable(value: Any) -> Any:
    """Normalise tuples/sets/etc. through a JSON round-trip (sets become sorted lists)."""
    def default(o: Any) -> Any:
        if isinstance(o, (set, frozenset)):
            return sorted(o, key=repr)
        if hasattr(o, "__dict__"):
            return o.__dict__
        return repr(o)
    return json.loads(json.dumps(value, default=default))


def _float_equal(a: Any, b: Any, tol: float, rel: float) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if math.isnan(a) and math.isnan(b):
            return True
        return math.isclose(a, b, rel_tol=rel, abs_tol=tol)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_float_equal(a[k], b[k], tol, rel) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_float_equal(x, y, tol, rel) for x, y in zip(a, b))
    return a == b


def _strict_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def describe_mismatch(output: Any, expected: Any, limit: int = 120) -> str:
    o, e = repr(output), repr(expected)
    return f"got {o[:limit]}{'…' if len(o) > limit else ''}, expected {e[:limit]}{'…' if len(e) > limit else ''}"


def compare_output(output: Any, expected: Any, spec: dict[str, Any]) -> tuple[bool, str]:
    """Compare *output* with *expected* according to ``spec['mode']``."""
    mode = spec.get("mode", "exact")
    if mode == "none":
        return True, ""
    if mode == "exact":
        ok = _strict_equal(_jsonable(output), _jsonable(expected))
    elif mode == "text":
        norm = lambda v: "\n".join(ln.rstrip() for ln in str(v).strip().splitlines())  # noqa: E731
        ok = norm(output) == norm(expected)
    elif mode == "json":
        ok = _strict_equal(_jsonable(output), _jsonable(expected))
    elif mode == "float":
        ok = _float_equal(_jsonable(output), _jsonable(expected), float(spec.get("tolerance", 1e-9)),
                          float(spec.get("rel_tolerance", 0.0)))
    elif mode == "unordered":
        try:
            ok = sorted(_jsonable(output), key=repr) == sorted(_jsonable(expected), key=repr)
        except TypeError:
            ok = False
    else:
        raise ValueError(f"unknown compare mode {mode!r}")
    return ok, "" if ok else describe_mismatch(output, expected)


class Checker:
    """Decides whether one output is correct (expected value and/or checker function)."""

    def __init__(self, compare: dict[str, Any], checker: str | None = None, paths: list[str] | None = None) -> None:
        self.compare = compare
        self.checker_target = checker
        self.paths = paths or []
        self._fn: Callable[..., Any] | None = None

    @property
    def fn(self) -> Callable[..., Any] | None:
        if self.checker_target and self._fn is None:
            self._fn = load_callable(self.checker_target, self.paths)
        return self._fn

    def check(self, case_input: Any, output: Any, expected: Any, has_expected: bool) -> tuple[bool, str]:
        if self.fn is not None:
            try:
                res = self.fn(case_input, output, expected)
            except Exception as exc:  # noqa: BLE001 - checker failure = incorrect
                return False, f"checker raised {type(exc).__name__}: {exc}"
            if isinstance(res, tuple):
                return bool(res[0]), str(res[1]) if len(res) > 1 else ""
            if isinstance(res, (int, float)) and not isinstance(res, bool):
                return res >= 1.0, f"checker score {res}"
            return bool(res), "" if res else "checker rejected output"
        if has_expected:
            return compare_output(output, expected, self.compare)
        return True, ""  # nothing to check against: success = did not crash


def output_size(output: Any) -> int:
    if isinstance(output, bytes):
        return len(output)
    if isinstance(output, str):
        return len(output.encode("utf-8"))
    try:
        return len(json.dumps(output, default=repr).encode("utf-8"))
    except (TypeError, ValueError):
        return len(repr(output))


def custom_metric(target: str, paths: list[str], case_input: Any, output: Any, expected: Any) -> float | None:
    fn = load_callable(target, paths)
    val = fn(case_input, output, expected)
    return None if val is None else float(val)
