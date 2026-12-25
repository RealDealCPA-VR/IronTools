from __future__ import annotations

import json
from pathlib import Path

import pytest

from context_optimizer import ContextOptimizer
from context_optimizer.evaluate import evaluate, format_table, gold_matches, load_dataset, score_selection
from context_optimizer.model import Chunk, SIGNATURES
from context_optimizer.oracle import ddmin, minimal_sufficient

DATASET = Path(__file__).resolve().parents[1] / "examples" / "tasks.json"


def mk(cid, source, start=0, end=0, defines=(), title="", symbol=""):
    return Chunk(id=cid, source=source, kind="code", text="x", start_line=start, end_line=end,
                 defines=list(defines), title=title, symbol=symbol)


def test_gold_spec_forms():
    c = mk("billing/invoice.py#L45-51", "billing/invoice.py", 45, 51, ["Invoice.total", "total"])
    assert gold_matches("billing/invoice.py#L45-51", c)
    assert gold_matches("billing/invoice.py::Invoice.total", c)
    assert gold_matches("invoice.py::total", c)
    assert not gold_matches("billing/invoice.py::subtotal", c)
    assert gold_matches("billing/invoice.py:50-60", c) and not gold_matches("billing/invoice.py:52-60", c)
    assert gold_matches("billing/invoice.py", c) and not gold_matches("billing/tax.py", c)
    d = mk("docs/README.md#L15-21", "docs/README.md", 15, 21, title="Billing service > Configuration")
    assert gold_matches("docs/README.md#configuration", d)


def test_ddmin_finds_one_minimal_subset():
    items = list(range(20))
    need = {3, 11, 17}
    calls = []

    def judge(sub):
        calls.append(len(sub))
        return need <= set(sub)

    assert sorted(ddmin(items, judge)) == [3, 11, 17]
    with pytest.raises(ValueError):
        ddmin([1, 2], lambda s: False)
    assert ddmin([1, 2, 3], lambda s: True) == []


def test_ddmin_handles_interacting_items():
    # sufficient iff (a and b) or c: minimal answers are {c} or {a, b}
    res = ddmin(["a", "b", "c", "d"], lambda s: ("a" in s and "b" in s) or "c" in s)
    assert res in (["c"], ["a", "b"])


def test_minimal_sufficient_from_selection_or_pool():
    pool = [1, 2, 3, 4, 5, 6]
    judge = lambda s: 2 in s and 5 in s  # noqa: E731
    assert sorted(minimal_sufficient(pool, judge, start=[2, 5, 6])) == [2, 5]
    assert sorted(minimal_sufficient(pool, judge, start=[1])) == [2, 5]
    assert minimal_sufficient(pool, lambda s: 99 in s) is None


def test_score_selection_partial_credit(project_chunks):
    co = ContextOptimizer()
    sel = co.optimize("Fix the bug where the coupon discount is applied after tax in Invoice.total", project_chunks, 900)
    gold = ["billing/invoice.py::Invoice.total", "billing/notify.py::Mailer.send"]
    r = score_selection(sel, gold, "optimizer", "t")
    assert r.recall == pytest.approx(0.5) and r.missed == ["billing/notify.py::Mailer.send"]
    sel.levels["billing/invoice.py#L45-51"] = SIGNATURES
    assert score_selection(sel, gold, "optimizer", "t").recall == pytest.approx(0.25)


def test_example_dataset_optimizer_beats_baselines():
    tasks, base = load_dataset(DATASET)
    assert len(tasks) >= 5 and all(t.gold for t in tasks)
    report = evaluate(ContextOptimizer(), tasks, base, ("optimizer", "bm25", "random", "full"), oracle=True)
    s = report["summary"]
    assert s["optimizer"]["recall"] > s["bm25"]["recall"] > s["random"]["recall"]
    assert s["optimizer"]["recall"] >= 0.85
    assert s["full"]["recall"] == 1.0 and s["full"]["savings"] == 0.0
    assert s["optimizer"]["savings"] > 0.8
    for r in report["results"]:
        if r["strategy"] != "full":
            assert r["tokens"] <= r["budget"]
    assert all(o["chunks"] for o in report["oracle"])
    table = format_table(report, per_task=True)
    assert "| optimizer |" in table and "discount-order" in table and "oracle minimal chunks" in table


def test_evaluation_is_deterministic():
    tasks, base = load_dataset(DATASET)
    a = evaluate(ContextOptimizer(seed=1), tasks[:2], base, ("optimizer", "random"))
    b = evaluate(ContextOptimizer(seed=1), tasks[:2], base, ("optimizer", "random"))
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_dataset_defaults(workdir):
    (workdir / "src").mkdir()
    (workdir / "src" / "m.py").write_text("def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n",
                                         encoding="utf-8")
    (workdir / "d.json").write_text(json.dumps({"sources": ["src"], "budget": 123,
                                                "tasks": [{"task": "rename alpha", "gold": ["m.py::alpha"]}]}), encoding="utf-8")
    tasks, base = load_dataset(workdir / "d.json")
    assert tasks[0].id == "1" and tasks[0].budget == 123 and tasks[0].sources == ["src"]
    rep = evaluate(ContextOptimizer(), tasks, base, ("optimizer",))
    assert rep["summary"]["optimizer"]["recall"] == 1.0
