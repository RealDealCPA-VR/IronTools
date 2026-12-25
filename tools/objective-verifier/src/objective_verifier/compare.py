"""Comparison operators shared by all checks (with numeric tolerance)."""
from __future__ import annotations

import math
import re
from typing import Any

OPERATORS = (
    "eq", "ne", "gt", "gte", "lt", "lte", "approx", "between", "in", "not_in", "contains", "not_contains",
    "regex", "startswith", "endswith", "exists", "not_exists", "truthy", "falsy", "len_eq", "len_gte",
    "len_lte", "type",
)
ALIASES = {
    "==": "eq", "=": "eq", "equals": "eq", "!=": "ne", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte",
    "~": "approx", "~=": "approx", "matches": "regex", "at_least": "gte", "at_most": "lte",
}
SYMBOL = {"eq": "==", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "approx": "≈"}


class CompareError(ValueError):
    pass


def normalize_op(op: str) -> str:
    op = ALIASES.get(op, op)
    if op not in OPERATORS:
        raise CompareError(f"unknown operator {op!r}; expected one of {', '.join(OPERATORS)}")
    return op


def to_number(value: Any) -> float | None:
    """Best-effort finite numeric conversion (accepts '1,234.5', '42%', ' 3 ')."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    if isinstance(value, str):
        s = value.strip().replace(",", "")
        if s.endswith("%"):
            s = s[:-1].strip()
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        if isinstance(a, str):
            return a.strip().lower() == str(b).lower()
        if isinstance(b, str):
            return b.strip().lower() == str(a).lower()
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    na, nb = to_number(a), to_number(b)
    if na is not None and nb is not None and (isinstance(a, (int, float)) or isinstance(b, (int, float))):
        return na == nb
    return a == b


def approx_equal(a: Any, b: Any, abs_tol: float | None = None, rel_tol: float | None = None) -> bool:
    na, nb = to_number(a), to_number(b)
    if na is None or nb is None:
        return False
    if abs_tol is None and rel_tol is None:
        rel_tol = 1e-9
        abs_tol = 1e-12
    rt = float(rel_tol or 0.0)
    at = float(abs_tol or 0.0)
    if rt < 0 or at < 0 or not (math.isfinite(rt) and math.isfinite(at)):
        raise CompareError("tolerances must be finite and non-negative")
    return math.isclose(na, nb, rel_tol=rt, abs_tol=at)


def compare(observed: Any, op: str, expected: Any = None, *, present: bool = True, abs_tol: float | None = None,
            rel_tol: float | None = None, flags: str = "") -> bool:
    """Return whether ``observed <op> expected`` holds. ``present`` is False when the value is missing."""
    op = normalize_op(op)
    if op == "exists":
        return present
    if op == "not_exists":
        return not present
    if not present:
        return False
    if op == "eq":
        return _eq(observed, expected)
    if op == "ne":
        return not _eq(observed, expected)
    if op in ("gt", "gte", "lt", "lte"):
        a, b = to_number(observed), to_number(expected)
        if a is None or b is None:
            return False
        return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
    if op == "approx":
        return approx_equal(observed, expected, abs_tol, rel_tol)
    if op == "between":
        if not isinstance(expected, (list, tuple)) or len(expected) != 2:
            raise CompareError("'between' expects [low, high]")
        a = to_number(observed)
        lo, hi = to_number(expected[0]), to_number(expected[1])
        return a is not None and lo is not None and hi is not None and lo <= a <= hi
    if op in ("in", "not_in"):
        if not isinstance(expected, (list, tuple, set, str)):
            raise CompareError(f"'{op}' expects a list")
        hit = any(_eq(observed, e) for e in expected) if not isinstance(expected, str) else str(observed) in expected
        return hit if op == "in" else not hit
    if op in ("contains", "not_contains"):
        if observed is None:
            hit = False
        elif isinstance(observed, dict):
            hit = expected in observed
        elif isinstance(observed, (list, tuple)):
            hit = any(_eq(o, expected) for o in observed)
        else:
            hit = str(expected) in str(observed)
        return hit if op == "contains" else not hit
    if op == "regex":
        if observed is None:
            return False
        f = re.IGNORECASE if "i" in flags else 0
        if "m" in flags:
            f |= re.MULTILINE
        if "s" in flags:
            f |= re.DOTALL
        try:
            return re.search(str(expected), str(observed), f) is not None
        except re.error as exc:
            raise CompareError(f"invalid regex {expected!r}: {exc}") from None
    if op == "startswith":
        return observed is not None and str(observed).startswith(str(expected))
    if op == "endswith":
        return observed is not None and str(observed).endswith(str(expected))
    if op == "truthy":
        return bool(observed)
    if op == "falsy":
        return not bool(observed)
    if op in ("len_eq", "len_gte", "len_lte"):
        try:
            n = len(observed)
        except TypeError:
            return False
        if isinstance(expected, bool):
            raise CompareError(f"{op!r} expects an integer length, got {expected!r}")
        try:
            e = int(expected)
        except (TypeError, ValueError):
            raise CompareError(f"{op!r} expects an integer length, got {expected!r}") from None
        return {"len_eq": n == e, "len_gte": n >= e, "len_lte": n <= e}[op]
    if op == "type":
        names = {"null": type(None), "bool": bool, "int": int, "float": float, "number": (int, float), "str": str,
                 "string": str, "list": list, "array": list, "dict": dict, "object": dict}
        t = names.get(str(expected))
        if t is None:
            raise CompareError(f"unknown type name {expected!r}")
        if expected in ("int", "float", "number") and isinstance(observed, bool):
            return False
        return isinstance(observed, t)
    raise CompareError(f"unhandled operator {op}")


def describe(op: str, expected: Any, abs_tol: float | None = None, rel_tol: float | None = None) -> str:
    """Human-readable form of an expectation, e.g. ``>= 10`` or ``≈ 3.14 ±0.01``."""
    op = normalize_op(op)
    if op in ("exists", "not_exists", "truthy", "falsy"):
        return op.replace("_", " ")
    sym = SYMBOL.get(op, op.replace("_", " "))
    text = f"{sym} {expected!r}" if isinstance(expected, str) else f"{sym} {expected}"
    if op == "approx":
        if abs_tol is not None:
            text += f" ±{abs_tol}"
        if rel_tol is not None:
            text += f" (rel {rel_tol})"
    return text
