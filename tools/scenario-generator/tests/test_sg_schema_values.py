from __future__ import annotations

import json
import random
import re
from pathlib import Path

import pytest

from scenario_generator.io import dumps, flatten, read_records, read_scenarios, write
from scenario_generator.schema import (
    SchemaError,
    check_format,
    iter_fields,
    load_schema,
    resolve,
    schema_types,
    string_from_pattern,
    validate,
)
from scenario_generator.synth import Scenario, money, rng_for
from scenario_generator.values import ValueGenerator, generate_valid, int_range

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
INVOICE = EXAMPLES / "schemas" / "invoice.schema.json"
SIGNUP = EXAMPLES / "schemas" / "signup.schema.json"


def test_rng_streams_are_stable_and_independent() -> None:
    a = [rng_for(1, "x").random() for _ in range(2)]
    assert a[0] == a[1]
    assert rng_for(1, "x").random() != rng_for(1, "y").random()
    assert rng_for("seed", 3).random() == rng_for("seed", 3).random()
    assert money(2.675) == 2.68 and money("1.005") == 1.01


@pytest.mark.parametrize("value, fmt, ok", [
    ("2024-02-29", "date", True), ("2023-02-29", "date", False), ("2024-13-01", "date", False),
    ("24/12/2024", "date", False), ("9999-12-31", "date", True), ("10000-01-01", "date", False),
    ("2024-06-15T12:00:00Z", "date-time", True), ("2024-06-15T12:00:00+05:45", "date-time", True),
    ("2024-06-15T12:00:00", "date-time", False), ("2024-06-30T23:59:60Z", "date-time", False),
    ("2024-01-01T24:00:00Z", "date-time", False), ("12:30:00", "time", True), ("25:00:00", "time", False),
    ("a.b@example.com", "email", True), ("a@b", "email", False), ("a..b@example.com", "email", False),
    ("123e4567-e89b-42d3-a456-426614174000", "uuid", True), ("1234", "uuid", False),
    ("https://example.com/x", "uri", True), ("example.com", "uri", False),
    ("192.0.2.1", "ipv4", True), ("256.1.1.1", "ipv4", False),
    ("EUR", "currency", True), ("EURO", "currency", False), (12.34, "currency", True), (12.345, "currency", False),
    (5, "date", True),  # formats do not constrain non-strings
])
def test_formats(value, fmt, ok) -> None:
    assert check_format(value, fmt) is ok


def test_validator_keywords() -> None:
    s = {"type": "object", "required": ["a"], "additionalProperties": False,
         "properties": {"a": {"type": "integer", "minimum": 1, "exclusiveMaximum": 10, "multipleOf": 3},
                        "b": {"type": ["string", "null"], "minLength": 2, "pattern": "^x"},
                        "c": {"type": "array", "items": {"enum": [1, 2]}, "uniqueItems": True, "maxItems": 2},
                        "d": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                        "e": {"oneOf": [{"type": "integer"}, {"type": "number", "minimum": 0}]},
                        "f": {"const": True}, "g": {"not": {"type": "null"}}}}
    assert validate({"a": 3, "b": None, "c": [1, 2], "d": 5, "f": True}, s) == []
    errs = validate({"a": 11, "b": "y", "c": [1, 1, 3], "d": [], "e": 5, "f": 1, "g": None, "z": 0}, s)
    text = " | ".join(errs)
    for frag in ("maximum", "multiple of 3", "minLength", "pattern", "duplicate items", "not in enum", "anyOf",
                 "oneOf", "const", "'not'", "additional property 'z'"):
        assert frag in text, frag
    assert validate({}, s) == ["$: missing required property 'a'"]
    assert validate(True, {"type": "integer"})  # booleans are not numbers
    assert validate(2.0, {"type": "integer"}) == []
    assert validate(0, {"minimum": 0, "exclusiveMinimum": True})  # draft-4 form


def test_refs_allof_and_types() -> None:
    root = {"$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"type": "string"}},
            "allOf": [{"properties": {"x": {"$ref": "#/$defs/a"}}, "required": ["x"]}, {"properties": {"y": {"type": "integer"}}}]}
    assert resolve({"$ref": "#/$defs/a"}, root) == {"type": "string"}
    assert validate({"x": 1}, root) == ["$.x: expected string, got integer"]
    assert validate({}, root) == ["$: missing required property 'x'"]
    with pytest.raises(SchemaError):
        resolve({"$ref": "other.json#/x"}, root)
    with pytest.raises(SchemaError):
        resolve({"$ref": "#/nope"}, root)
    assert schema_types({"properties": {}}) == ["object"]
    assert schema_types({"enum": [1, "a"]}) == ["integer", "string"]
    assert schema_types({"type": "string", "nullable": True}) == ["string", "null"]


