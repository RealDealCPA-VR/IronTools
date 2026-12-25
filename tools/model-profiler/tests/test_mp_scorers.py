from __future__ import annotations

import json
import sys
import textwrap

import pytest

from model_profiler.scorers import (
    ScoreContext,
    check_constraint,
    extract_answer_number,
    extract_json,
    normalize,
    score,
    validate_schema,
    values_match,
)


def test_exact_and_normalized():
    assert score("Paris", "Paris", {"type": "exact"}).passed
    assert not score("paris.", "Paris", {"type": "exact"}).passed
    assert score("  paris. ", "Paris", {"type": "normalized_exact"}).passed
    assert normalize("Hello,   World!") == "hello world"


def test_normalized_with_choices_picks_label():
    spec = {"type": "normalized_exact", "choices": ["positive", "negative", "neutral"]}
    assert score("The sentiment is clearly Negative.", "negative", spec).passed
    assert not score("positive", "negative", spec).passed
    r = score("I cannot tell", "negative", spec)
    assert not r.passed and "none" in r.detail
    # underscores in labels normalise consistently
    spec2 = {"type": "normalized_exact", "choices": ["bug", "feature_request"]}
    assert score("feature_request", "feature_request", spec2).passed
    assert score("Label: feature request", "feature_request", spec2).passed


def test_regex_scorer():
    assert score("Order #12345 shipped", None, {"type": "regex", "pattern": r"#\d{5}"}).passed
    assert not score("no order", None, {"type": "regex", "pattern": r"#\d{5}"}).passed
    spec = {"type": "regex", "pattern": r"city:\s*(\w+)", "flags": "i", "match_reference": True}
    assert score("CITY: Lisbon", "lisbon", spec).passed
    assert not score("CITY: Porto", "lisbon", spec).passed


@pytest.mark.parametrize("text,expected", [
    ("42", 42.0),
    ("The answer is 1,250.", 1250.0),
    ("First 3 then 4.\nAnswer: 7", 7.0),
    ("x = 12", 12.0),
    ("Total: $1,999.50", 1999.5),
    ("\\boxed{17}", 17.0),
    ("<think>maybe 3</think> 5", 5.0),
    ("-3.5 degrees", -3.5),
    ("nothing here", None),
])
def test_extract_answer_number(text, expected):
    assert extract_answer_number(text) == expected


