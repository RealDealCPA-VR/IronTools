from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from scenario_generator.business import _norm_inv_no, generate as generate_business
from scenario_generator.edge import from_schema, generate_edge_cases
from scenario_generator.io import to_csv
from scenario_generator.mutate import generate_mutants, mutate_record
from scenario_generator.pairwise import PairwiseError, coverage, generate_pairwise, load_params, violates
from scenario_generator.prompts import Task, generate_prompts
from scenario_generator.runner import CommandTarget, split_command
from scenario_generator.schema import SchemaError, merge_all_of, string_from_pattern, validate
from scenario_generator.values import ValueGenerator

TOOL = Path(__file__).resolve().parents[1]


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "scenario_generator", *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=TOOL, env=env, timeout=120, stdin=subprocess.DEVNULL)


def test_schema_allof_unique_items_and_regex_hardening() -> None:
    # allOf keeps stricter bounds and recursively merges shared property schemas
    s = {"allOf": [
        {"type": "object", "properties": {"x": {"type": "integer", "minimum": 0, "maximum": 100}}},
        {"properties": {"x": {"minimum": 10, "maximum": 50}}},
    ]}
    merged = merge_all_of(s, s)
    assert merged["properties"]["x"]["minimum"] == 10 and merged["properties"]["x"]["maximum"] == 50
    assert validate({"x": 5}, s)
    assert validate({"x": 75}, s)
    assert validate({"x": 25}, s) == []

    # uniqueItems treats 1 and 1.0 as equal (consistent with JSON Schema)
    assert validate([1, 1.0], {"type": "array", "uniqueItems": True})
    assert validate([1, True], {"type": "array", "uniqueItems": True}) == []

    # items: false rejects non-empty arrays
    assert validate([], {"type": "array", "items": False}) == []
    assert validate([1], {"type": "array", "items": False})

    # Unclosed character class raises SchemaError
    with pytest.raises(SchemaError):
        string_from_pattern("[abc", random.Random(0))


