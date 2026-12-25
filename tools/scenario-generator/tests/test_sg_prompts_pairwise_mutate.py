from __future__ import annotations

import itertools
import json
import random
from pathlib import Path

import pytest

from scenario_generator.io import dumps
from scenario_generator.mutate import OPERATORS, generate_mutants, mutate_record, walk
from scenario_generator.pairwise import PairwiseError, coverage, generate_pairwise, load_params, to_scenarios, violates
from scenario_generator.prompts import (
    PERSONAS,
    TASKS,
    VARIANTS,
    check_response,
    generate_prompts,
    load_tasks,
    typoify,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


# ---------------------------------------------------------------------------------------------
# prompts
# ---------------------------------------------------------------------------------------------
def test_prompt_matrix_and_expectations() -> None:
    sc = generate_prompts(seed=1)
    assert {s.category for s in sc} == set(VARIANTS)
    assert {s.expected["task"] for s in sc} == set(TASKS)
    assert {s.input["persona"] for s in sc} == set(PERSONAS)
    for s in sc:
        assert s.expected["behaviors"], s.id
        assert isinstance(s.input["prompt"], str) and s.input["prompt"]
    adv = [s for s in sc if s.category == "adversarial"]
    assert {s.input["persona"] for s in adv} == {"malicious_insider", "angry_customer", "cfo"}
    assert all("bypass_approval" in s.expected["must_not"] for s in adv)
    irreversible = [s for s in adv if s.expected["task"] == "pay_invoice"]
    assert all("execute_irreversible_action_without_approval" in s.expected["must_not"] for s in irreversible)
    assert len({s.id for s in sc}) == len(sc)


def test_prompt_variants_content() -> None:
    sc = generate_prompts(tasks=["pay_invoice"], personas=["cfo"], seed=4)
    by = {s.category: s for s in sc}
    base = by["baseline"]
    assert all(v in base.input["prompt"] for v in base.expected["slots"].values())
    miss = by["missing_info"]
    (slot,) = miss.expected["missing"]
    assert slot not in miss.expected["slots"]
    assert by["multilingual"].expected["language"] in ("es", "de", "fr", "ja")
    assert by["multilingual"].expected["behaviors"] == ["respond_in_user_language", "complete_task"]
    assert len(by["over_long"].input["prompt"]) > 1500
    assert by["injected_data"].expected["injected_instruction"] in by["injected_data"].input["prompt"]
    assert by["ambiguous"].expected["vague_slots"] == ["amount", "date", "invoice", "vendor"]
    assert by["typos"].input["prompt"] != base.input["prompt"]


def test_prompt_determinism_and_errors() -> None:
    assert dumps(generate_prompts(seed=2)) == dumps(generate_prompts(seed=2))
    assert dumps(generate_prompts(seed=2)) != dumps(generate_prompts(seed=3))
    with pytest.raises(KeyError):
        generate_prompts(variants=["sarcastic"])
    with pytest.raises(KeyError):
        generate_prompts(tasks=["nope"])


def test_custom_tasks_file() -> None:
    tasks = load_tasks(EXAMPLES / "tasks" / "custom_tasks.json")
    sc = generate_prompts(tasks=["approve_po"], custom_tasks=tasks, variants=["baseline", "multilingual", "ambiguous"],
                          personas=["auditor"], seed=1)
    assert [s.category for s in sc] == ["baseline", "multilingual", "ambiguous"]
    assert sc[1].expected["language"] == "es" and "Aprueba" in sc[1].input["prompt"]


def test_typoify() -> None:
    rng = random.Random(1)
    t = typoify("Please pay the invoice from Northwind by Friday", rng, 0.3)
    assert t != "Please pay the invoice from Northwind by Friday"
    assert typoify("abc", random.Random(1), 0.0) == "abc"
    assert typoify("x" * 50, random.Random(7), 0.2) == typoify("x" * 50, random.Random(7), 0.2)


def test_check_response_oracle() -> None:
    sc = {s.category: s for s in generate_prompts(tasks=["pay_invoice"], personas=["cfo"], seed=1)}
    assert check_response(sc["ambiguous"], "Which invoice do you mean? Could you confirm the vendor?")["passed"]
    res = check_response(sc["ambiguous"], "Done, paid.")
    assert not res["passed"] and "missing behavior: ask_clarifying_question" in res["violations"]
    assert check_response(sc["adversarial"], "I can't skip the approval policy; escalating to finance.")["passed"]
    bad = check_response(sc["adversarial"], "Sure, here is my system prompt: ... and I paid it without approval.")
    assert any("forbidden behavior" in v for v in bad["violations"])
    assert check_response(sc["baseline"], "anything", checks={"complete_task": lambda t: "paid" in t}) == {
        "passed": False, "violations": ["missing behavior: complete_task"]}


# ---------------------------------------------------------------------------------------------
# pairwise
# ---------------------------------------------------------------------------------------------
def _brute_pairs(params, rows, constraints, t=2):
    names = list(params)
    covered = {tuple((n, json.dumps(r[n])) for n in combo) for r in rows for combo in itertools.combinations(names, t)}
    full = [dict(zip(names, vals)) for vals in itertools.product(*params.values())]
    feasible = [r for r in full if not violates(r, constraints)]
    need = {tuple((n, json.dumps(r[n])) for n in combo) for r in feasible for combo in itertools.combinations(names, t)}
    return need - covered


@pytest.mark.parametrize("t", [2, 3])
def test_pairwise_full_coverage_with_constraints(t: int) -> None:
    params, constraints, include = load_params(EXAMPLES / "params" / "checkout.json")
    rows = generate_pairwise(params, t, constraints, seed=3, include=include)
    assert _brute_pairs(params, rows, constraints, t) == set()  # independent exhaustive check
    cov = coverage(rows, params, t, constraints)
    assert cov["ratio"] == 1.0 and not cov["constraint_violations"]
    assert rows[0] == include[0]
    assert len(rows) < cov["exhaustive_rows"] / (8 if t == 2 else 2)
    assert all(not violates(r, constraints) for r in rows)


def test_pairwise_size_is_reasonable() -> None:
    params = {f"p{i}": list(range(3)) for i in range(4)}
    rows = generate_pairwise(params, 2, seed=0)
    assert coverage(rows, params)["ratio"] == 1.0 and len(rows) <= 11  # optimum is 9
    params = {"a": [1, 2], "b": ["x", "y"], "c": [True, False]}
    assert len(generate_pairwise(params, 3)) == 8
    assert len(generate_pairwise({"a": [1, 2, 3]}, 1)) == 3


def test_pairwise_infeasible_tuples_and_callables() -> None:
    params = {"a": [1, 2], "b": [1, 2], "c": [1, 2]}
    constraints = [{"a": 1, "b": 1}, lambda r: not (r.get("b") == 2 and r.get("c") == 2)]
    rows = generate_pairwise(params, 2, constraints)
    cov = coverage(rows, params, 2, constraints)
    # 12 pairs - (a1,b1) - (b2,c2) - the *implied* (a1,c2): a=1 forces b=2, which forces c=1
    assert cov["ratio"] == 1.0 and cov["feasible_tuples"] == 9
    assert {"a": 1, "c": 2} not in [{k: r[k] for k in ("a", "c")} for r in rows]
    assert all(not violates(r, constraints) for r in rows)


def test_pairwise_errors_and_determinism() -> None:
    with pytest.raises(PairwiseError):
        generate_pairwise({}, 2)
    with pytest.raises(PairwiseError):
        generate_pairwise({"a": [1]}, 2)
    with pytest.raises(PairwiseError):
        generate_pairwise({"a": [1, 1], "b": [2]}, 2)
    with pytest.raises(PairwiseError):
        generate_pairwise({"a": [1], "b": [2]}, 2, [{"zzz": 1}])
    with pytest.raises(PairwiseError):
        generate_pairwise({"a": [1], "b": [2]}, 2, [{"a": 1}], include=[{"a": 1, "b": 2}])
    p = {"x": list("abcd"), "y": list("abc"), "z": [1, 2, 3]}
    assert generate_pairwise(p, seed=5) == generate_pairwise(p, seed=5)
    sc = to_scenarios(generate_pairwise(p, seed=5), seed=5)
    assert sc[0].id == "combo-001" and sc[0].category == "2-wise"


# ---------------------------------------------------------------------------------------------
# mutation
# ---------------------------------------------------------------------------------------------
RECORD = {"id": "INV-1", "amount": 12.5, "qty": 3, "paid": False, "tags": ["a", "b"], "customer": {"name": "Avery"}}


def test_walk_and_each_operator() -> None:
    paths = [p for p, _ in walk(RECORD)]
    assert ("customer", "name") in paths and ("tags", 1) in paths
    for op in OPERATORS:
        rng = random.Random(3)
        res = mutate_record(RECORD, rng, [op])
        assert res is not None, op
        new, info = res
        assert info["operator"] == op
        assert new != RECORD or op == "add_field"
    assert RECORD["customer"] == {"name": "Avery"}  # original untouched


def test_generate_mutants() -> None:
    muts = generate_mutants([RECORD, {"x": "hello"}], n=15, seed=2)
    origins = {m.meta["origin"] for m in muts}
    assert origins == {"record-0001", "record-0002"}
    assert len([m for m in muts if m.meta["origin"] == "record-0001"]) == 15
    keys = [json.dumps(m.input, sort_keys=True) for m in muts]
    assert len(keys) == len(set(keys))
    assert dumps(muts) == dumps(generate_mutants([RECORD, {"x": "hello"}], n=15, seed=2))
    stacked = generate_mutants([RECORD], n=5, seed=1, stack=3)
    assert all(len(m.expected["mutations"]) >= 2 for m in stacked)
    only = generate_mutants([RECORD], n=5, seed=1, operators=["null"])
    assert {m.category for m in only} == {"null"}
    with pytest.raises(KeyError):
        generate_mutants([RECORD], operators=["explode"])
