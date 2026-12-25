"""Exports: standalone Python, JSON tree, rule list, mermaid flowchart and Markdown policy."""
from __future__ import annotations

import json
import keyword
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .confidence import ESCALATE, leaf_confidence
from .model import DecisionModel, fmt_value
from .tree import Node

# --------------------------------------------------------------------------- rules


@dataclass
class Rule:
    conditions: list[str]
    decision: str
    confidence: float
    n: int
    counts: dict[str, int]
    leaf_id: int
    escalate: bool
    structured: list[tuple[str, str, Any]]

    def text(self) -> str:
        cond = " AND ".join(self.conditions) if self.conditions else "ALWAYS"
        out = f"IF {cond} THEN {self.decision}  [conf {self.confidence:.2f}, n={self.n}]"
        if self.escalate:
            out += f"  -> {ESCALATE}"
        return out


def _simplify(path: list[tuple[str, str, Any, bool]]) -> tuple[list[str], list[tuple[str, str, Any]]]:
    """Merge repeated tests on one feature: numeric bounds and categorical set intersections."""
    lo: dict[str, float] = {}
    hi: dict[str, float] = {}
    sets: dict[str, set[str]] = {}
    order: list[str] = []
    for f, op, val, _ in path:
        if f not in order:
            order.append(f)
        if op == "<=":
            hi[f] = min(hi.get(f, float("inf")), float(val))
        elif op == ">":
            lo[f] = max(lo.get(f, float("-inf")), float(val))
        else:
            sets[f] = sets[f] & set(val) if f in sets else set(val)
    texts, structured = [], []
    for f in order:
        if f in sets:
            vals = sorted(sets[f])
            texts.append(f"{f} = {vals[0]}" if len(vals) == 1 else f"{f} in {{{', '.join(vals)}}}")
            structured.append((f, "in", vals))
        else:
            a, b = lo.get(f), hi.get(f)
            if a is not None and b is not None:
                texts.append(f"{fmt_value(a)} < {f} <= {fmt_value(b)}")
                structured += [(f, ">", a), (f, "<=", b)]
            elif a is not None:
                texts.append(f"{f} > {fmt_value(a)}")
                structured.append((f, ">", a))
            else:
                texts.append(f"{f} <= {fmt_value(b)}")
                structured.append((f, "<=", b))
    return texts, structured


def _paths(node: Node, prefix: list[tuple[str, str, Any, bool]]) -> list[tuple[Node, list[tuple[str, str, Any, bool]]]]:
    if node.is_leaf:
        return [(node, prefix)]
    f, op_l, v_l = node.condition(True)
    _, op_r, v_r = node.condition(False)
    return (_paths(node.left, prefix + [(f, op_l, v_l, False)])  # type: ignore[arg-type]
            + _paths(node.right, prefix + [(f, op_r, v_r, False)]))  # type: ignore[arg-type]


def extract_rules(model: DecisionModel) -> list[Rule]:
    rules = []
    for leaf, path in _paths(model.root, []):
        texts, structured = _simplify(path)
        pred = leaf.prediction
        conf = round(leaf_confidence(leaf.raw_counts, pred, model.level), 6)
        rules.append(Rule(texts, pred, conf, leaf.n, dict(leaf.raw_counts), leaf.id, conf < model.threshold, structured))
    rules.sort(key=lambda r: (r.decision, -r.n))
    return rules


def to_rules_text(model: DecisionModel) -> str:
    return "\n".join(r.text() for r in extract_rules(model)) + "\n"


# --------------------------------------------------------------------------- JSON


def to_json(model: DecisionModel) -> str:
    return json.dumps(model.to_dict(), indent=1)


# --------------------------------------------------------------------------- mermaid


def _mm(text: str) -> str:
    return (text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
            .replace('"', "#quot;").replace("<=", "≤").replace("<", "#60;").replace(">", "#62;"))


