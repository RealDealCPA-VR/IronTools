from __future__ import annotations

import pytest

from objective_verifier.compare import CompareError, compare, describe, normalize_op, to_number
from objective_verifier.jsonpath import JsonPathError, find, first, is_multi, tokenize


@pytest.mark.parametrize(
    "observed, op, expected, result",
    [
        (5, "eq", 5.0, True),
        ("5", "eq", 5, True),
        ("abc", "eq", "abc", True),
        (False, "eq", False, True),
        ("false", "eq", False, True),
        (0, "eq", False, False),
        (3, "ne", 4, True),
        (10, "gte", 10, True),
        ("1,234.5", "gt", 1000, True),
        (9, "lt", "10", True),
        ("x", "gt", 1, False),
        (3.14159, "approx", 3.14, False),
        (2, "between", [1, 3], True),
        (4, "between", [1, 3], False),
        ("EUR", "in", ["EUR", "USD"], True),
        (1, "not_in", [2, 3], True),
        ([1, 2], "contains", 2, True),
        ({"a": 1}, "contains", "a", True),
        ("hello world", "contains", "world", True),
        ("hello", "not_contains", "x", True),
        ("v1.2.3", "regex", r"^v\d+\.\d+", True),
        ("ABC", "regex", "abc", False),
        ("report.csv", "endswith", ".csv", True),
        ("report.csv", "startswith", "rep", True),
        ([], "falsy", None, True),
        ("x", "truthy", None, True),
        ([1, 2, 3], "len_eq", 3, True),
        ("abcd", "len_gte", 5, False),
        (5, "len_eq", 1, False),
        (3, "type", "int", True),
        (True, "type", "number", False),
        ({}, "type", "object", True),
    ],
)
def test_compare(observed, op, expected, result) -> None:
    assert compare(observed, op, expected) is result


def test_compare_presence_and_tolerance() -> None:
    assert compare(None, "exists", present=True)
    assert not compare(None, "exists", present=False)
    assert compare(None, "not_exists", present=False)
    assert not compare(1, "eq", 1, present=False)
    assert compare(3.14159, "approx", 3.14, abs_tol=0.01)
    assert compare(100, "approx", 101, rel_tol=0.02)
    assert not compare(100, "approx", 103, rel_tol=0.02)
    assert compare("ABC", "regex", "abc", flags="i")


def test_aliases_and_errors() -> None:
    assert normalize_op(">=") == "gte" and normalize_op("at_least") == "gte" and normalize_op("~") == "approx"
    with pytest.raises(CompareError):
        normalize_op("roughly")
    with pytest.raises(CompareError):
        compare(1, "between", 3)
    with pytest.raises(CompareError):
        compare(1, "type", "widget")
    assert to_number("42%") == 42.0 and to_number(True) is None and to_number("x") is None


def test_describe() -> None:
    assert describe("gte", 10) == ">= 10"
    assert describe("approx", 3.1, abs_tol=0.1) == "≈ 3.1 ±0.1"
    assert describe("eq", "ok") == "== 'ok'"
    assert describe("exists", None) == "exists"


DOC = {
    "status": "ok",
    "items": [{"name": "a", "price": 1.5, "tags": ["x"]}, {"name": "b", "price": 2.5, "tags": []}],
    "meta": {"owner": {"name": "ops"}, "weird key": 7},
}


def test_jsonpath_basics() -> None:
    assert find(DOC, "$.status") == ["ok"]
    assert find(DOC, "status") == ["ok"]
    assert find(DOC, "$.items[1].name") == ["b"]
    assert find(DOC, "$.items[-1].price") == [2.5]
    assert find(DOC, "$.items[*].price") == [1.5, 2.5]
    assert find(DOC, "$.items.*.name") == ["a", "b"]
    assert find(DOC, "$..name") == ["a", "b", "ops"]
    assert find(DOC, "$.meta['weird key']") == [7]
    assert find(DOC, '$["status"]') == ["ok"]
    assert find(DOC, "$.items.length()") == [2]
    assert find(DOC, "$.items[0].tags.length()") == [1]
    assert find(DOC, "$.missing.x") == []
    assert find(DOC, "$.items[9]") == []
    assert find(DOC, "$") == [DOC]


def test_jsonpath_helpers_and_errors() -> None:
    assert first(DOC, "$.status") == (True, "ok")
    assert first(DOC, "$.nope") == (False, None)
    assert is_multi("$.items[*].x") and is_multi("$..x") and not is_multi("$.a.b[0]")
    assert tokenize("$.a[0]['b']") == [("key", "a"), ("index", 0), ("key", "b")]
    with pytest.raises(JsonPathError):
        tokenize("$.a[?(@.x)]")
