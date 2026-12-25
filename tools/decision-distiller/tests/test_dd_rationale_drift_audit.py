from __future__ import annotations

import math

import pytest

from decision_distiller.audit import (
    Condition,
    check_policy,
    find_inconsistencies,
    load_policy,
    parse_policy_json,
    parse_policy_text,
)
from decision_distiller.data import build_dataset
from decision_distiller.datasets import DATASETS, generate
from decision_distiller.drift import decision_shift, drift_report, feature_psi, profile_feature, psi_terms, severity
from decision_distiller.model import DecisionModel
from decision_distiller.rationale import log_odds, mine, tokenize

# --------------------------------------------------------------------------- rationale


def test_tokenize():
    assert tokenize("The receipt is MISSING!", bigrams=False) == ["receipt", "missing"]
    assert "receipt missing" in tokenize("receipt missing")


def test_log_odds_hand_value():
    texts = ["late late", "fine"]
    labels = ["reject", "approve"]
    scores = log_odds(texts, labels, min_count=1, bigrams=False)
    # corpus: late=2, fine=1 (3 tokens); prior a_w = count, a0 = 3
    yi, aw, ni, a0 = 2, 2, 2, 3
    yj, nj = 0, 1
    delta = math.log((yi + aw) / (ni + a0 - yi - aw)) - math.log((yj + aw) / (nj + a0 - yj - aw))
    z = delta / math.sqrt(1 / (yi + aw) + 1 / (yj + aw))
    late = next(t for t in scores["reject"] if t.term == "late")
    assert late.delta == pytest.approx(delta) and late.z == pytest.approx(z)
    assert scores["reject"][0].term == "late"
    assert log_odds([None, ""], ["a", "b"]) == {}


def test_mine_finds_hidden_factor():
    rows = generate("expense", 900, seed=2)
    ds = build_dataset(rows, "decision", rationale="rationale", id_col="report_id")
    model = DecisionModel.train(ds, folds=3, target_accuracy=None, permutation_repeats=1)
    preds = [model.predict_encoded(x).suggested for x in ds.X]
    res = mine(ds.rationales, ds.y, feature_names=[f.source for f in ds.schema.features], predictions=preds)
    terms = [s["term"] for s in res["suggestions"][:3]]
    assert "duplicate" in terms
    reject_terms = [t["term"] for t in res["top_terms"]["reject"]]
    assert any("receipt" in t for t in reject_terms)
    # without predictions: vocabulary-based suggestions skip terms covered by columns
    values = {v for x in ds.X for v in x.values() if isinstance(v, str)}
    res2 = mine(ds.rationales, ds.y, feature_names=[f.source for f in ds.schema.features], feature_values=values)
    assert all(s["term"] not in ("receipt", "staff") for s in res2["suggestions"])
    assert res2["used_predictions"] is False


# --------------------------------------------------------------------------- drift


def test_psi_hand_value():
    terms = psi_terms([0.5, 0.5], [0.25, 0.75])
    expected = (0.25 - 0.5) * math.log(0.25 / 0.5) + (0.75 - 0.5) * math.log(0.75 / 0.5)
    assert sum(terms) == pytest.approx(expected)
    assert severity(0.05) == "stable" and severity(0.15) == "moderate" and severity(0.3) == "significant"


def test_feature_psi_numeric_and_categorical():
    ref = [float(i) for i in range(1000)]
    prof = profile_feature(ref, "numeric")
    assert len(prof["edges"]) == 9 and sum(prof["props"]) == pytest.approx(1.0)
    assert feature_psi(prof, [float(i) for i in range(0, 1000, 3)])["psi"] < 0.02
    shifted = feature_psi(prof, [float(i) + 600 for i in range(1000)])
    assert shifted["severity"] == "significant" and shifted["top_bins"]
    cprof = profile_feature(["a"] * 50 + ["b"] * 50 + [None] * 10, "categorical")
    assert cprof["missing"] == pytest.approx(10 / 110)
    new = feature_psi(cprof, ["a"] * 90 + ["c"] * 10)
    assert new["psi"] > 0.25 and any(b["bin"] == "c" for b in new["top_bins"])