def test_numeric_tolerances():
    assert score("3.1416", "3.14159", {"type": "numeric", "tolerance": 0.001}).passed
    assert not score("3.2", "3.14159", {"type": "numeric", "tolerance": 0.001}).passed
    assert score("1010", "1000", {"type": "numeric", "rel_tolerance": 0.02}).passed
    assert not score("no idea", "5", {"type": "numeric"}).passed
    # reference given as prose falls back to extraction
    assert score("Answer: 9", "So the result is 9", {"type": "numeric"}).passed


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Sure!\n```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('Here you go: {"a": [1, 2]} hope it helps') == {"a": [1, 2]}
    assert extract_json("prefix [1, 2, 3]") == [1, 2, 3]
    with pytest.raises(ValueError):
        extract_json("no json at all {broken")


def test_validate_schema():
    schema = {"type": "object", "required": ["name", "age"], "additionalProperties": False,
              "properties": {"name": {"type": "string", "minLength": 2}, "age": {"type": "integer", "minimum": 0},
                             "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
                             "unit": {"enum": ["c", "f"]}}}
    assert validate_schema({"name": "Al", "age": 3}, schema) == []
    assert validate_schema({"name": "Al", "age": 3.0}, schema) == []  # integral floats are integers
    errs = validate_schema({"name": "A", "age": -1, "tags": ["x", 1, "y"], "unit": "k", "extra": 1}, schema)
    joined = " ".join(errs)
    for needle in ("shorter", "minimum", "more than 2", "expected string", "not in", "unexpected property"):
        assert needle in joined
    assert validate_schema({"age": True}, {"type": "object", "properties": {"age": {"type": "integer"}}})
    assert "missing required" in validate_schema({}, schema)[0]
    assert validate_schema("x", {"type": ["string", "null"]}) == []
    assert validate_schema("ab", {"type": "string", "pattern": "^a"}) == []


def test_values_match():
    assert values_match("  New York ", "new york")
    assert values_match(5.0000001, 5)
    assert values_match("5", 5)
    assert not values_match("five", 5)
    assert values_match({"a": "X", "b": [1, 2]}, {"a": "x", "b": [1, 2]})
    assert not values_match([1], [1, 2])
    assert values_match(True, True) and not values_match(1, True)


def test_json_scorer_partial_credit():
    spec = {"type": "json", "schema": {"type": "object", "required": ["a"]}, "fields": {"a": 1, "b": "x"}}
    full = score('{"a": 1, "b": "X"}', None, spec)
    assert full.passed and full.score == 1.0
    half = score('{"a": 1, "b": "y"}', None, spec)
    assert not half.passed and half.score == 0.5 and "missed=['b']" in half.detail
    bad = score('{"b": "x"}', None, spec)
    assert bad.score == 0.0 and "schema" in bad.detail
    assert not score("not json", None, spec).passed
    assert score('{"a": 1}', '{"a": 1}', {"type": "json"}).passed  # fields from reference
    assert score("[1, 2]", [1, 2], {"type": "json", "strict": True}).passed


def test_contains_scorers():
    spec = {"type": "contains_all", "keywords": ["Lisbon", "42", "rain|showers"]}
    assert score("In Lisbon 42 mm of showers fell", None, spec).passed
    r = score("In Lisbon it was sunny", None, spec)
    assert not r.passed and abs(r.score - 1 / 3) < 1e-9
    long = score("Lisbon 42 rain " + "word " * 50, None, {**spec, "max_words": 10})
    assert not long.passed and "longer" in long.detail
    assert score("partial Lisbon 42", None, {**spec, "threshold": 0.6}).passed
    assert score("I like tea", ["coffee", "tea"], {"type": "contains_any"}).passed
    assert not score("I like water", ["coffee", "tea"], {"type": "contains_any"}).passed


@pytest.mark.parametrize("response,constraint,ok", [
    ("one two three", {"type": "word_count_max", "value": 3}, True),
    ("one two three four", {"type": "word_count_max", "value": 3}, False),
    ("one two", {"type": "word_count_min", "value": 3}, False),
    ("a b c d", {"type": "word_count_between", "value": [2, 5]}, True),
    ("- a\n- b\n* c", {"type": "bullet_count", "value": 3}, True),
    ("1. a\n2) b", {"type": "bullet_count", "value": 2}, True),
    ("Intro\n- a", {"type": "only_bullets"}, False),
    ("x\n\ny\nz", {"type": "line_count", "value": 3}, True),
    ("HELLO THERE 123", {"type": "uppercase"}, True),
    ("Hello", {"type": "uppercase"}, False),
    ("hello there", {"type": "lowercase"}, True),
    ('{"a": 1, "b": 2}', {"type": "json_only", "keys": ["b", "a"]}, True),
    ('Here: {"a": 1}', {"type": "json_only"}, False),
    ("That is all. DONE.", {"type": "ends_with", "value": "done"}, True),
    ("Dear team, hi", {"type": "starts_with", "value": "dear"}, True),
    ("we use python", {"type": "includes", "value": ["python"]}, True),
    ("we use java", {"type": "excludes", "value": "java"}, False),
    ("no commas here", {"type": "no_commas"}, True),
    ("One. Two! Three?", {"type": "sentence_count", "value": 3}, True),
    ("ID-42", {"type": "regex", "value": r"ID-\d+"}, True),
])
def test_constraints(response, constraint, ok):
    assert check_constraint(response, constraint)[0] is ok


def test_constraints_scorer_fraction():
    spec = {"type": "constraints", "constraints": [{"type": "lowercase"}, {"type": "word_count_max", "value": 2}]}
    r = score("hello big world", None, spec)
    assert r.score == 0.5 and not r.passed and "words" in r.detail
    assert not score("x", None, {"type": "constraints"}).passed
    bad = score("x", None, {"type": "constraints", "constraints": [{"type": "nope"}]})
    assert not bad.passed and "scorer error" in bad.detail


def test_code_exec_scorer():
    spec = {"type": "code_exec", "entry": "add", "tests": ["assert add(1, 2) == 3", "assert add(-1, 1) == 0"]}
    good = score("Here:\n```python\ndef add(a, b):\n    return a + b\n```", None, spec)
    assert good.passed and good.score == 1.0
    half = score("```python\ndef add(a, b):\n    return 3\n```", None, spec)
    assert half.score == 0.5 and not half.passed and "first_failure" in half.detail
    missing = score("```python\ndef plus(a, b):\n    return a + b\n```", None, spec)
    assert not missing.passed and "no definition" in missing.detail
    syntax = score("```python\ndef add(a, b) return\n```", None, spec)
    assert not syntax.passed and "SyntaxError" in syntax.detail
    off = score("```python\ndef add(a, b):\n    return a + b\n```", None, spec, ScoreContext(allow_exec=False))
    assert not off.passed and "disabled" in off.detail


def test_code_exec_timeout_and_isolation(tmp_path):
    spec = {"type": "code_exec", "entry": "spin", "tests": ["spin()"], "timeout": 1.5}
    r = score("```python\ndef spin():\n    while True:\n        pass\n```", None, spec)
    assert not r.passed and "timeout" in r.detail
    # generated code runs in its own temp directory, not ours
    spec2 = {"type": "code_exec", "entry": "where", "tests": ["import os; assert 'mp-exec-' in os.getcwd()"]}
    assert score("def where():\n    return 1", None, spec2).passed


def test_custom_scorer(tmp_path):
    mod = tmp_path / "my_scorer_mod.py"
    mod.write_text(textwrap.dedent("""
        def length_ok(response, reference, spec):
            return len(response) <= spec.get("max", 5)
        def frac(response, reference, spec):
            return 0.75
        def triple(response, reference, spec):
            return (1.0, True, "fine")
    """), encoding="utf-8")
    base = {"type": "custom", "path": str(tmp_path)}
    assert score("abc", None, {**base, "function": "my_scorer_mod:length_ok"}).passed
    assert not score("abcdefgh", None, {**base, "function": "my_scorer_mod:length_ok"}).passed
    r = score("x", None, {**base, "function": "my_scorer_mod:frac", "threshold": 0.7})
    assert r.passed and r.score == 0.75
    assert score("x", None, {**base, "function": "my_scorer_mod:triple"}).detail == "fine"
    assert str(tmp_path) not in sys.path
    bad = score("x", None, {"type": "custom", "function": "nomodule_xyz:fn"})
    assert not bad.passed and "scorer error" in bad.detail


def test_unknown_scorer_raises():
    with pytest.raises(ValueError):
        score("x", "x", {"type": "does-not-exist"})
    assert score("x", "x", None).passed
    assert score("x", "x", "exact").passed