def to_mermaid(model: DecisionModel) -> str:
    lines = ["flowchart TD"]

    def walk(node: Node) -> None:
        nid = f"n{node.id}"
        if node.is_leaf:
            conf = round(leaf_confidence(node.raw_counts, node.prediction, model.level), 6)
            label = node.prediction if conf >= model.threshold else f"{node.prediction} → {ESCALATE}"
            lines.append(f'    {nid}["{_mm(label)}<br/>conf {conf:.2f} · n={node.n}"]')
            cls = "esc" if conf < model.threshold else "leaf"
            lines.append(f"    class {nid} {cls}")
            return
        f, op, val = node.condition(True)
        q = f"{f} ≤ {fmt_value(val)}?" if op == "<=" else (f"{f} = {val[0]}?" if len(val) == 1 else f"{f} in {{{', '.join(val)}}}?")
        lines.append(f'    {nid}{{"{_mm(q)}"}}')
        walk(node.left)  # type: ignore[arg-type]
        walk(node.right)  # type: ignore[arg-type]
        miss_l = " / missing" if node.missing_left else ""
        miss_r = "" if node.missing_left else " / missing"
        lines.append(f"    {nid} -- \"yes{miss_l}\" --> n{node.left.id}")  # type: ignore[union-attr]
        lines.append(f"    {nid} -- \"no{miss_r}\" --> n{node.right.id}")  # type: ignore[union-attr]

    walk(model.root)
    lines.append("    classDef leaf fill:#ecfdf5,stroke:#16a34a")
    lines.append("    classDef esc fill:#fffbeb,stroke:#d97706")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- python


_RESERVED_EXPORT_NAMES = {
    "MISSING_TOKENS", "TRUE_TOKENS", "FALSE_TOKENS", "DAYS", "THRESHOLD", "ESCALATE", "CLASSES", "LABEL",
    "FEATURES", "is_missing", "parse_number", "parse_bool", "parse_date", "date_features", "encode_value",
    "goes_left_numeric", "goes_left_categorical", "encode", "_leaf",
}


def _runtime_source() -> str:
    src = (Path(__file__).with_name("_runtime.py")).read_text(encoding="utf-8")
    body = src.split('"""', 2)[2]
    lines = [ln for ln in body.splitlines() if ln.strip() != "from __future__ import annotations"]
    return "\n".join(lines).lstrip("\n")


