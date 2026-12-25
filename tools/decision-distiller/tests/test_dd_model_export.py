from __future__ import annotations

import importlib.util
import json

import pytest

from decision_distiller import ESCALATE, DecisionModel, TreeParams, build_dataset, generate
from decision_distiller.export import extract_rules, to_json, to_mermaid, to_policy_markdown, to_python, to_rules_text


@pytest.fixture(scope="module")
def expense():
    rows = generate("expense", 700, seed=3)
    ds = build_dataset(rows, "decision", rationale="rationale", id_col="report_id")
    model = DecisionModel.train(ds, TreeParams(), folds=4, seed=0, permutation_repeats=1)
    return rows, ds, model


def test_train_metrics(expense):
    rows, ds, model = expense
    m = model.metrics
    assert m["rows"] == 700 and set(m["classes"]) == {"approve", "reject", "require_approval"}
    assert m["cv"]["accuracy"] > 0.85
    assert m["tree"]["leaves"] <= m["full_tree"]["leaves"]
    assert 0 <= model.threshold <= 1
    assert "has_receipt" in m["importance"]["impurity"]
    assert m["threshold"]["coverage"] is not None
    assert set(model.reference["features"]) == {f.name for f in ds.schema.features}


def test_predict_explain(expense):
    rows, ds, model = expense
    rec = {"employee_level": "staff", "category": "travel", "amount": "$120", "has_receipt": "no",
           "days_since_trip": 3, "vendor_status": "preferred", "submitted": "2025-05-02"}
    p = model.predict(rec, threshold=0.0)
    assert p.decision == "reject" and not p.escalated
    assert any("has_receipt" in s for s in p.path)
    assert sum(p.probabilities.values()) == pytest.approx(1.0)
    assert model.predict(rec, threshold=0.999).decision == ESCALATE
    text = model.explain(rec, threshold=0.0)
    assert "Decision: reject" in text and "Because:" in text and "Wilson" in text
    weird = model.predict({"employee_level": "intern", "has_receipt": "yes"}, threshold=0.0)
    assert weird.notes and any("missing" in n or "unseen" in n for n in weird.notes)
    escal = model.explain(rec, threshold=0.999)
    assert ESCALATE in escal and "tree suggests reject" in escal


def test_fixed_threshold_and_prune_modes():
    ds = build_dataset(generate("payment_hold", 400, seed=1), "decision", rationale="rationale")
    m1 = DecisionModel.train(ds, threshold=0.5, prune_mode="none", folds=3, permutation_repeats=1)
    assert m1.threshold == 0.5 and m1.alpha == 0.0 and m1.metrics["alpha_selection"] is None
    m2 = DecisionModel.train(ds, prune_mode=1.0, folds=3, target_accuracy=None, permutation_repeats=1)
    assert m2.root.is_leaf and m2.threshold == 0.0
    with pytest.raises(ValueError):
        DecisionModel.train(build_dataset([{"a": 1, "y": "x"}] * 3, "y"))


def test_save_load_roundtrip(expense, tmp_path):
    rows, ds, model = expense
    path = tmp_path / "sub" / "model.json"
    model.save(path)
    loaded = DecisionModel.load(path)
    for r in rows[:100]:
        a, b = model.predict(r), loaded.predict(r)
        assert (a.decision, a.confidence, a.leaf_id) == (b.decision, b.confidence, b.leaf_id)
    assert loaded.reference == json.loads(json.dumps(model.reference))
    with pytest.raises(FileNotFoundError):
        DecisionModel.load(tmp_path / "nope.json")
    (tmp_path / "bad.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        DecisionModel.load(tmp_path / "bad.json")


def test_standalone_python_matches_model(expense, tmp_path):
    rows, ds, model = expense
    src = to_python(model)
    assert "decision_distiller" not in src.split('"""', 2)[2]  # no package import in the code
    path = tmp_path / "policy_mod.py"
    path.write_text(src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("policy_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    extra = [{}, {"amount": "", "category": "crypto", "has_receipt": "maybe", "submitted": "garbage"},
             {"amount": "(12)", "submitted": "03/31/2025", "employee_level": "vp", "has_receipt": "TRUE"}]
    for r in rows + extra:
        a, b = mod.decide(r), model.predict(r)
        assert (a["decision"], a["suggested"], a["leaf_id"]) == (b.decision, b.suggested, b.leaf_id)
        assert a["confidence"] == pytest.approx(b.confidence, abs=1e-6)
    assert mod.decide(rows[0], threshold=1.0)["decision"] == ESCALATE


def test_rules_and_text_exports(expense):
    rows, ds, model = expense
    rules = extract_rules(model)
    assert len(rules) == model.metrics["tree"]["leaves"]
    assert sum(r.n for r in rules) == len(ds)
    txt = to_rules_text(model)
    assert txt.count("IF ") == len(rules) and "[conf " in txt and "THEN reject" in txt
    # every rule's structured conditions select exactly the rows that reach its leaf
    from decision_distiller.audit import Condition
    for r in rules[:4]:
        conds = [Condition(f, op, v) for f, op, v in r.structured]
        hits = [x for x in ds.X if all(c.matches(x) for c in conds)]
        from decision_distiller.tree import find_leaf
        assert all(find_leaf(model.root, x)[0].id == r.leaf_id for x in hits)
    mm = to_mermaid(model)
    assert mm.startswith("flowchart TD") and mm.count("-->") == 2 * (len(rules) - 1)
    doc = to_policy_markdown(model, title="Expense policy")
    assert doc.startswith("# Expense policy") and "## Rules" in doc and "Confusion matrix" in doc
    data = json.loads(to_json(model))
    assert data["tree"]["n"] == len(ds) and data["classes"] == model.classes


def test_simplified_rule_bounds():
    from decision_distiller.export import _simplify
    texts, structured = _simplify([("amount", ">", 100.0, False), ("amount", "<=", 500.0, False),
                                   ("amount", ">", 200.0, False), ("cat", "in", ["a", "b", "c"], False),
                                   ("cat", "in", ["b", "c"], False)])
    assert texts == ["200 < amount <= 500", "cat in {b, c}"]
    assert ("amount", ">", 200.0) in structured and ("cat", "in", ["b", "c"]) in structured