def test_values_small_range_maxitems_zero_and_object_prop_bounds() -> None:
    # Small float range (< 0.1) succeeds instead of failing due to 2-decimal rounding
    s_small = {"type": "number", "minimum": 0.001, "maximum": 0.009}
    val = ValueGenerator(s_small, seed=1).record()
    assert 0.001 <= val <= 0.009 and validate(val, s_small) == []

    # Exclusive tight float range succeeds
    s_excl = {"type": "number", "exclusiveMinimum": 0.0, "exclusiveMaximum": 0.01}
    val2 = ValueGenerator(s_excl, seed=1).record()
    assert 0.0 < val2 < 0.01 and validate(val2, s_excl) == []

    # maxItems: 0 generates empty array instead of violating maxItems
    s_arr = {"type": "array", "maxItems": 0}
    assert ValueGenerator(s_arr, seed=1).record() == []

    # minProperties and maxProperties respected
    s_obj = {"type": "object", "minProperties": 2, "maxProperties": 2,
             "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}, "c": {"type": "integer"}, "d": {"type": "integer"}}}
    rec = ValueGenerator(s_obj, seed=2).record()
    assert len(rec) == 2 and validate(rec, s_obj) == []


def test_edge_and_business_hardening() -> None:
    # uniqueItems edge case generated even when base array is empty (minItems=0, maxItems=0 not set)
    s = {"type": "object", "required": ["tags"], "properties": {
        "tags": {"type": "array", "items": {"type": "string"}, "uniqueItems": True}
    }}
    cases = generate_edge_cases(s, seed=1, base={"tags": []}, categories=["unique_items"])
    assert any(c.category == "unique_items" and c.expected["valid"] is False for c in cases)

    with pytest.raises(ValueError):
        from_schema(s, valid=-1)

    # _norm_inv_no strips leading zeros AFTER removing INV prefix
    assert _norm_inv_no("INV-020417") == _norm_inv_no("INV-20417")

    # business.generate rejects negative n and handles empty anomalies list cleanly
    with pytest.raises(ValueError):
        generate_business("invoices", n=-1)
    clean_only = generate_business("invoices", n=3, anomalies=[], rate=1.0, seed=1)
    assert all(c.category == "none" for c in clean_only)

    # expense duplicate_expense reports the actual ground_transport merchant even after sorting
    exps = generate_business("expenses", n=5, anomalies=["duplicate_expense"], rate=1.0, seed=2)
    for e in exps:
        gt_merchants = {x["merchant"] for x in e.input["report"]["items"] if x["category"] == "ground_transport"}
        assert e.expected["details"]["duplicated"] in gt_merchants


def test_prompts_pairwise_mutate_and_io_hardening(tmp_path: Path) -> None:
    # Custom task with no slots skips contradictory/missing_info cleanly instead of crashing
    t = Task(name="ping", template="Say hello.", slots={}, vague={"_slots": ""})
    sc = generate_prompts(tasks=["ping"], custom_tasks=[t], personas=["cfo"], seed=0)
    assert "baseline" in {s.category for s in sc}
    assert not ({"ambiguous", "contradictory", "missing_info"} & {s.category for s in sc})
    with pytest.raises(ValueError):
        generate_prompts(per_combo=0)

    # Pairwise constraints distinguish bool vs int (False != 0, True != 1)
    params = {"flag": [False, True, 0, 1], "x": ["a", "b"]}
    constraints = [{"flag": False, "x": "a"}]
    assert not violates({"flag": 0, "x": "a"}, constraints)
    assert violates({"flag": False, "x": "a"}, constraints)
    rows = generate_pairwise(params, strength=2, constraints=constraints, seed=0)
    assert any(type(r["flag"]) is int and r["flag"] == 0 and r["x"] == "a" for r in rows)
    assert not any(type(r["flag"]) is bool and r["flag"] is False and r["x"] == "a" for r in rows)
    with pytest.raises(PairwiseError):
        coverage(rows, params, strength=99)

    bad_params = tmp_path / "bad.json"
    bad_params.write_text('{"parameters": [], "constraints": {}}', encoding="utf-8")
    with pytest.raises(PairwiseError):
        load_params(bad_params)

    # Mutate type_swap never emits NaN or Infinity from strings like "Nan"/"inf"
    for word in ("Nan", "inf", "-Infinity"):
        for seed in range(20):
            res = mutate_record({"name": word}, random.Random(seed), ["type_swap"])
            assert res is not None
            json.dumps(res[0], allow_nan=False)

    with pytest.raises(ValueError):
        generate_mutants([{"a": 1}], n=-1)
    with pytest.raises(ValueError):
        generate_mutants([{"a": 1}], stack=0)

    # Empty CSV dump is empty string, not a stray blank newline
    assert to_csv([]) == ""


def test_command_target_and_cli_hardening(tmp_path: Path) -> None:
    # CommandTarget string splitting preserves {python} and quoted -c expressions on Windows too
    cmd = CommandTarget(f'{{python}} -c "import sys, json; data = json.load(sys.stdin); print(json.dumps({{\'ok\': True, \'x\': data[\'x\']}}))"')
    inv = cmd.invoke({"x": 42})
    assert inv.outcome == "accepted" and inv.output == {"ok": True, "x": 42}
    assert split_command('a "b c" \'d e\'') == ["a", "b c", "d e"]

    # CLI --limit 0 runs 0 scenarios (instead of ignoring falsy 0)
    sc_file = tmp_path / "sc.jsonl"
    sc_file.write_text(
        json.dumps({"id": "s1", "kind": "valid", "category": "valid", "input": {"x": 1}, "expected": {"valid": True}}) + "\n",
        encoding="utf-8",
    )
    r = _cli("run", str(sc_file), "--command", '{python} -c "print(1)"', "--limit", "0", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["total"] == 0
    assert _cli("run", str(sc_file), "--command", '{python} -c "print(1)"', "--limit", "-1").returncode == 2
    assert "irontools-scenario-generator" in _cli("--version").stdout
