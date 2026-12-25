from __future__ import annotations

import json

import pytest

from model_profiler import CATEGORIES, Item, builtin_suite, builtin_suites, load_jsonl, save_jsonl, score, wrong_answer


def test_every_category_has_a_suite_with_15_plus_items():
    suites = builtin_suites()
    assert {s.name for s in suites} == set(CATEGORIES)
    for s in suites:
        assert len(s) >= 15, s.name
        ids = [i.id for i in s.items]
        assert len(ids) == len(set(ids))
        assert all(i.category == s.name for i in s.items)


def test_generation_is_deterministic_and_seeded():
    a = builtin_suite("math", seed=0)
    b = builtin_suite("math", seed=0)
    c = builtin_suite("math", seed=1)
    assert [i.prompt for i in a.items] == [i.prompt for i in b.items]
    assert [i.prompt for i in a.items] != [i.prompt for i in c.items]


@pytest.mark.parametrize("name", [c for c in CATEGORIES if c != "code"])
def test_references_pass_and_wrong_answers_fail(name):
    for item in builtin_suite(name).items:
        ok = score(item.reference_text(), item.reference, item.scorer)
        assert ok.passed, (item.id, ok.detail)
        bad = score(wrong_answer(item), item.reference, item.scorer)
        assert not bad.passed, (item.id, bad.detail)


def test_code_references_pass_and_stubs_fail():
    for item in builtin_suite("code").items:
        assert score(item.reference_text(), item.reference, item.scorer).passed, item.id
        assert not score(wrong_answer(item), item.reference, item.scorer).passed, item.id


def test_unknown_suite():
    with pytest.raises(KeyError):
        builtin_suite("poetry")


def test_jsonl_roundtrip(tmp_path):
    items = builtin_suite("classification").items[:3]
    path = tmp_path / "s.jsonl"
    assert save_jsonl(items, path) == 3
    suite = load_jsonl(path)
    assert [i.id for i in suite.items] == [i.id for i in items]
    assert suite.items[0].scorer == items[0].scorer
    assert suite.category == "classification"


def test_jsonl_custom_suite_and_errors(tmp_path):
    path = tmp_path / "faq.jsonl"
    path.write_text("# comment\n\n" + json.dumps({"id": "q1", "prompt": "2+2?", "reference": "4", "scorer": "numeric"})
                    + "\n", encoding="utf-8")
    suite = load_jsonl(path)
    assert suite.name == "faq" and suite.items[0].category == "faq"
    assert suite.items[0].scorer == {"type": "numeric"}
    dup = tmp_path / "dup.jsonl"
    dup.write_text('{"id": "a", "prompt": "x"}\n{"id": "a", "prompt": "y"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_jsonl(dup)
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"id": "a", "prompt": \n', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        load_jsonl(broken)
    with pytest.raises(ValueError, match="needs"):
        Item.from_dict({"prompt": "no id"})


def test_wrong_answer_explicit_and_fallback():
    item = Item(id="x", category="c", prompt="p", reference="a", scorer={"type": "exact"}, wrong="b")
    assert wrong_answer(item) == "b"
    item.wrong = None
    assert wrong_answer(item) == "I am not sure."