def test_load_schema_errors(tmp_path: Path) -> None:
    with pytest.raises(SchemaError):
        load_schema(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(SchemaError):
        load_schema(bad)
    bad.write_text("[1]", encoding="utf-8")
    with pytest.raises(SchemaError):
        load_schema(bad)


@pytest.mark.parametrize("pattern", [
    r"^INV-[0-9]{5}$", r"^[A-Z]{3}-\d{2}$", r"^[a-z]+@[a-z]+\.(com|org)$", r"^(?:ab|cd)+x?$", r"^[^0-9\s]{4,6}$",
    r"^\w{2}\s\w{2}$", r"^[A-F0-9]{8}(-[A-F0-9]{4}){3}$", r"colou?r", r"^(?P<y>\d{4})-(?P<m>0[1-9]|1[0-2])$", r"^[a\-z]+$",
])
def test_pattern_generation(pattern: str) -> None:
    rng = random.Random(4)
    for _ in range(20):
        s = string_from_pattern(pattern, rng)
        assert re.search(pattern, s), (pattern, s)


def test_pattern_generation_respects_lengths_and_rejects_unsupported() -> None:
    s = string_from_pattern(r"^[a-z]+$", random.Random(1), min_len=12, max_len=14)
    assert 12 <= len(s) <= 14
    with pytest.raises(SchemaError):
        string_from_pattern(r"^(a)\1$", random.Random(1))
    with pytest.raises(SchemaError):
        string_from_pattern(r"^(?=a)a$", random.Random(1))


def test_int_range() -> None:
    assert int_range({"minimum": 1, "maximum": 5}) == (1, 5)
    assert int_range({"exclusiveMinimum": 1, "exclusiveMaximum": 5}) == (2, 4)
    assert int_range({"minimum": 1.5}) == (2, 1002)
    assert int_range({"maximum": -5}) == (-1005, -5)
    assert int_range({}) == (0, 1000)


@pytest.mark.parametrize("schema_path", [INVOICE, SIGNUP])
def test_generated_records_are_valid_and_deterministic(schema_path: Path) -> None:
    schema = load_schema(schema_path)
    recs = ValueGenerator(schema, seed=11).records(25)
    for r in recs:
        assert validate(r, schema) == [], r
    assert recs == ValueGenerator(schema, seed=11).records(25)
    assert recs != ValueGenerator(schema, seed=12).records(25)


def test_value_generator_realism_and_constraints() -> None:
    schema = {"type": "object", "required": ["email", "name", "amount", "n", "tags", "when"],
              "properties": {"email": {"type": "string"}, "name": {"type": "string"},
                             "amount": {"type": "number", "minimum": 0, "maximum": 50},
                             "n": {"type": "integer", "minimum": 10, "maximum": 100, "multipleOf": 7},
                             "tags": {"type": "array", "items": {"enum": ["a", "b", "c"]}, "minItems": 3, "uniqueItems": True},
                             "when": {"type": "string", "format": "date-time"}}}
    for r in ValueGenerator(schema, seed=3).records(10):
        assert "@" in r["email"] and r["email"].split("@")[1] in ("example.com", "example.org", "mail.test")
        assert " " in r["name"]
        assert round(r["amount"], 2) == r["amount"]
        assert r["n"] % 7 == 0 and 10 <= r["n"] <= 100
        assert sorted(r["tags"]) == ["a", "b", "c"]
        assert r["when"].endswith("Z")


def test_impossible_schema_raises() -> None:
    with pytest.raises(SchemaError):
        ValueGenerator({"type": "integer", "minimum": 5, "maximum": 1}).record()


def test_generate_valid_scenarios() -> None:
    sc = generate_valid(INVOICE, 3, seed=1)
    assert [s.id for s in sc] == ["valid-001", "valid-002", "valid-003"]
    assert all(s.expected == {"valid": True} for s in sc)


def test_iter_fields_walks_nested_and_arrays() -> None:
    paths = {(p, req) for p, _, req in iter_fields(load_schema(INVOICE))}
    assert (("customer", "name"), True) in paths
    assert (("lines", 0, "sku"), True) in paths
    assert (("notes",), False) in paths


def test_io_roundtrip(tmp_path: Path) -> None:
    items = [Scenario("a", "edge", "unicode", {"x": "é😀", "n": [1, {"y": None}]}, {"valid": True}),
             Scenario("b", "edge", "null", {"x": None, "n": []}, {"valid": False})]
    for fmt in ("jsonl", "json"):
        p = tmp_path / f"s.{fmt}"
        write(items, p)
        back = read_scenarios(p)
        assert [s.to_dict() for s in back] == [s.to_dict() for s in items]
    p = tmp_path / "s.csv"
    write(items, p)
    rows = read_records(p)
    assert rows[0]["input.x"] == "é😀" and rows[0]["input.n.1.y"] == "" and rows[1]["input.n"] == "[]"
    assert rows[0]["expected.valid"] == "true"
    assert flatten({"a": {"b": [1, 2]}}) == {"a.b.0": 1, "a.b.1": 2}
    with pytest.raises(ValueError):
        dumps(items, "xml")
    raw = tmp_path / "raw.jsonl"
    raw.write_text('{"a": 1}\n\n{"a": 2}\n', encoding="utf-8")
    assert [s.input for s in read_scenarios(raw)] == [{"a": 1}, {"a": 2}]
    raw.write_text('{"a": 1}\n{oops\n', encoding="utf-8")
    with pytest.raises(ValueError):
        read_records(raw)
    assert json.loads(dumps(items, "json"))[1]["id"] == "b"