def to_python(model: DecisionModel, *, func_name: str = "decide") -> str:
    """A standalone module: ``decide(record) -> dict`` with pure if/else logic, no package imports."""
    if not isinstance(func_name, str) or not func_name.isidentifier() or keyword.iskeyword(func_name) \
            or func_name in _RESERVED_EXPORT_NAMES:
        raise ValueError(f"invalid exported function name: {func_name!r}")
    schema = model.schema
    kinds = {c.name: c.kind for c in schema.columns}
    out: list[str] = []
    stamp = time.strftime("%Y-%m-%d %H:%M")
    cv = model.metrics.get("cv", {})
    cv_acc = cv.get("accuracy")
    acc_str = f"{cv_acc:.3f}" if isinstance(cv_acc, (int, float)) else "n/a"
    out.append(f'"""Decision policy for {json.dumps(schema.label)}, distilled by irontools-decision-distiller on {stamp}.\n')
    out.append(f"Trained on {model.metrics.get('rows', '?')} historical decisions; cross-validated accuracy {acc_str}.")
    out.append(f"Cases whose confidence (Wilson {model.level:.0%} lower bound of the leaf) is below THRESHOLD")
    out.append(f"are returned as {ESCALATE!r}. Standalone: requires only the Python standard library.\n")
    out.append(f"Usage:\n    from this_module import {func_name}\n    {func_name}({{...raw record...}})"
               "  # -> {'decision': ..., 'confidence': ..., ...}\n\"\"\"")
    out.append("from __future__ import annotations\n")
    out.append("# ---- value parsing (identical to the training pipeline) " + "-" * 30)
    out.append(_runtime_source())
    out.append("# ---- policy " + "-" * 70)
    out.append(f"THRESHOLD = {model.threshold!r}")
    out.append(f"ESCALATE = {ESCALATE!r}")
    out.append(f"CLASSES = {model.classes!r}")
    out.append(f"LABEL = {schema.label!r}")
    out.append("FEATURES = " + repr([(f.name, f.source, kinds[f.source], f.derived) for f in schema.features]))
    out.append("\n\ndef encode(record):")
    out.append('    """Raw record (dict of column -> value) to the feature values the tree uses."""')
    out.append("    return {name: encode_value(record.get(source), kind, derived) for name, source, kind, derived in FEATURES}")
    out.append("\n\ndef _leaf(x):")
    out.append('    """Walk the tree. Returns (decision, confidence, leaf_n, leaf_id)."""')

    def emit(node: Node, depth: int) -> None:
        pad = "    " * depth
        if node.is_leaf:
            conf = round(leaf_confidence(node.raw_counts, node.prediction, model.level), 6)
            counts = ", ".join(f"{k!r}={v}" if ("\n" in k or "\r" in k) else f"{k}={v}"
                               for k, v in sorted(node.raw_counts.items()) if v)
            out.append(f"{pad}return ({node.prediction!r}, {conf!r}, {node.n}, {node.id})  # {counts}")
            return
        if node.kind == "numeric":
            test = f"goes_left_numeric(x[{node.feature!r}], {node.threshold!r}, {node.missing_left!r})"
        else:
            test = (f"goes_left_categorical(x[{node.feature!r}], {tuple(node.left_values or ())!r}, "
                    f"{tuple(node.right_values or ())!r}, {node.missing_left!r})")
        out.append(f"{pad}if {test}:")
        emit(node.left, depth + 1)  # type: ignore[arg-type]
        out.append(f"{pad}else:")
        emit(node.right, depth + 1)  # type: ignore[arg-type]

    emit(model.root, 1)
    out.append(f"\n\ndef {func_name}(record, threshold=None):")
    out.append('    """Decide one raw record. Returns decision (or ESCALATE), suggested decision, confidence."""')
    out.append("    t = THRESHOLD if threshold is None else threshold")
    out.append("    suggested, confidence, n, leaf_id = _leaf(encode(record))")
    out.append("    decision = suggested if confidence >= t else ESCALATE")
    out.append("    return {'decision': decision, 'suggested': suggested, 'confidence': confidence, 'leaf_n': n,")
    out.append("            'leaf_id': leaf_id, 'escalated': decision == ESCALATE}")
    out.append("\n\nif __name__ == '__main__':  # decide JSON records from stdin, one per line")
    out.append("    import json as _json")
    out.append("    import sys as _sys")
    out.append("    for _stream in (_sys.stdin, _sys.stdout):")
    out.append("        try:")
    out.append("            _stream.reconfigure(encoding='utf-8')")
    out.append("        except (AttributeError, ValueError):")
    out.append("            pass")
    out.append("    for _line in _sys.stdin:")
    out.append("        if _line.strip():")
    out.append(f"            print(_json.dumps({func_name}(_json.loads(_line))))")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- policy document


