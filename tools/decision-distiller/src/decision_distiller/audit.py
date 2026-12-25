"""Consistency audits: contradictory historical decisions and conflicts with an explicit policy.

Explicit policy files hold rules written by people, either as text lines::

    # comment
    IF amount > 5000 AND vendor_status = new THEN require_approval
    IF has_receipt = false AND amount > 75 THEN reject
    IF category in {meals, travel} AND amount <= 50 THEN approve

or as JSON::

    [{"if": {"amount": {">": 5000}, "vendor_status": "new"}, "then": "require_approval", "name": "big-new-vendor"}]

Supported operators: ``= != > >= < <= in not_in``. Conditions refer to *features* (raw columns,
or derived date features such as ``submitted.month_end``). Boolean columns compare as
``true``/``false``.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

from .data import Dataset, parse_bool, parse_number
from .model import DecisionModel

OPS = ("=", "!=", ">", ">=", "<", "<=", "in", "not_in")


@dataclass
class Condition:
    feature: str
    op: str
    value: Any

    def matches(self, x: dict[str, Any]) -> bool | None:
        """True/False, or None when the feature is missing (cannot be evaluated)."""
        v = x.get(self.feature)
        if v is None:
            return None
        if self.op in (">", ">=", "<", "<="):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                v = parse_number(v)
                if v is None:
                    return False
            elif not math.isfinite(v):
                return False
            t = self.value if (isinstance(self.value, (int, float)) and not isinstance(self.value, bool)) else parse_number(self.value)
            if t is None or not math.isfinite(t):
                raise ValueError(f"condition '{self.text()}' requires a numeric value, got {self.value!r}")
            return {"<": v < t, "<=": v <= t, ">": v > t, ">=": v >= t}[self.op]
        if self.op in ("in", "not_in"):
            vals = {_norm(a) for a in self.value}
            hit = _norm(v) in vals
            return hit if self.op == "in" else not hit
        eq = _equal(v, self.value)
        return eq if self.op == "=" else not eq

    def text(self) -> str:
        if self.op in ("in", "not_in"):
            return f"{self.feature} {self.op.replace('_', ' ')} {{{', '.join(map(str, self.value))}}}"
        return f"{self.feature} {self.op} {self.value}"


def _norm(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        fv = float(v)
        return repr(0.0 if fv == 0.0 else fv)
    s = str(v).strip()
    b = parse_bool(s)
    if b is not None and s.lower() not in ("1", "0"):
        return "true" if b else "false"
    n = parse_number(s)
    if n is not None:
        return repr(0.0 if n == 0.0 else n)
    return s.lower()


def _equal(a: Any, b: Any) -> bool:
    return _norm(a) == _norm(b)


@dataclass
class PolicyRule:
    name: str
    conditions: list[Condition]
    then: str
    line: int = 0

    def matches(self, x: dict[str, Any]) -> bool | None:
        res = [c.matches(x) for c in self.conditions]
        if any(r is False for r in res):
            return False
        if any(r is None for r in res):
            return None
        return True

    def text(self) -> str:
        return f"IF {' AND '.join(c.text() for c in self.conditions) or 'ALWAYS'} THEN {self.then}"


_COND = re.compile(
    r"^\s*([A-Za-z_][\w.]*)(?:\s*(>=|<=|!=|==|=|>|<)\s*|\s+(not[\s_]+in|in)(?:\s+|(?=[{\[\(])))(.+?)\s*$",
    re.IGNORECASE,
)


def _parse_value(op: str, raw: str) -> Any:
    raw = raw.strip()
    if op in ("in", "not_in"):
        inner = raw.strip("{}[]()")
        return [p.strip().strip("'\"") for p in inner.split(",") if p.strip()]
    return raw.strip("'\"")


def parse_policy_text(text: str) -> list[PolicyRule]:
    rules = []
    for ln, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^(?:(?P<name>[\w-]+)\s*:\s*)?IF\s+(?P<cond>.+?)\s+THEN\s+(?P<then>.+)$", s, re.IGNORECASE)
        if not m:
            raise ValueError(f"policy line {ln}: expected 'IF <conditions> THEN <decision>', got {s!r}")
        cond_str = m.group("cond").strip()
        conds: list[Condition] = []
        if cond_str.upper() != "ALWAYS":
            for part in re.split(r"\s+AND\s+", cond_str, flags=re.IGNORECASE):
                cm = _COND.match(part)
                if not cm:
                    raise ValueError(f"policy line {ln}: cannot parse condition {part!r}")
                raw_op = cm.group(2) or cm.group(3)
                op = re.sub(r"[\s_]+", "_", raw_op.lower())
                if op == "==":
                    op = "="
                val = _parse_value(op, cm.group(4))
                if op in (">", ">=", "<", "<=") and parse_number(val) is None:
                    raise ValueError(f"policy line {ln}: numeric operator {op!r} requires a number, got {val!r}")
                conds.append(Condition(cm.group(1), op, val))
        rules.append(PolicyRule(m.group("name") or f"rule{len(rules) + 1}", conds, m.group("then").strip(), ln))
    return rules


def parse_policy_json(data: Any) -> list[PolicyRule]:
    if isinstance(data, dict):
        if "rules" not in data:
            raise ValueError("policy JSON object must contain a 'rules' list")
        data = data["rules"]
    if not isinstance(data, list):
        raise ValueError("policy JSON must be a list of rules or {'rules': [...]}")
    rules = []
    op_aliases = {"==": "=", "eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "not in": "not_in"}
    for i, r in enumerate(data, 1):
        if not isinstance(r, dict):
            raise ValueError(f"policy rule {i}: expected a JSON object")
        if_part = r.get("if", {})
        if not isinstance(if_part, dict):
            raise ValueError(f"policy rule {i}: 'if' must be a JSON object")
        conds = []
        for feat, spec in if_part.items():
            if isinstance(spec, dict):
                for op, val in spec.items():
                    op = op_aliases.get(op, op)
                    if op not in OPS:
                        raise ValueError(f"policy rule {i}: unknown operator {op!r}")
                    if op in ("in", "not_in"):
                        if not isinstance(val, (list, tuple, set)):
                            raise ValueError(f"policy rule {i}: operator {op!r} requires a list of values")
                        val = list(val)
                    elif op in (">", ">=", "<", "<="):
                        if parse_number(val) is None:
                            raise ValueError(f"policy rule {i}: numeric operator {op!r} requires a number, got {val!r}")
                    conds.append(Condition(feat, op, val))
            elif isinstance(spec, list):
                conds.append(Condition(feat, "in", spec))
            else:
                conds.append(Condition(feat, "=", spec))
        if "then" not in r:
            raise ValueError(f"policy rule {i}: missing 'then'")
        rules.append(PolicyRule(r.get("name", f"rule{i}"), conds, str(r["then"]), i))
    return rules


def load_policy(path: str | Path) -> list[PolicyRule]:
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    if p.suffix.lower() == ".json" or text.lstrip().startswith(("[", "{")):
        return parse_policy_json(json.loads(text))
    return parse_policy_text(text)


# --------------------------------------------------------------------------- inconsistencies


@dataclass
class InconsistencyGroup:
    key: dict[str, Any]
    decisions: dict[str, int]
    ids: dict[str, list[str]]
    majority: str
    minority_share: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _bin_edges(values: Sequence[float], bins: int) -> list[float]:
    s = sorted(values)
    return sorted({s[min(len(s) - 1, int(len(s) * k / bins))] for k in range(1, bins)}) if s else []


def find_inconsistencies(ds: Dataset, features: Sequence[str] | None = None, *, bin_numeric: int | None = None,
                         max_ids: int = 10) -> dict[str, Any]:
    """Groups of rows with identical feature values but different decisions.

    *features* restricts the comparison to some features; *bin_numeric* compares numeric
    features by quantile bin instead of exact value ("similar" rather than identical cases).
    """
    known = [f.name for f in ds.schema.features]
    feats = list(features) if features else known
    unknown = [f for f in feats if f not in known]
    if unknown:
        raise ValueError(f"unknown feature(s) {', '.join(unknown)}; available: {', '.join(known)}")
    if bin_numeric is not None and bin_numeric < 2:
        raise ValueError(f"bin_numeric must be >= 2, got {bin_numeric!r}")
    kinds = {f.name: f.kind for f in ds.schema.features}
    edges: dict[str, list[float]] = {}
    if bin_numeric:
        for f in feats:
            if kinds[f] == "numeric":
                edges[f] = _bin_edges([x[f] for x in ds.X if x.get(f) is not None], bin_numeric)

    def keyval(f: str, v: Any) -> Any:
        if v is None:
            return None
        if f in edges:
            return f"bin{sum(1 for e in edges[f] if v > e)}"
        return _norm(v)

    groups: dict[tuple, list[int]] = {}
    for i, x in enumerate(ds.X):
        key = tuple(keyval(f, x.get(f)) for f in feats)
        groups.setdefault(key, []).append(i)
    out = []
    affected = 0
    for key, idx in groups.items():
        decs: dict[str, int] = {}
        for i in idx:
            decs[ds.y[i]] = decs.get(ds.y[i], 0) + 1
        if len(decs) < 2:
            continue
        maj = max(sorted(decs), key=lambda d: decs[d])
        ids: dict[str, list[str]] = {}
        for i in idx:
            ids.setdefault(ds.y[i], []).append(ds.ids[i])
        affected += len(idx)
        out.append(InconsistencyGroup({f: ds.X[idx[0]].get(f) for f in feats}, decs,
                                      {d: v[:max_ids] for d, v in ids.items()}, maj,
                                      1 - decs[maj] / len(idx)))
    out.sort(key=lambda g: (-sum(g.decisions.values()), -g.minority_share))
    duplicated = sum(len(v) for v in groups.values() if len(v) > 1)
    return {"features": feats, "bin_numeric": bin_numeric, "rows": len(ds), "rows_in_duplicate_groups": duplicated,
            "inconsistent_groups": len(out), "rows_affected": affected,
            "inconsistency_rate": affected / len(ds) if len(ds) else 0.0,
            "groups": [g.to_dict() for g in out]}


# --------------------------------------------------------------------------- policy conflicts


@dataclass
class RuleCheck:
    rule: str
    name: str
    then: str
    matched: int = 0
    unknown: int = 0
    agree_history: int = 0
    disagree_history: dict[str, int] = field(default_factory=dict)
    agree_model: int = 0
    disagree_model: dict[str, int] = field(default_factory=dict)
    examples: list[str] = field(default_factory=list)
    unknown_features: list[str] = field(default_factory=list)

    @property
    def history_agreement(self) -> float | None:
        return self.agree_history / self.matched if self.matched else None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["history_agreement"] = self.history_agreement
        d["model_agreement"] = self.agree_model / self.matched if self.matched else None
        return d


def check_policy(rules: Sequence[PolicyRule], ds: Dataset, model: DecisionModel | None = None, *,
                 max_examples: int = 5) -> dict[str, Any]:
    """Compare each explicit rule with past decisions (and with the learned tree, if given)."""
    known = {f.name for f in ds.schema.features}
    checks = []
    overlaps: dict[tuple[str, str], int] = {}
    for r in rules:
        rc = RuleCheck(r.text(), r.name, r.then)
        rc.unknown_features = sorted({c.feature for c in r.conditions if c.feature not in known})
        checks.append(rc)
    for i, x in enumerate(ds.X):
        firing = []
        for r, rc in zip(rules, checks):
            m = r.matches(x)
            if m is None:
                rc.unknown += 1
                continue
            if not m:
                continue
            firing.append(r)
            rc.matched += 1
            if ds.y[i] == r.then:
                rc.agree_history += 1
            else:
                rc.disagree_history[ds.y[i]] = rc.disagree_history.get(ds.y[i], 0) + 1
                if len(rc.examples) < max_examples:
                    rc.examples.append(ds.ids[i])
            if model is not None:
                pred = (model.predict(ds.raw[i]).suggested
                        if i < len(ds.raw) and ds.raw[i] else model.predict_encoded(x).suggested)
                if pred == r.then:
                    rc.agree_model += 1
                else:
                    rc.disagree_model[pred] = rc.disagree_model.get(pred, 0) + 1
        for a in range(len(firing)):
            for b in range(a + 1, len(firing)):
                if firing[a].then != firing[b].then:
                    key = (firing[a].name, firing[b].name)
                    overlaps[key] = overlaps.get(key, 0) + 1
    findings = []
    for rc in checks:
        if rc.unknown_features:
            findings.append({"severity": "error", "rule": rc.name,
                             "message": f"refers to unknown feature(s) {', '.join(rc.unknown_features)}"})
        elif rc.matched == 0:
            findings.append({"severity": "info", "rule": rc.name, "message": "never matched any historical case"})
        elif rc.history_agreement is not None and rc.history_agreement < 0.9:
            top = max(rc.disagree_history, key=lambda k: rc.disagree_history[k]) if rc.disagree_history else "?"
            findings.append({"severity": "warning" if rc.history_agreement >= 0.6 else "error", "rule": rc.name,
                             "cases": rc.matched,
                             "message": f"history agrees in only {rc.history_agreement:.0%} of {rc.matched} matching "
                                        f"cases; most often decided '{top}' instead",
                             "examples": rc.examples})
    for (a, b), n in sorted(overlaps.items(), key=lambda kv: -kv[1]):
        findings.append({"severity": "warning", "rule": f"{a} / {b}",
                         "cases": n,
                         "message": f"rules prescribe different decisions and both match {n} historical case(s)"})
    rank = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (rank[f["severity"]], -f.get("cases", 0)))
    return {"rules": [rc.to_dict() for rc in checks], "conflicts_between_rules":
            [{"rules": [a, b], "cases": n} for (a, b), n in overlaps.items()], "findings": findings}
