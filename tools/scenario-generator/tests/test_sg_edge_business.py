from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from scenario_generator.business import (
    PACKS,
    World,
    _is_adjacent_transposition,
    detect,
    generate,
    get_pack,
    guess_pack,
    reference_detector,
)
from scenario_generator.edge import EDGE_CATEGORIES, from_schema, generate_edge_cases, summarize
from scenario_generator.io import dumps
from scenario_generator.schema import load_schema, validate

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
INVOICE = load_schema(EXAMPLES / "schemas" / "invoice.schema.json")
SIGNUP = load_schema(EXAMPLES / "schemas" / "signup.schema.json")


# ---------------------------------------------------------------------------------------------
# schema edge cases
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("schema", [INVOICE, SIGNUP])
def test_edge_labels_agree_with_validator(schema) -> None:
    cases = generate_edge_cases(schema, seed=5)
    assert cases[0].id == "edge-baseline" and cases[0].expected["valid"] is True
    for c in cases:
        assert c.expected["valid"] == (validate(c.input, schema) == []), c.id
        if not c.expected["valid"]:
            assert c.expected["errors"]
    assert len({c.id for c in cases}) == len(cases)


def test_edge_cases_change_exactly_one_field() -> None:
    cases = generate_edge_cases(INVOICE, seed=5)
    base = cases[0].input
    for c in cases[1:]:
        if c.category in ("duplicate", "additional_property"):
            continue
        diff = [k for k in set(base) | set(c.input)
                if json.dumps(base.get(k, "<absent>")) != json.dumps(c.input.get(k, "<absent>"))]
        assert len(diff) == 1, (c.id, diff)
        assert c.expected["field"].startswith(f"$.{diff[0]}")


def test_boundaries_are_exact() -> None:
    by_id = {c.id: c for c in generate_edge_cases(INVOICE, seed=1, categories=["boundary"]) if c.category == "boundary"}
    lab = {cid: (c.input, c.expected["valid"]) for cid, c in by_id.items()}
    q = {c.description.split(": ")[1]: (c.input["due_in_days"], c.expected["valid"])
         for c in by_id.values() if c.expected["field"] == "$.due_in_days"}
    assert q == {"min-1": (-1, False), "min": (0, True), "max": (120, True), "max+1": (121, False)}
    amt = {c.description.split(": ")[1]: (c.input["amount"], c.expected["valid"])
           for c in by_id.values() if c.expected["field"] == "$.amount"}
    assert amt["min"] == (0.01, True) and amt["min-step"] == (0.0, False) and amt["max+step"] == (1000000.01, False)
    lines = {c.description.split(": ")[1]: (len(c.input["lines"]), c.expected["valid"])
             for c in by_id.values() if c.expected["field"] == "$.lines"}
    assert lines == {"minItems-1 (0)": (0, False), "minItems (1)": (1, True), "maxItems (20)": (20, True),
                     "maxItems+1 (21)": (21, False)}
    name = {c.description.split(": ")[1]: (len(c.input["customer"]["name"]), c.expected["valid"])
            for c in by_id.values() if c.expected["field"] == "$.customer.name"}
    assert name["length minLength-1 (0)"] == (0, False) and name["length maxLength+1 (81)"] == (81, False)
    assert lab


def test_edge_categories_cover_the_spec() -> None:
    cases = generate_edge_cases(SIGNUP, seed=2)
    cats = {c.category for c in cases}
    for required in ("boundary", "empty", "null", "missing", "type_confusion", "unicode", "long_string", "whitespace",
                     "sql_injection", "prompt_injection", "html_injection", "dates", "enum", "format", "pattern",
                     "unique_items", "duplicate", "negative_zero"):
        assert required in cats, required
    inv_cats = {c.category for c in generate_edge_cases(INVOICE, seed=2)}
    assert {"precision", "currency_rounding", "additional_property"} <= inv_cats
    dates = {c.input["birth_date"]: c.expected["valid"] for c in cases if c.category == "dates" and c.expected["field"] == "$.birth_date"}
    assert dates["2024-02-29"] is True and dates["2023-02-29"] is False and dates["9999-12-31"] is True
    dt = {c.input["signed_up_at"]: c for c in cases if c.category == "dates" and c.expected["field"] == "$.signed_up_at"}
    assert "nonexistent local time" in dt["2024-03-10T02:30:00-05:00"].meta["note"]
    assert dt["2024-06-30T23:59:60Z"].expected["valid"] is False
    missing = {c.expected["field"]: c.expected["valid"] for c in cases if c.category == "missing"}
    assert missing["$.email"] is False and missing["$.website"] is True
    unicode = [c for c in cases if c.category == "unicode" and c.expected["field"] == "$.full_name"]
    assert len(unicode) >= 10 and all("handling" in c.expected for c in unicode)
    assert any("\u202e" in c.input["full_name"] for c in unicode)


