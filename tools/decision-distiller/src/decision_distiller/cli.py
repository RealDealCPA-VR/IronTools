"""Command line interface: ``irontools-decision-distiller`` / ``python -m decision_distiller``."""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .audit import check_policy, find_inconsistencies, load_policy
from .confidence import ESCALATE, coverage_curve, recommend_threshold
from .data import build_dataset, is_missing, load_dataset, read_table, write_table
from .datasets import DATASETS, generate
from .drift import decision_shift, drift_report
from .evaluate import cross_validate
from .export import EXPORTERS, extract_rules
from .model import DecisionModel
from .rationale import mine
from .tree import TreeParams


class CLIError(Exception):
    pass


def _emit_json(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _params(a: argparse.Namespace) -> TreeParams:
    cw: Any = None
    if a.class_weight:
        if a.class_weight == "balanced":
            cw = "balanced"
        else:
            try:
                cw = json.loads(a.class_weight)
            except json.JSONDecodeError as exc:
                raise CLIError(f"--class-weight must be 'balanced' or a JSON object: {exc}") from exc
            if not isinstance(cw, dict):
                raise CLIError("--class-weight must be 'balanced' or a JSON object")
    return TreeParams(criterion=a.criterion, max_depth=a.max_depth, min_samples_split=a.min_split,
                      min_samples_leaf=a.min_leaf, class_weight=cw)


def _prune_mode(v: str) -> str | float:
    if v in ("cv", "none"):
        return v
    try:
        alpha = float(v)
    except ValueError as exc:
        raise CLIError("--prune must be cv, none or a non-negative number (alpha)") from exc
    if not math.isfinite(alpha) or alpha < 0:
        raise CLIError("--prune must be cv, none or a non-negative number (alpha)")
    return alpha


def _load_data(a: argparse.Namespace) -> Any:
    return load_dataset(a.data, a.label, rationale=getattr(a, "rationale", None), weight=getattr(a, "weight", None),
                        id_col=getattr(a, "id", None), ignore=getattr(a, "ignore", None) or ())


def _add_data_args(p: argparse.ArgumentParser, *, rationale: bool = True) -> None:
    p.add_argument("data", help="CSV or JSONL file of historical decisions")
    p.add_argument("--label", required=True, help="column holding the decision")
    if rationale:
        p.add_argument("--rationale", help="free-text rationale column (excluded from features)")
    p.add_argument("--weight", help="sample weight column")
    p.add_argument("--id", help="record id column (excluded from features)")
    p.add_argument("--ignore", nargs="*", default=[], help="columns to exclude")


def _add_tree_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--criterion", choices=["gini", "entropy"], default="gini")
    p.add_argument("--max-depth", type=int, default=8)
    p.add_argument("--min-split", type=int, default=10, help="min samples to split a node")
    p.add_argument("--min-leaf", type=int, default=5, help="min samples per leaf")
    p.add_argument("--class-weight", help="'balanced' or JSON like '{\"hold\": 5}'")
    p.add_argument("--prune", default="cv", help="cv (default), none, or a fixed alpha")
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--seed", type=int, default=0)


# --------------------------------------------------------------------------- commands


def cmd_generate(a: argparse.Namespace) -> int:
    rows = generate(a.dataset, a.rows, seed=a.seed, noise=a.noise)
    n = write_table(rows, a.out)
    _, label, desc, rat = DATASETS[a.dataset]
    hint = f"--label {label}" + (f" --rationale {rat}" if rat else "")
    print(f"wrote {n} rows of '{desc}' to {a.out}  (train with: {hint})")
    return 0


def cmd_train(a: argparse.Namespace) -> int:
    ds = _load_data(a)
    model = DecisionModel.train(ds, _params(a), prune_mode=_prune_mode(a.prune), folds=a.folds, seed=a.seed,
                                target_accuracy=a.target_accuracy, threshold=a.threshold, level=a.confidence_level)
    if a.rationale:
        model.metrics["rationale"] = mine(ds.rationales, ds.y, feature_names=[f.source for f in ds.schema.features],
                                          feature_values=[str(v) for x in ds.X for v in x.values() if isinstance(v, str)],
                                          predictions=[model.predict_encoded(x).suggested for x in ds.X], top=8)
    model.save(a.out)
    m = model.metrics
    if a.json:
        _emit_json({"model": str(a.out), **{k: m[k] for k in ("rows", "classes", "tree", "threshold")},
                    "cv_accuracy": m["cv"]["accuracy"], "alpha": model.alpha})
        return 0
    th = m["threshold"]
    print(f"trained on {m['rows']} rows, {len(model.classes)} decisions: "
          + ", ".join(f"{c} ({n})" for c, n in m["classes"].items()))
    print(f"tree: {m['tree']['leaves']} rules, depth {m['tree']['depth']} "
          f"(pruned from {m['full_tree']['leaves']} leaves, alpha={model.alpha:.4g})")
    print(f"cross-validated accuracy: {m['cv']['accuracy']:.3f} ({m['cv']['folds']} folds)")
    if th.get("coverage") is not None:
        acc = th.get("automated_accuracy")
        if acc is not None:
            print(f"threshold {th['value']:.3f}: automates {th['coverage']:.1%} of cases at "
                  f"{acc:.1%} accuracy; the rest -> {ESCALATE}")
        else:
            print(f"threshold {th['value']:.3f}: automates {th['coverage']:.1%} of cases; all -> {ESCALATE}")
    if th.get("target_met") is False:
        print(f"note: target accuracy {th['target_accuracy']:.1%} is not reachable; threshold set to the most "
              "reliable slice (see the 'threshold' command)", file=sys.stderr)
    top = list(m["importance"]["impurity"].items())[:5]
    if top:
        print("top features: " + ", ".join(f"{k} {v:.0%}" for k, v in top))
    if a.rationale and m["rationale"]["suggestions"]:
        print("rationales point at factors the features do not capture:")
        for s in m["rationale"]["suggestions"][:3]:
            print(f"  - '{s['term']}' -> {s['decision']} ({s['mentions']} cases, "
                  f"{s.get('unexplained', 0):.0%} mispredicted)")
    print(f"saved {a.out}")
    return 0


def cmd_predict(a: argparse.Namespace) -> int:
    model = DecisionModel.load(a.model)
    rows = read_table(a.data)
    preds = model.predict_many(rows, a.threshold)
    out_rows = []
    for r, p in zip(rows, preds):
        out_rows.append({**r, "decision": p.decision, "suggested": p.suggested, "confidence": round(p.confidence, 4),
                         "escalated": p.escalated, "path": " AND ".join(p.path)})
    if a.out:
        write_table(out_rows, a.out)
    if a.trace:
        from .irontrace import irontrace_events, write_irontrace
        write_irontrace(a.trace, irontrace_events(model, rows, preds))
    auto = sum(1 for p in preds if not p.escalated)
    summary = {"rows": len(preds), "automated": auto, "escalated": len(preds) - auto,
               "decisions": {d: sum(1 for p in preds if p.decision == d) for d in sorted({p.decision for p in preds})}}
    label = model.schema.label
    if label and rows:
        labelled = [(p, str(r.get(label)).strip()) for r, p in zip(rows, preds) if not is_missing(r.get(label))]
        if labelled:
            ok = [p.suggested == t for p, t in labelled]
            auto_ok = [o for o, (p, _) in zip(ok, labelled) if not p.escalated]
            summary["accuracy"] = sum(ok) / len(ok)
            summary["automated_accuracy"] = sum(auto_ok) / len(auto_ok) if auto_ok else None
    if a.json:
        _emit_json({"summary": summary, "predictions": [p.to_dict() for p in preds] if not a.out else None})
        return 0
    if not a.out:
        for r, p in zip(rows, preds):
            rid = r.get(model.schema.id) if model.schema.id else None
            head = f"{rid}: " if rid else ""
            print(f"{head}{p.decision}  conf={p.confidence:.2f}" + (f"  (suggested {p.suggested})" if p.escalated else ""))
    print(f"{summary['rows']} rows: {summary['automated']} automated, {summary['escalated']} escalated"
          + (f"; accuracy vs '{label}' column {summary['accuracy']:.3f}" if "accuracy" in summary else "")
          + (f" (automated only: {summary['automated_accuracy']:.3f})" if summary.get("automated_accuracy") is not None
             else "")
          + (f"; wrote {a.out}" if a.out else ""))
    return 0


def _record_arg(a: argparse.Namespace) -> list[dict[str, Any]]:
    if a.record:
        try:
            rec = json.loads(a.record)
        except json.JSONDecodeError as exc:
            raise CLIError(f"--record is not valid JSON: {exc}") from exc
        if isinstance(rec, dict):
            return [rec]
        if isinstance(rec, list) and all(isinstance(r, dict) for r in rec):
            return rec
        raise CLIError("--record must be a JSON object or a JSON list of objects")
    if a.data:
        rows = read_table(a.data)
        if a.row is not None:
            if not rows:
                raise CLIError("data file contains no rows")
            if not 0 <= a.row < len(rows):
                raise CLIError(f"--row {a.row} out of range (0..{len(rows) - 1})")
            return [rows[a.row]]
        if a.limit < 0:
            raise CLIError("--limit must be >= 0")
        return rows[: a.limit]
    raise CLIError("give --record JSON or --data FILE")


def cmd_explain(a: argparse.Namespace) -> int:
    model = DecisionModel.load(a.model)
    recs = _record_arg(a)
    if a.json:
        _emit_json([model.predict(r, a.threshold).to_dict() for r in recs])
        return 0
    for i, r in enumerate(recs):
        if i:
            print()
        print(model.explain(r, a.threshold))
    return 0


def cmd_evaluate(a: argparse.Namespace) -> int:
    ds = _load_data(a)
    params = _params(a)
    prune = _prune_mode(a.prune)
    if prune == "cv":
        from .evaluate import select_alpha
        alpha = select_alpha(ds, params, folds=a.folds, seed=a.seed).alpha
    else:
        alpha = 0.0 if prune == "none" else float(prune)
    cv = cross_validate(ds, params, folds=a.folds, seed=a.seed, alpha=alpha)
    if a.json:
        _emit_json({"alpha": alpha, **cv.to_dict()})
        return 0
    print(f"{cv.folds}-fold stratified CV on {len(ds)} rows (alpha={alpha:.4g}): accuracy {cv.accuracy:.3f} "
          f"(folds: {', '.join(f'{x:.3f}' for x in cv.fold_accuracies)})")
    print(f"macro F1 {cv.report['_macro_f1']:.3f}")
    print()
    w = max(len(c) for c in ds.classes) + 2
    print(f"{'decision':<{w}} precision  recall     f1  support")
    for c in ds.classes:
        r = cv.report[c]
        print(f"{c:<{w}} {r['precision']:>9.3f} {r['recall']:>7.3f} {r['f1']:>6.3f} {r['support']:>8}")
    print()
    cols = list(next(iter(cv.confusion.values())).keys())
    print("confusion (rows = actual, cols = predicted)")
    print(" " * w + " ".join(f"{c[:12]:>12}" for c in cols))
    for t, row in cv.confusion.items():
        print(f"{t:<{w}}" + " ".join(f"{row.get(c, 0):>12}" for c in cols))
    return 0


def cmd_export(a: argparse.Namespace) -> int:
    model = DecisionModel.load(a.model)
    text = EXPORTERS[a.format](model)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {a.format} export to {a.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_rules(a: argparse.Namespace) -> int:
    model = DecisionModel.load(a.model)
    rules = extract_rules(model)
    if a.decision:
        rules = [r for r in rules if r.decision == a.decision]
    if a.json:
        _emit_json([{"if": r.conditions, "then": r.decision, "confidence": r.confidence, "n": r.n, "counts": r.counts,
                     "escalate": r.escalate} for r in rules])
        return 0
    for r in rules:
        print(r.text())
    return 0


def cmd_drift(a: argparse.Namespace) -> int:
    model = DecisionModel.load(a.model)
    if not model.reference.get("features"):
        raise CLIError("model has no reference profile (retrain with this version)")
    rows = read_table(a.data)
    if not rows:
        raise CLIError("data file contains no rows")
    X = [model.schema.encode(r) for r in rows]
    rep = drift_report(model.reference["features"], X)
    preds = [model.predict_encoded(x).suggested for x in X]
    rep["predicted_decisions"] = decision_shift(model.reference.get("decisions", {}), preds)
    if a.json:
        _emit_json(rep)
    else:
        print(f"drift of {rep['rows']} new rows vs training data: overall {rep['overall'].upper()}")
        for name, r in rep["features"].items():
            mark = {"stable": " ", "moderate": "!", "significant": "!!"}[r["severity"]]
            extra = ""
            if r["severity"] != "stable" and r["top_bins"]:
                b = r["top_bins"][0]
                extra = f"   biggest change {b['bin']}: {b['reference']:.1%} -> {b['new']:.1%}"
            print(f"{mark:>2} {name:<32} PSI {r['psi']:.3f}  {r['severity']}{extra}")
        ps = rep["predicted_decisions"]
        print(f"predicted decision mix PSI {ps['psi']:.3f} ({ps['severity']}): "
              + ", ".join(f"{c} {ps['reference'].get(c, 0):.0%}->{ps['new'][c]:.0%}" for c in ps["new"]))
    return 2 if a.fail_on_drift and rep["overall"] == "significant" else 0


def cmd_audit(a: argparse.Namespace) -> int:
    ds = _load_data(a)
    model = DecisionModel.load(a.model) if a.model else None
    report: dict[str, Any] = {"inconsistencies": find_inconsistencies(ds, a.features or None, bin_numeric=a.bin_numeric)}
    if a.policy:
        report["policy"] = check_policy(load_policy(a.policy), ds, model)
    if a.json:
        _emit_json(report)
        return 0
    inc = report["inconsistencies"]
    print(f"{inc['inconsistent_groups']} group(s) of identical cases decided differently "
          f"({inc['rows_affected']} of {inc['rows']} rows, {inc['inconsistency_rate']:.1%})")
    hide = set() if a.features else {f.name for f in ds.schema.features if f.derived}
    for g in inc["groups"][: a.top]:
        parts = [f"{k}={v}" for k, v in g["key"].items() if v is not None and k not in hide]
        hidden = len(hide & set(g["key"]))
        if hidden:
            parts.append(f"+{hidden} date features")
        key = ", ".join(parts)
        decs = ", ".join(f"{d} x{n}" for d, n in g["decisions"].items())
        ids = "; ".join(f"{d}: {', '.join(v[:3])}" for d, v in g["ids"].items())
        print(f"  - {decs}  [{key}]  ids {ids}")
    if inc["inconsistent_groups"] > a.top:
        print(f"  ... {inc['inconsistent_groups'] - a.top} more (use --top or --json)")
    if "policy" in report:
        pol = report["policy"]
        print()
        print(f"explicit policy: {len(pol['rules'])} rule(s)")
        for r in pol["rules"]:
            ha = r["history_agreement"]
            line = f"  {r['name']}: matched {r['matched']}"
            if ha is not None:
                line += f", history agrees {ha:.0%}"
            if r.get("model_agreement") is not None and model is not None:
                line += f", learned tree agrees {r['model_agreement']:.0%}"
            print(line + f"   ({r['rule']})")
        if pol["findings"]:
            print("findings:")
            for f in pol["findings"][: a.top]:
                print(f"  [{f['severity']}] {f['rule']}: {f['message']}")
    return 0


def cmd_threshold(a: argparse.Namespace) -> int:
    model = DecisionModel.load(a.model)
    if a.data:
        rows = read_table(a.data)
        ds = build_dataset(rows, model.schema.label, schema=model.schema)
        if not len(ds):
            raise CLIError(f"no labelled rows found for '{model.schema.label}' in {a.data}")
        preds = [model.predict_encoded(x) for x in ds.X]
        confs = [p.confidence for p in preds]
        correct = [p.suggested == t for p, t in zip(preds, ds.y)]
        source = f"{len(ds)} rows of {a.data}"
    else:
        cv = model.metrics.get("cv", {})
        if not cv.get("curve"):
            raise CLIError("model has no stored coverage curve; pass DATA with labels")
        from .confidence import CurvePoint
        curve = [CurvePoint(**p) for p in cv["curve"]]
        confs, correct = [], []
        source = "cross-validated training predictions"
    if a.data:
        curve = coverage_curve(confs, correct)
    rec = recommend_threshold(curve, a.target_accuracy)
    if a.json:
        _emit_json({"source": source, "target_accuracy": a.target_accuracy,
                    "recommended": rec.to_dict() if rec else None, "current": model.threshold,
                    "curve": [p.to_dict() for p in curve]})
    else:
        print(f"coverage vs accuracy ({source}); current threshold {model.threshold:.3f}")
        print(f"{'threshold':>10} {'coverage':>9} {'accuracy':>9} {'auto':>6} {'escalate':>9}")
        step = max(1, len(curve) // 25)
        shown = curve[::step]
        if rec and rec not in shown:
            shown = sorted(shown + [rec], key=lambda p: p.threshold)
        for p in shown:
            acc = f"{p.accuracy:.3f}" if p.accuracy is not None else "-"
            mark = "  <- recommended" if rec is not None and p is rec else ""
            print(f"{p.threshold:>10.3f} {p.coverage:>9.1%} {acc:>9} {p.automated:>6} {p.escalated:>9}{mark}")
        if rec:
            print(f"recommended threshold for {a.target_accuracy:.1%} automated accuracy: {rec.threshold:.3f} "
                  f"(automates {rec.coverage:.1%})")
        else:
            print(f"no threshold reaches {a.target_accuracy:.1%} automated accuracy")
    if a.apply and rec:
        model.threshold = rec.threshold
        model.metrics["threshold"] = {
            "value": rec.threshold,
            "target_accuracy": a.target_accuracy,
            "target_met": True,
            "coverage": rec.coverage,
            "automated_accuracy": rec.accuracy,
        }
        model.save(a.model)
        print(f"updated threshold in {a.model}", file=sys.stderr)
    return 0 if rec else 1


def cmd_mine(a: argparse.Namespace) -> int:
    ds = load_dataset(a.data, a.label, rationale=a.rationale, id_col=a.id, ignore=a.ignore or ())
    preds = None
    if a.model:
        model = DecisionModel.load(a.model)
        preds = [model.predict(r).suggested for r in ds.raw]
    elif not a.no_tree:
        model = DecisionModel.train(ds, folds=3, target_accuracy=None, permutation_repeats=1)
        preds = [model.predict_encoded(x).suggested for x in ds.X]
    res = mine(ds.rationales, ds.y, feature_names=[f.source for f in ds.schema.features],
               feature_values=[str(v) for x in ds.X for v in x.values() if isinstance(v, str)], top=a.top,
               min_count=a.min_count, predictions=preds)
    if a.json:
        _emit_json(res)
        return 0
    print(f"{res['documents']} rationales")
    for dec, terms in res["top_terms"].items():
        print(f"\n{dec}:")
        for t in terms:
            cov = f"  (covered by {t['covered_by']})" if t["covered_by"] else ""
            print(f"  {t['term']:<28} z={t['z']:6.2f}  n={t['count_in_decision']}{cov}")
    if res["suggestions"]:
        print("\nsuggested missing features:")
        for s in res["suggestions"]:
            print(f"  - {s['suggestion']}")
    return 0


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-decision-distiller",
                                description="Distil historical business decisions into executable decision trees "
                                            "with confidence thresholds.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("generate", help="write a synthetic business dataset")
    g.add_argument("dataset", choices=sorted(DATASETS))
    g.add_argument("--rows", type=int)
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("--noise", type=float)
    g.add_argument("--out", required=True)
    g.set_defaults(fn=cmd_generate)

    t = sub.add_parser("train", help="learn a decision tree and save the model JSON")
    _add_data_args(t)
    _add_tree_args(t)
    t.add_argument("--target-accuracy", type=float, default=0.95, help="pick the threshold reaching this accuracy")
    t.add_argument("--threshold", type=float, help="fixed confidence threshold (overrides --target-accuracy)")
    t.add_argument("--confidence-level", type=float, default=0.95, help="Wilson interval level")
    t.add_argument("--out", default="model.json")
    t.add_argument("--json", action="store_true")
    t.set_defaults(fn=cmd_train)

    pr = sub.add_parser("predict", help="decide records from a file")
    pr.add_argument("model")
    pr.add_argument("data")
    pr.add_argument("--threshold", type=float)
    pr.add_argument("--out", help="write rows with decision columns (CSV/JSONL)")
    pr.add_argument("--trace", help="also write the decisions as an IronTrace run (JSONL)")
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(fn=cmd_predict)

    e = sub.add_parser("explain", help="explain decisions for one or more records")
    e.add_argument("model")
    e.add_argument("--record", help="JSON object (or list) with raw column values")
    e.add_argument("--data", help="file of records")
    e.add_argument("--row", type=int, help="0-based row of --data")
    e.add_argument("--limit", type=int, default=5)
    e.add_argument("--threshold", type=float)
    e.add_argument("--json", action="store_true")
    e.set_defaults(fn=cmd_explain)

    ev = sub.add_parser("evaluate", help="cross-validate without saving a model")
    _add_data_args(ev)
    _add_tree_args(ev)
    ev.add_argument("--json", action="store_true")
    ev.set_defaults(fn=cmd_evaluate)

    x = sub.add_parser("export", help="export a model")
    x.add_argument("model")
    x.add_argument("--format", choices=sorted(EXPORTERS), default="python")
    x.add_argument("--out")
    x.set_defaults(fn=cmd_export)

    r = sub.add_parser("rules", help="print the model as IF/THEN rules")
    r.add_argument("model")
    r.add_argument("--decision", help="only rules for this decision")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_rules)

    d = sub.add_parser("drift", help="PSI drift of new data vs the training data")
    d.add_argument("model")
    d.add_argument("data")
    d.add_argument("--fail-on-drift", action="store_true", help="exit 2 on significant drift")
    d.add_argument("--json", action="store_true")
    d.set_defaults(fn=cmd_drift)

    au = sub.add_parser("audit", help="inconsistent history and explicit-policy conflicts")
    _add_data_args(au)
    au.add_argument("--policy", help="explicit policy file (text rules or JSON)")
    au.add_argument("--model", help="also compare policy rules with a trained model")
    au.add_argument("--features", nargs="*", help="compare only these features (default: all)")
    au.add_argument("--bin-numeric", type=int, help="compare numeric features by N quantile bins, not exact value")
    au.add_argument("--top", type=int, default=10)
    au.add_argument("--json", action="store_true")
    au.set_defaults(fn=cmd_audit)

    th = sub.add_parser("threshold", help="coverage-vs-accuracy curve and recommended threshold")
    th.add_argument("model")
    th.add_argument("data", nargs="?", help="labelled data (default: the model's cross-validated curve)")
    th.add_argument("--target-accuracy", type=float, default=0.95)
    th.add_argument("--apply", action="store_true", help="store the recommended threshold in the model")
    th.add_argument("--json", action="store_true")
    th.set_defaults(fn=cmd_threshold)

    m = sub.add_parser("mine", help="rationale mining: terms characteristic of each decision")
    m.add_argument("data")
    m.add_argument("--label", required=True)
    m.add_argument("--rationale", required=True)
    m.add_argument("--id")
    m.add_argument("--ignore", nargs="*", default=[])
    m.add_argument("--top", type=int, default=10)
    m.add_argument("--min-count", type=int, default=3)
    m.add_argument("--model", help="use this model's decisions to find terms the tree cannot explain")
    m.add_argument("--no-tree", action="store_true", help="do not fit a tree; suggest terms no column names")
    m.add_argument("--json", action="store_true")
    m.set_defaults(fn=cmd_mine)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except (CLIError, OSError, ValueError, KeyError) as exc:
        msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        print(f"error: {msg}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
