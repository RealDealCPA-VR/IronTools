from __future__ import annotations

import json

import pytest

from workflow_distiller.templates import cluster, induce, json_spans, tokenize
from workflow_distiller.trace import LLMExample


def ex(run, prompt, response="r", model="m", site=None):
    return LLMExample(run_id=run, seq=1, model=model, prompt=prompt, response=response, call_site=site)


def test_tokenize_keeps_numbers_whole():
    assert tokenize("total 1,234.50 USD") == ["total", " ", "1,234.50", " ", "USD"]


def test_induce_finds_slots_and_names():
    t = induce(["Order total: 150.00 USD, refund 25%. Reply.", "Order total: 80.00 USD, refund 10%. Reply.",
                "Order total: 1,200.00 USD, refund 5%. Reply."])
    assert t.slots == ["total", "refund"]
    assert t.match("Order total: 9.99 USD, refund 50%. Reply.") == {"total": "9.99", "refund": "50"}
    assert t.match("Something else entirely") is None
    assert t.display() == "Order total: {total} USD, refund {refund}%. Reply."


def test_induce_single_prompt_is_all_literal():
    t = induce(["Say hi."])
    assert t.slots == [] and t.match("Say hi.") == {} and t.match("Say hi!") is None


def test_repeated_year_is_absorbed_into_date_slot():
    t = induce(["Convert March 5, 2026 to ISO.", "Convert April 14, 2026 to ISO.", "Convert June 3, 2026 to ISO."])
    assert t.slots == ["convert"]
    assert t.match("Convert May 1, 2027 to ISO.") == {"convert": "May 1, 2027"}


def test_embedded_json_becomes_one_slot():
    docs = [{"id": "A-1", "n": 1, "tags": ["x"]}, {"id": "B-22", "n": 13, "tags": []}]
    t = induce([f"Project this record:\n{json.dumps(d)}" for d in docs])
    assert len(t.slots) == 1
    assert json.loads(t.match("Project this record:\n" + json.dumps({"z": 1}))[t.slots[0]]) == {"z": 1}
    assert json_spans('a {"x": [1, 2]} b [3] c []') == [(2, 15), (18, 21)]


def test_slot_at_start_and_end():
    t = induce(["alpha is the word", "beta gamma is the word"])
    assert t.match("delta is the word") is not None
    t2 = induce(["Echo: one", "Echo: two three"])
    assert t2.match("Echo: x y z") == {t2.slots[0]: "x y z"}


def test_cluster_separates_sites_that_quote_the_same_data():
    msgs = ["my router is broken since Monday morning, help", "the camera app crashes whenever I open it today",
            "please cancel my subscription before it renews next week"]
    examples = []
    for i, m in enumerate(msgs):
        examples.append(ex(f"r{i}", f"Extract the product mentioned in this message. Reply with one word.\n\n{m}"))
        examples.append(ex(f"r{i}", f"Write a warm, helpful reply to this customer message.\n\n{m}"))
    sites = cluster(examples)
    assert len(sites) == 2
    assert all(len(s.examples) == 3 for s in sites)
    assert {s.name for s in sites} == {"extract_product_mentioned_message", "write_warm_helpful_customer"}


def test_cluster_short_prompts_with_repeating_data():
    skus = ["rt-200-blk", "cm-x1-wht", "sp-mini-red", "rt-300-gry", "cm-x2-blk", "sp-max-blu", "cm-x2-wht"]
    sites = cluster([ex(f"r{i}", f"Normalise this SKU to upper case: {s}") for i, s in enumerate(skus)])
    assert len(sites) == 1


def test_cluster_respects_model_and_explicit_site():
    a = [ex("r1", "Translate to French: hello there", model="a"), ex("r2", "Translate to French: good night", model="b")]
    assert len(cluster(a)) == 2
    b = [ex("r1", "Q one", site="alpha"), ex("r2", "Something unrelated", site="alpha"), ex("r3", "Q one", site="beta")]
    sites = cluster(b)
    assert [s.name for s in sites] == ["alpha", "beta"]
    assert len(sites[0].examples) == 2


def test_cluster_single_run_falls_back_to_similarity():
    items = ["apples", "pears and plums", "kiwi"]
    sites = cluster([ex("only", f"Sort these fruits alphabetically please: {x}") for x in items]
                    + [ex("only", "Tell me a story about a dragon who loves tea")])
    assert sorted(len(s.examples) for s in sites) == [1, 3]


def test_cluster_assigns_slots_to_examples():
    sites = cluster([ex("r1", "Upper-case this: abc"), ex("r2", "Upper-case this: xyz")])
    assert [e.slots for e in sites[0].examples] == [{"case": "abc"}, {"case": "xyz"}]


def test_induce_empty_raises_and_display_small_width():
    with pytest.raises(ValueError):
        induce([])
    t = induce(["Hello world"])
    assert t.display(width=2) == "He"
    assert t.display(width=5) == "He..."