def test_drift_report_and_decision_shift():
    profiles = {"x": profile_feature([float(i) for i in range(100)], "numeric"),
                "c": profile_feature(["a", "b"] * 50, "categorical")}
    same = [{"x": float(i), "c": "a" if i % 2 else "b"} for i in range(100)]
    rep = drift_report(profiles, same)
    assert rep["overall"] == "stable" and rep["shifted"] == []
    moved = [{"x": float(i) * 3, "c": "a"} for i in range(100)]
    rep2 = drift_report(profiles, moved)
    assert rep2["overall"] == "significant" and set(rep2["shifted"]) == {"x", "c"}
    ds = decision_shift({"approve": 0.8, "reject": 0.2}, ["approve"] * 5 + ["reject"] * 5)
    assert ds["severity"] != "stable" and ds["new"]["reject"] == 0.5


# --------------------------------------------------------------------------- audit


def test_parse_policy_text_and_json(tmp_path):
    rules = parse_policy_text("""
    # comment
    late: IF days_since_trip > 90 THEN reject
    IF category in {meals, travel} AND amount <= 50 THEN approve
    IF vendor_status not in {new} AND has_receipt = true THEN approve
    """)
    assert [r.name for r in rules] == ["late", "rule2", "rule3"]
    assert rules[1].conditions[0].op == "in" and rules[1].conditions[0].value == ["meals", "travel"]
    assert rules[2].conditions[0].op == "not_in"
    with pytest.raises(ValueError, match="line 1"):
        parse_policy_text("approve everything")
    js = parse_policy_json([{"if": {"amount": {">": 5000}, "vendor_status": "new", "cat": ["a", "b"]},
                             "then": "require_approval", "name": "big"}])
    assert js[0].name == "big" and [c.op for c in js[0].conditions] == [">", "=", "in"]
    with pytest.raises(ValueError):
        parse_policy_json([{"if": {"a": {"~": 1}}, "then": "x"}])
    p = tmp_path / "p.json"
    p.write_text('{"rules": [{"if": {"a": 1}, "then": "x"}]}', encoding="utf-8")
    assert load_policy(p)[0].then == "x"


def test_condition_semantics():
    x = {"amount": 7200.0, "vendor_status": "new", "has_receipt": "true", "n": None}
    assert Condition("amount", ">", "5000").matches(x) is True
    assert Condition("amount", "<=", 5000).matches(x) is False
    assert Condition("vendor_status", "=", "NEW").matches(x) is True
    assert Condition("has_receipt", "=", "yes").matches(x) is True  # booleans normalise
    assert Condition("has_receipt", "!=", "false").matches(x) is True
    assert Condition("vendor_status", "not_in", ["approved"]).matches(x) is True
    assert Condition("n", "=", 1).matches(x) is None
    assert Condition("amount", "=", "7,200").matches(x) is True


def _small_ds():
    rows = [
        {"id": "1", "a": "x", "v": 10, "y": "approve"}, {"id": "2", "a": "x", "v": 10, "y": "reject"},
        {"id": "3", "a": "x", "v": 10, "y": "approve"}, {"id": "4", "a": "z", "v": 99, "y": "reject"},
        {"id": "5", "a": "z", "v": 98, "y": "approve"}, {"id": "6", "a": "q", "v": 1, "y": "approve"},
    ]
    return build_dataset(rows, "y", id_col="id")


def test_find_inconsistencies():
    ds = _small_ds()
    res = find_inconsistencies(ds)
    assert res["inconsistent_groups"] == 1 and res["rows_affected"] == 3
    g = res["groups"][0]
    assert g["decisions"] == {"approve": 2, "reject": 1} and g["majority"] == "approve"
    assert g["ids"]["reject"] == ["2"] and g["minority_share"] == pytest.approx(1 / 3)
    res2 = find_inconsistencies(ds, ["a"])
    assert res2["inconsistent_groups"] == 2
    res3 = find_inconsistencies(ds, bin_numeric=2)
    assert res3["inconsistent_groups"] == 2  # 98 and 99 fall in the same bin
    with pytest.raises(ValueError, match="unknown feature"):
        find_inconsistencies(ds, ["nope"])


def test_expense_duplicates_show_up_as_inconsistencies():
    ds = build_dataset(generate("expense", 600, seed=4), "decision", rationale="rationale", id_col="report_id")
    res = find_inconsistencies(ds)
    assert res["inconsistent_groups"] >= 5
    assert all("reject" in g["decisions"] for g in res["groups"][:5])