def _md_cell(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def to_policy_markdown(model: DecisionModel, *, title: str | None = None) -> str:
    m = model.metrics
    cv = m.get("cv", {})
    th = m.get("threshold", {})
    rules = extract_rules(model)
    label = model.schema.label
    cv_acc = cv.get("accuracy")
    cv_acc_str = f"**{cv_acc:.1%}**" if isinstance(cv_acc, (int, float)) else "n/a"
    lines = [f"# {title or f'Decision policy: {label}'}", ""]
    lines.append(f"Distilled from **{m.get('rows', '?')} historical decisions** "
                 f"({', '.join(f'{c}: {n}' for c, n in m.get('classes', {}).items())}). "
                 f"Generated {model.meta.get('trained_at', '')} by irontools-decision-distiller.")
    lines.append("")
    lines += ["## Summary", "",
              f"- Cross-validated accuracy: {cv_acc_str} ({cv.get('folds', '?')}-fold, stratified)",
              f"- Tree: {m.get('tree', {}).get('leaves', '?')} rules, depth {m.get('tree', {}).get('depth', '?')} "
              f"(pruned from {m.get('full_tree', {}).get('leaves', '?')} leaves, alpha={model.alpha:.4g})",
              f"- Confidence threshold: **{model.threshold:.2f}** — "
              + (f"{th['coverage']:.0%} of cases are decided automatically with {th['automated_accuracy']:.1%} accuracy; "
                 f"the rest go to a human." if th.get("coverage") is not None and th.get("automated_accuracy") is not None
                 else "cases below it go to a human."),
              ""]
    if th.get("target_accuracy") is not None:
        met = th.get("target_met")
        lines.append(f"Target automated accuracy was {th['target_accuracy']:.1%}: "
                     + ("met." if met else "not reachable on this history; the threshold automates only the most reliable slice." if met is False else "n/a."))
        lines.append("")
    lines += ["## Rules", "", "Each rule is a path through the tree. *conf* is the Wilson lower bound of the share of "
              "past cases in that rule that received the decision; *n* is how many past cases the rule covers.", ""]
    by_dec: dict[str, list[Rule]] = {}
    for r in rules:
        by_dec.setdefault(r.decision, []).append(r)
    for dec, rs in by_dec.items():
        lines.append(f"### {dec}")
        lines.append("")
        for r in rs:
            cond = " **AND** ".join(f"`{c}`" for c in r.conditions) or "always"
            flag = f" — **escalate** (below threshold)" if r.escalate else ""
            lines.append(f"- IF {cond} → **{dec}** (conf {r.confidence:.2f}, n={r.n}){flag}")
        lines.append("")
    lines += ["## Escalation", "",
              f"A case is sent to a human (`{ESCALATE}`) when the confidence of its rule is below "
              f"{model.threshold:.2f}. This happens for rules with few past cases or mixed outcomes, and for "
              "records with missing or never-seen values (they follow the branch chosen for missing values "
              "during training, which the explanation notes).", ""]
    imp = m.get("importance", {})
    if imp.get("impurity"):
        lines += ["## What drives the decision", "", "| Feature | Impurity importance | Permutation importance |",
                  "|---|---|---|"]
        perm = imp.get("permutation", {})
        for f, v in imp["impurity"].items():
            lines.append(f"| `{_md_cell(f)}` | {v:.1%} | {perm.get(f, 0.0):+.3f} |")
        lines.append("")
    rep = cv.get("report", {})
    if rep:
        lines += ["## Quality by decision (cross-validated)", "", "| Decision | Precision | Recall | F1 | Cases |",
                  "|---|---|---|---|---|"]
        for c in model.classes:
            r = rep.get(c, {})
            lines.append(f"| {_md_cell(c)} | {r.get('precision', 0):.2f} | {r.get('recall', 0):.2f} | {r.get('f1', 0):.2f} | {r.get('support', 0)} |")
        lines.append("")
        conf = cv.get("confusion", {})
        cols = list(next(iter(conf.values()), {}).keys()) if conf else []
        lines += ["Confusion matrix (rows = historical decision, columns = policy):", "",
                  "| | " + " | ".join(_md_cell(c) for c in cols) + " |", "|---|" + "---|" * len(cols)]
        for t, row in conf.items():
            lines.append(f"| **{_md_cell(t)}** | " + " | ".join(str(row.get(c, 0)) for c in cols) + " |")
        lines.append("")
    lines += ["## Inputs", "", "| Feature | Type | Source column |", "|---|---|---|"]
    for f in model.schema.features:
        lines.append(f"| `{_md_cell(f.name)}` | {f.kind} | `{_md_cell(f.source)}`{' (' + f.derived + ')' if f.derived else ''} |")
    lines.append("")
    return "\n".join(lines)


EXPORTERS = {"python": to_python, "json": to_json, "rules": to_rules_text, "mermaid": to_mermaid,
             "policy": to_policy_markdown}
