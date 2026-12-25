"""End-to-end walkthrough of the Python API on the expense-approval example.

Run from anywhere:  python examples/walkthrough.py
Writes its outputs to examples/out/ (git-ignored).
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from decision_distiller import (  # noqa: E402
    DecisionModel,
    TreeParams,
    check_policy,
    drift_report,
    find_inconsistencies,
    load_dataset,
    load_policy,
    mine,
    read_table,
    to_policy_markdown,
    to_python,
    to_rules_text,
)


def main() -> None:
    out = HERE / "out"
    out.mkdir(exist_ok=True)

    # 1. Load 1,200 historical expense decisions; columns are typed automatically
    ds = load_dataset(HERE / "expense_history.csv", "decision", rationale="rationale", id_col="report_id")
    print(f"{len(ds)} decisions, features: {', '.join(f.name for f in ds.schema.features[:8])}, ...")

    # 2. Learn a CV-pruned tree and pick the escalation threshold for 90% automated accuracy
    model = DecisionModel.train(ds, TreeParams(max_depth=8, min_samples_leaf=5), target_accuracy=0.90)
    th = model.metrics["threshold"]
    print(f"CV accuracy {model.metrics['cv']['accuracy']:.3f}; threshold {model.threshold:.3f} automates "
          f"{th['coverage']:.0%} of cases at {th['automated_accuracy']:.1%} accuracy")
    print(to_rules_text(model))

    # 3. Decide a new claim, with the reasons
    claim = {"employee_level": "staff", "category": "travel", "amount": "$3,100", "has_receipt": "yes",
             "days_since_trip": 4, "vendor_status": "approved", "submitted": "2026-03-30"}
    print(model.explain(claim))
    print()

    # 4. Rationale mining: what do people write that the columns cannot see?
    preds = [model.predict_encoded(x).suggested for x in ds.X]
    res = mine(ds.rationales, ds.y, feature_names=[f.source for f in ds.schema.features], predictions=preds)
    for s in res["suggestions"][:2]:
        print("missing feature?", s["suggestion"])

    # 5. Audit: identical claims decided differently, and the written policy vs practice
    inc = find_inconsistencies(ds)
    print(f"\n{inc['inconsistent_groups']} groups of identical claims got different decisions")
    pol = check_policy(load_policy(HERE / "expense_policy.txt"), ds, model)
    for f in pol["findings"][:3]:
        print(f"[{f['severity']}] {f['rule']}: {f['message']}")

    # 6. Drift of next month's claims against the training data
    new = [model.schema.encode(r) for r in read_table(HERE / "expense_new.csv")]
    rep = drift_report(model.reference["features"], new)
    print(f"\ndrift: {rep['overall']}; shifted features: {', '.join(rep['shifted'])}")

    # 7. Ship it: model JSON, standalone Python, policy document
    model.save(out / "expense.model.json")
    (out / "expense_policy.py").write_text(to_python(model), encoding="utf-8")
    (out / "expense_policy.md").write_text(to_policy_markdown(model, title="Expense approval policy"),
                                           encoding="utf-8")
    print(f"\nwrote {out / 'expense.model.json'}, expense_policy.py and expense_policy.md")


if __name__ == "__main__":
    main()