def test_check_policy():
    ds = _small_ds()
    rules = parse_policy_text("""
    high: IF v > 50 THEN reject
    xs: IF a = x THEN approve
    ghost: IF colour = red THEN reject
    never: IF v > 1000 THEN reject
    all-approve: IF v >= 0 THEN approve
    """)
    res = check_policy(rules, ds)
    by = {r["name"]: r for r in res["rules"]}
    assert by["high"]["matched"] == 2 and by["high"]["history_agreement"] == 0.5
    assert by["xs"]["agree_history"] == 2 and by["xs"]["disagree_history"] == {"reject": 1}
    assert by["ghost"]["unknown_features"] == ["colour"]
    sev = {(f["rule"], f["severity"]) for f in res["findings"]}
    assert ("ghost", "error") in sev and ("never", "info") in sev and ("high", "error") in sev
    assert any(c["rules"] == ["high", "all-approve"] and c["cases"] == 2 for c in res["conflicts_between_rules"])


# --------------------------------------------------------------------------- datasets


@pytest.mark.parametrize("name", sorted(DATASETS))
def test_datasets_deterministic_and_learnable(name):
    gen, label, _, rationale = DATASETS[name]
    a = generate(name, 300, seed=5)
    assert a == generate(name, 300, seed=5) and a != generate(name, 300, seed=6)
    assert len({r[label] for r in a}) >= 2
    ds = build_dataset(a, label, rationale=rationale)
    model = DecisionModel.train(ds, folds=3, target_accuracy=None, permutation_repeats=1)
    assert model.metrics["cv"]["accuracy"] > 0.8
    with pytest.raises(KeyError):
        generate("nope")


def test_rationale_drift_audit_hardening(tmp_path):
    # Rationale: single-token corpus, single-class rationales, unicode, invalid args
    single = log_odds(["duplicate", "duplicate", "duplicate"], ["reject", "reject", "approve"],
                      min_count=1, bigrams=False)
    assert single["reject"][0].z == 0.0
    one_cls = log_odds(["late fee penalty"] * 3 + [None, None], ["r", "r", "r", "a", "a"],
                       min_count=1, bigrams=False)
    assert all(abs(t.z) < 1e-12 for t in one_cls["r"])
    assert "dupliqué" in tokenize("Facture dupliqué!", bigrams=False)
    with pytest.raises(ValueError):
        log_odds(["a"], ["x"], prior_scale=0.0)
    with pytest.raises(ValueError):
        log_odds(["a"], ["x"], min_count=0)

    # Drift: empty new data is stable (not PSI ~8), NaN treated as missing
    prof = profile_feature([1.0, 2.0, 3.0, 4.0], "numeric")
    assert feature_psi(prof, []) == {"psi": 0.0, "severity": "stable", "top_bins": []}
    assert decision_shift({"a": 0.5, "b": 0.5}, [])["severity"] == "stable"
    assert profile_feature([1.0, float("nan")], "numeric")["missing"] == pytest.approx(0.5)

    # Audit: ALWAYS, not_in, ==, currency thresholds, identifier boundary, BOM policy, JSON validation
    rules = parse_policy_text("""
    any: IF ALWAYS THEN approve
    excl: IF vendor not_in {new, blocked} AND amount > $5,000 AND code == 42 THEN hold
    """)
    assert rules[0].matches({}) is True
    assert rules[1].matches({"vendor": "ok", "amount": 6000.0, "code": 42}) is True
    assert rules[1].matches({"vendor": "new", "amount": 6000.0, "code": 42}) is False
    with pytest.raises(ValueError, match="cannot parse condition"):
        parse_policy_text("IF origin foo THEN ok")
    with pytest.raises(ValueError, match="requires a number"):
        parse_policy_text("IF amount > big THEN hold")
    assert Condition("x", ">", 0).matches({"x": True}) is False
    with pytest.raises(ValueError, match="requires a list"):
        parse_policy_json([{"if": {"cat": {"in": "meals"}}, "then": "ok"}])
    with pytest.raises(ValueError, match="rules"):
        parse_policy_json({"wrong": []})
    assert parse_policy_json([{"if": {"cat": {"not in": ["a"]}}, "then": "ok"}])[0].matches({"cat": "b"}) is True

    bom_pol = tmp_path / "bom.txt"
    bom_pol.write_text("late: IF days > 90 THEN reject\n", encoding="utf-8-sig")
    assert load_policy(bom_pol)[0].name == "late"

    ds = _small_ds()
    with pytest.raises(ValueError, match="bin_numeric"):
        find_inconsistencies(ds, bin_numeric=1)

    with pytest.raises(ValueError):
        generate("expense", n=-1)
    with pytest.raises(ValueError):
        generate("expense", noise=1.5)