def test_edge_filters_and_errors() -> None:
    only = generate_edge_cases(INVOICE, seed=1, categories=["null"], fields=["email"])
    assert [c.id for c in only[1:]] == ["edge-null-email-01"]
    with pytest.raises(ValueError):
        generate_edge_cases(INVOICE, categories=["nope"])
    s = summarize(from_schema(INVOICE, valid=2, seed=1, categories=["boundary", "null"]))
    assert s["by_category"]["valid"]["total"] == 2 and "boundary" in s["by_category"]


def test_edge_generation_is_deterministic() -> None:
    a = dumps(from_schema(SIGNUP, valid=3, seed=9))
    assert a == dumps(from_schema(SIGNUP, valid=3, seed=9))
    assert a != dumps(from_schema(SIGNUP, valid=3, seed=10))
    assert set(EDGE_CATEGORIES) >= {c.category for c in from_schema(SIGNUP, valid=0, seed=9)} - {"baseline"}


# ---------------------------------------------------------------------------------------------
# business packs
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("pack", list(PACKS))
def test_every_anomaly_is_detected_exactly(pack: str) -> None:
    p = PACKS[pack]
    for seed in (0, 1, 2):
        cases = generate(pack, n=2 * len(p.anomalies) + 4, seed=seed, rate=1 - 4 / (2 * len(p.anomalies) + 4))
        labels = {c.category for c in cases}
        assert set(p.anomalies) <= labels and "none" in labels
        for c in cases:
            flags = detect(pack, c.input)
            expected = set() if c.category == "none" else {c.category}
            assert set(flags) == expected, (c.id, sorted(flags))
            assert c.expected["is_anomaly"] == (c.category != "none")
            json.dumps(c.to_dict())


def test_business_is_deterministic_and_seeded() -> None:
    a = dumps(generate("bank", n=10, seed=4))
    assert a == dumps(generate("bank", n=10, seed=4))
    assert a != dumps(generate("bank", n=10, seed=5))


def test_invoice_baseline_invariants_independently() -> None:
    world = World.build(3)
    for c in generate("invoices", n=10, seed=3, rate=0):
        inv = c.input["invoice"]
        for ln in inv["lines"]:
            assert abs(ln["qty"] * ln["unit_price"] - ln["amount"]) < 0.006
        assert abs(sum(ln["amount"] for ln in inv["lines"]) - inv["subtotal"]) < 0.006
        assert abs(inv["subtotal"] + inv["tax"] - inv["total"]) < 0.006
        assert inv["vendor_id"] in {v["id"] for v in world.vendors}
        assert inv["tax_id"].startswith("TEST-TIN-")
        assert date.fromisoformat(inv["due_date"]) > date.fromisoformat(inv["invoice_date"])


def test_bank_anomaly_details() -> None:
    cases = generate("bank", n=6, seed=8, anomalies=["transposed_digits", "split_payment", "timing_difference"], rate=1)
    by = {c.category: c for c in cases}
    t = by["transposed_digits"].expected["details"]
    assert t["difference_divisible_by_9"] is True
    assert _is_adjacent_transposition(round(t["book_amount"] * 100), round(t["bank_amount"] * 100))
    sp = by["split_payment"]
    book = next(b for b in sp.input["book_entries"] if b["id"] == sp.expected["details"]["book"])
    parts = [x for x in sp.input["bank_lines"] if x["id"] in sp.expected["details"]["bank"]]
    assert len(parts) >= 2 and round(sum(x["amount"] for x in parts), 2) == book["amount"]
    assert by["timing_difference"].expected["evidence"][0]["days"] > 3
    assert _is_adjacent_transposition(1234, 1324) and not _is_adjacent_transposition(1234, 4231)


def test_pack_lookup_and_errors() -> None:
    assert get_pack("AP").name == "invoices" and get_pack("reconciliation").name == "bank"
    with pytest.raises(KeyError):
        get_pack("hr")
    with pytest.raises(KeyError):
        generate("payroll", anomalies=["duplicate_invoice"])
    with pytest.raises(ValueError):
        generate("payroll", rate=2)
    assert len(generate("orders", n=7, seed=1, rate=0)) == 7


def test_reference_detector_target() -> None:
    for c in generate("expenses", n=12, seed=2):
        out = reference_detector(c.input)
        assert out["pack"] == "expenses"
        assert out["anomalies"] == ([] if c.category == "none" else [c.category])
    assert guess_pack({"order": {}}) == "orders" and guess_pack({"x": 1}) is None
    with pytest.raises(ValueError):
        reference_detector({"x": 1})


def test_world_has_no_real_identifiers() -> None:
    w = World.build(0)
    blob = json.dumps([w.vendors, w.customers, w.employees])
    assert all(v["tax_id"].startswith("TEST-TIN-") and v["bank_account"].startswith("TEST-ACCT-") for v in w.vendors)
    assert all(c["email"].endswith(".example.com") for c in w.customers)
    assert "@gmail" not in blob
