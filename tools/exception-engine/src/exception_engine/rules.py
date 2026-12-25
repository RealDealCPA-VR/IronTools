"""JSON rule DSL: match errors → severity, tags and remediation id.

Rule file::

    {"version": 1, "rules": [
      {"id": "R1", "description": "...", "severity": "high", "tags": ["http"],
       "remediation": "http_429",
       "when": {"all": [{"type": ["HTTPError", "RateLimitError"]},
                        {"message": {"regex": "429|Too Many Requests", "flags": "i"}},
                        {"not": {"source": "staging"}}]}}]}

Leaf predicates:

- ``{"type": "KeyError"}`` / ``{"type": [..]}`` / ``{"type": {"regex": ".*Timeout"}}`` – exception
  type (short or fully qualified name).
- ``{"cause_type": ...}`` – any exception earlier in the chain.
- ``{"message": "regex"}`` or ``{"message": {<op>: value}}``; ``{"template": ...}`` likewise.
- ``{"frame": {"module": rx, "function": rx, "file": rx, "position": "any|innermost"}}``.
- ``{"source": ...}``, ``{"fingerprint": "prefix"}``, ``{"class": "file_not_found"}``.
- ``{"field": "context.status_code", <op>: value}`` with ops ``eq ne in not_in regex contains
  gt gte lt lte exists startswith endswith``.
- ``{"always": true}``.

Combinators: ``{"all": [...]}``, ``{"any": [...]}``, ``{"not": {...}}``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from .models import SEVERITIES, Cluster, ErrorEvent, severity_rank
from .normalize import annotate, frame_module, template_to_regex
from .remediation import CLASS_BY_ID, classify

OPS = {"eq", "ne", "in", "not_in", "regex", "contains", "gt", "gte", "lt", "lte", "exists", "startswith",
       "endswith", "flags"}
LEAVES = {"type", "cause_type", "message", "template", "frame", "source", "fingerprint", "class", "field",
          "always"}


class RuleError(ValueError):
    """Raised for malformed rules."""


@lru_cache(maxsize=2048)
def _rx(pattern: str, flags: str = "") -> re.Pattern[str]:
    f = re.S
    if "i" in flags:
        f |= re.I
    if "m" in flags:
        f |= re.M
    try:
        return re.compile(pattern, f)
    except re.error as exc:
        raise RuleError(f"invalid regex {pattern!r}: {exc}") from exc


# --------------------------------------------------------------------------------------
# event view
# --------------------------------------------------------------------------------------
def event_view(event: ErrorEvent) -> dict[str, Any]:
    """A plain dict view of an event used by ``field`` lookups."""
    if not event.fingerprint:
        annotate(event)
    fc = classify(event)
    return {
        "type": event.exc_type,
        "short_type": event.exception.short_type,
        "message": event.message,
        "template": event.template,
        "source": event.source,
        "location": event.location,
        "fingerprint": event.fingerprint,
        "stack_signature": event.stack_signature,
        "class": fc.id if fc else None,
        "ts": event.ts,
        "context": event.context,
        "frames": [dict(f.to_dict(), module=frame_module(f)) for f in event.frames],
        "chain": [{"type": c.exc_type, "message": c.message} for c in event.chain],
    }


def _lookup(view: Any, dotted: str) -> tuple[bool, Any]:
    cur = view
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and re.fullmatch(r"-?\d+", part) and -len(cur) <= int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


def _cmp(a: Any, b: Any, op: str) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return False
    try:
        if op == "gt":
            return float(a) > float(b)
        if op == "gte":
            return float(a) >= float(b)
        if op == "lt":
            return float(a) < float(b)
        if op == "lte":
            return float(a) <= float(b)
    except (TypeError, ValueError):
        return False
    raise RuleError(f"unknown comparison {op}")


def _eq_match(value: Any, arg: Any) -> bool:
    if isinstance(value, bool) != isinstance(arg, bool):
        return False
    if value == arg:
        return True
    return isinstance(arg, str) and value is not None and not isinstance(value, bool) and str(value) == arg


def _in_match(value: Any, item: Any) -> bool:
    if isinstance(value, bool) != isinstance(item, bool):
        return False
    if value == item:
        return True
    return value is not None and item is not None and not isinstance(value, bool) and str(value) == str(item)


def apply_ops(present: bool, value: Any, spec: dict[str, Any]) -> bool:
    """Apply every operator in ``spec`` to ``value``; all must hold."""
    flags = str(spec.get("flags", ""))
    for op, arg in spec.items():
        if op == "flags":
            continue
        if op == "exists":
            if bool(arg) != present:
                return False
            continue
        if not present:
            return False
        if op == "eq":
            if not _eq_match(value, arg):
                return False
        elif op == "ne":
            if _eq_match(value, arg):
                return False
        elif op == "in":
            if not isinstance(arg, (list, tuple, set)):
                raise RuleError(f"operator 'in' requires a list, got {type(arg).__name__}")
            if not any(_in_match(value, x) for x in arg):
                return False
        elif op == "not_in":
            if not isinstance(arg, (list, tuple, set)):
                raise RuleError(f"operator 'not_in' requires a list, got {type(arg).__name__}")
            if any(_in_match(value, x) for x in arg):
                return False
        elif op == "regex":
            if value is None or not _rx(str(arg), flags).search(str(value)):
                return False
        elif op == "contains":
            if value is None:
                return False
            if isinstance(value, (list, tuple, dict)):
                if arg not in value:
                    return False
            elif str(arg) not in str(value):
                return False
        elif op == "startswith":
            if value is None or not str(value).startswith(str(arg)):
                return False
        elif op == "endswith":
            if value is None or not str(value).endswith(str(arg)):
                return False
        elif op in ("gt", "gte", "lt", "lte"):
            if not _cmp(value, arg, op):
                return False
        else:
            raise RuleError(f"unknown operator {op!r}")
    return True


def _type_matches(actual: str, spec: Any) -> bool:
    short = actual.rsplit(".", 1)[-1]
    if isinstance(spec, str):
        return spec in (actual, short)
    if isinstance(spec, list):
        return any(_type_matches(actual, s) for s in spec)
    if isinstance(spec, dict):
        return apply_ops(True, actual, spec) or apply_ops(True, short, spec)
    raise RuleError(f"bad type spec {spec!r}")


def _text_matches(value: str, spec: Any) -> bool:
    if isinstance(spec, str):
        return bool(_rx(spec).search(value))
    if isinstance(spec, list):
        return any(_text_matches(value, s) for s in spec)
    if isinstance(spec, dict):
        return apply_ops(True, value, spec)
    raise RuleError(f"bad text spec {spec!r}")


def _eq_or_ops(value: Any, spec: Any) -> bool:
    if isinstance(spec, dict):
        return apply_ops(value is not None, value, spec)
    if isinstance(spec, list):
        return value in spec
    return value == spec


def evaluate(cond: Any, view: dict[str, Any]) -> bool:
    """Evaluate a condition against an ``event_view``."""
    if not isinstance(cond, dict) or not cond:
        raise RuleError(f"condition must be a non-empty object, got {cond!r}")
    if "all" in cond:
        return all(evaluate(c, view) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, view) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], view)
    results = []
    for key, spec in cond.items():
        if key in OPS:
            continue  # belongs to a "field" leaf
        if key == "always":
            results.append(bool(spec))
        elif key == "type":
            results.append(_type_matches(view["type"], spec))
        elif key == "cause_type":
            results.append(any(_type_matches(c["type"], spec) for c in view["chain"]))
        elif key in ("message", "template"):
            results.append(_text_matches(view[key] or "", spec))
        elif key == "source":
            results.append(_text_matches(view["source"], spec) if isinstance(spec, dict) else _eq_or_ops(view["source"], spec))
        elif key == "fingerprint":
            prefixes = spec if isinstance(spec, list) else [spec]
            results.append(any(view["fingerprint"].startswith(str(p)) for p in prefixes))
        elif key == "class":
            results.append(_eq_or_ops(view["class"], spec))
        elif key == "frame":
            results.append(_frame_matches(view["frames"], spec))
        elif key == "field":
            ops = {k: v for k, v in cond.items() if k in OPS}
            if not ops:
                ops = {"exists": True}
            present, value = _lookup(view, str(spec))
            results.append(apply_ops(present, value, ops))
        else:
            raise RuleError(f"unknown predicate {key!r}")
    return all(results)


_FRAME_KEYS = {"module", "function", "file", "position"}


def _frame_matches(frames: list[dict[str, Any]], spec: Any) -> bool:
    if not isinstance(spec, dict):
        raise RuleError("frame predicate must be an object")
    position = spec.get("position", "any")
    if position not in ("any", "innermost"):
        raise RuleError(f"frame.position must be 'any' or 'innermost', got {position!r}")
    cands = frames[-1:] if position == "innermost" else frames
    for f in cands:
        ok = True
        for k, key in (("module", "module"), ("function", "function"), ("file", "filename")):
            if k in spec and not _rx(str(spec[k])).search(str(f.get(key) or "")):
                ok = False
                break
        if ok:
            return True
    return False


def _validate_ops_dict(spec: dict[str, Any], path: str) -> None:
    if not spec:
        raise RuleError(f"{path}: operator object must not be empty")
    bad = set(spec) - OPS
    if bad:
        raise RuleError(f"{path}: unknown operator(s) {sorted(bad)}")
    if "regex" in spec:
        _rx(str(spec["regex"]), str(spec.get("flags", "")))
    for op in ("in", "not_in"):
        if op in spec and not isinstance(spec[op], (list, tuple, set)):
            raise RuleError(f"{path}.{op}: must be a list")


def validate_condition(cond: Any, path: str = "when") -> None:
    """Raise RuleError with a path if the condition is malformed."""
    if not isinstance(cond, dict) or not cond:
        raise RuleError(f"{path}: condition must be a non-empty object")
    for comb in ("all", "any"):
        if comb in cond:
            extra = sorted(set(cond) - {comb})
            if extra:
                raise RuleError(f"{path}: combinator {comb!r} cannot have sibling key(s) {extra}")
            if not isinstance(cond[comb], list) or not cond[comb]:
                raise RuleError(f"{path}.{comb}: must be a non-empty list")
            for i, c in enumerate(cond[comb]):
                validate_condition(c, f"{path}.{comb}[{i}]")
            return
    if "not" in cond:
        extra = sorted(set(cond) - {"not"})
        if extra:
            raise RuleError(f"{path}: combinator 'not' cannot have sibling key(s) {extra}")
        validate_condition(cond["not"], f"{path}.not")
        return
    unknown = set(cond) - LEAVES - OPS
    if unknown:
        raise RuleError(f"{path}: unknown predicate(s) {sorted(unknown)}")
    ops_present = {k: v for k, v in cond.items() if k in OPS}
    if ops_present and "field" not in cond:
        raise RuleError(f"{path}: operators {sorted(ops_present)} require a 'field'")
    if ops_present:
        _validate_ops_dict(ops_present, path)
    for key in ("message", "template"):
        if key not in cond:
            continue
        spec = cond[key]
        if isinstance(spec, str):
            _rx(spec)
        elif isinstance(spec, list):
            for i, item in enumerate(spec):
                if isinstance(item, str):
                    _rx(item)
                elif isinstance(item, dict):
                    _validate_ops_dict(item, f"{path}.{key}[{i}]")
                else:
                    raise RuleError(f"{path}.{key}[{i}]: bad text spec {item!r}")
        elif isinstance(spec, dict):
            _validate_ops_dict(spec, f"{path}.{key}")
        else:
            raise RuleError(f"{path}.{key}: bad text spec {spec!r}")
    for key in ("type", "cause_type"):
        if key not in cond:
            continue
        spec = cond[key]
        if isinstance(spec, dict):
            _validate_ops_dict(spec, f"{path}.{key}")
        elif isinstance(spec, list):
            for i, item in enumerate(spec):
                if isinstance(item, dict):
                    _validate_ops_dict(item, f"{path}.{key}[{i}]")
                elif not isinstance(item, str):
                    raise RuleError(f"{path}.{key}[{i}]: bad type spec {item!r}")
        elif not isinstance(spec, str):
            raise RuleError(f"{path}.{key}: bad type spec {spec!r}")
    if "source" in cond and isinstance(cond["source"], dict):
        _validate_ops_dict(cond["source"], f"{path}.source")
    if "frame" in cond:
        fspec = cond["frame"]
        if not isinstance(fspec, dict) or not fspec:
            raise RuleError(f"{path}.frame: must be a non-empty object")
        bad_f = set(fspec) - _FRAME_KEYS
        if bad_f:
            raise RuleError(f"{path}.frame: unknown key(s) {sorted(bad_f)}")
        if "position" in fspec and fspec["position"] not in ("any", "innermost"):
            raise RuleError(f"{path}.frame.position: must be 'any' or 'innermost'")
        for fk in ("module", "function", "file"):
            if fk in fspec:
                _rx(str(fspec[fk]))
    if "class" in cond:
        cspec = cond["class"]
        if isinstance(cspec, str):
            if cspec not in CLASS_BY_ID:
                raise RuleError(f"{path}.class: unknown remediation class {cspec!r}")
        elif isinstance(cspec, list):
            for item in cspec:
                if not isinstance(item, str) or item not in CLASS_BY_ID:
                    raise RuleError(f"{path}.class: unknown remediation class {item!r}")
        elif isinstance(cspec, dict):
            _validate_ops_dict(cspec, f"{path}.class")
        else:
            raise RuleError(f"{path}.class: bad class spec {cspec!r}")


# --------------------------------------------------------------------------------------
# rules and rule sets
# --------------------------------------------------------------------------------------
@dataclass
class Rule:
    id: str
    when: dict[str, Any]
    severity: str = "medium"
    description: str = ""
    tags: list[str] = field(default_factory=list)
    remediation: str | None = None
    enabled: bool = True
    meta: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not self.id:
            raise RuleError("rule without id")
        if self.severity not in SEVERITIES:
            raise RuleError(f"rule {self.id}: severity must be one of {SEVERITIES}")
        validate_condition(self.when, f"rules[{self.id}].when")

    def matches(self, event_or_view: ErrorEvent | dict[str, Any]) -> bool:
        view = event_view(event_or_view) if isinstance(event_or_view, ErrorEvent) else event_or_view
        return self.enabled and evaluate(self.when, view)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "description": self.description, "severity": self.severity,
                             "tags": self.tags, "remediation": self.remediation, "when": self.when}
        if not self.enabled:
            d["enabled"] = False
        if self.meta:
            d["meta"] = self.meta
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Rule":
        if not isinstance(d, dict):
            raise RuleError(f"rule must be an object, got {type(d).__name__}")
        if "when" not in d:
            raise RuleError(f"rule {d.get('id')!r} has no 'when' condition")
        raw_tags = d.get("tags", [])
        if not isinstance(raw_tags, list):
            raise RuleError(f"rule {d.get('id')!r}: 'tags' must be a list")
        raw_meta = d.get("meta", {})
        if not isinstance(raw_meta, dict):
            raise RuleError(f"rule {d.get('id')!r}: 'meta' must be an object")
        r = cls(id=str(d.get("id", "")), when=d["when"], severity=str(d.get("severity", "medium")).lower(),
                description=str(d.get("description", "")), tags=[str(t) for t in raw_tags],
                remediation=d.get("remediation"), enabled=bool(d.get("enabled", True)),
                meta=dict(raw_meta))
        r.validate()
        return r


@dataclass
class RuleMatch:
    rule: Rule
    event: ErrorEvent

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule.id, "severity": self.rule.severity, "tags": self.rule.tags,
                "remediation": self.rule.remediation, "description": self.rule.description,
                "fingerprint": self.event.fingerprint, "exc_type": self.event.exc_type,
                "message": self.event.message[:300], "location": self.event.location}


class RuleSet:
    def __init__(self, rules: Iterable[Rule] = ()) -> None:
        self.rules: list[Rule] = list(rules)
        ids = [r.id for r in self.rules]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise RuleError(f"duplicate rule ids: {dupes}")

    def __len__(self) -> int:
        return len(self.rules)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | list[Any]) -> "RuleSet":
        if isinstance(d, dict):
            items = d.get("rules", [])
        elif isinstance(d, list):
            items = d
        else:
            raise RuleError(f"rule set must be an object or list, got {type(d).__name__}")
        if not isinstance(items, list):
            raise RuleError(f"'rules' must be a list, got {type(items).__name__}")
        return cls(Rule.from_dict(r) for r in items)

    @classmethod
    def load(cls, path: str | Path) -> "RuleSet":
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise RuleError(f"{path}: invalid JSON: {exc}") from exc
        return cls.from_dict(data)

    def to_dict(self) -> dict[str, Any]:
        return {"version": 1, "rules": [r.to_dict() for r in self.rules]}

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")

    def match(self, event: ErrorEvent) -> list[RuleMatch]:
        """All matching rules, most severe first (ties keep file order)."""
        view = event_view(event)
        hits = [RuleMatch(r, event) for r in self.rules if r.matches(view)]
        return sorted(hits, key=lambda m: -severity_rank(m.rule.severity))

    def merge(self, other: "RuleSet") -> "RuleSet":
        """Rules of ``self`` plus rules of ``other`` whose ids are new."""
        have = {r.id for r in self.rules}
        return RuleSet([*self.rules, *(r for r in other.rules if r.id not in have)])


# --------------------------------------------------------------------------------------
# generation
# --------------------------------------------------------------------------------------
def _bump(sev: str, steps: int) -> str:
    return SEVERITIES[min(len(SEVERITIES) - 1, severity_rank(sev) + steps)]


def rule_from_cluster(cluster: Cluster) -> Rule:
    """Derive a precise rule (type + message shape + location) from a cluster."""
    ex = cluster.examples[0] if cluster.examples else None
    fc = classify(ex) if ex else None
    conds: list[dict[str, Any]] = [{"type": cluster.short_type}]
    if cluster.template:
        conds.append({"message": {"regex": template_to_regex(cluster.template)}})
    if ex is not None and ex.frames:
        inner = ex.frames[-1]
        conds.append({"frame": {"module": "^" + re.escape(frame_module(inner)) + "$",
                                "function": "^" + re.escape(inner.function) + "$", "position": "innermost"}})
    elif ex is not None and ex.context.get("tool"):
        conds.append({"field": "context.tool", "eq": ex.context["tool"]})
    elif ex is not None and ex.context.get("logger"):
        conds.append({"field": "context.logger", "eq": ex.context["logger"]})
    severity = fc.severity if fc else "medium"
    if cluster.count >= 50:
        severity = _bump(severity, 1)
    tags = sorted({*(fc.tags if fc else ()), "generated", *(t for s in cluster.sources[:3] if (t := s.split(":")[0]))})
    rule = Rule(
        id=f"EE-{cluster.fingerprint[:10]}",
        when={"all": conds},
        severity=severity,
        description=f"{cluster.exc_type}: {cluster.template[:120]}",
        tags=tags,
        remediation=fc.id if fc else None,
        meta={"generated_from": cluster.fingerprint, "count": cluster.count},
    )
    rule.validate()
    return rule


def class_rules() -> RuleSet:
    """Generic, broader rules: one per knowledge-base class."""
    rules = []
    for fc in CLASS_BY_ID.values():
        rules.append(Rule(id=f"EE-class-{fc.id}", when={"class": fc.id}, severity=fc.severity,
                          description=f"Any {fc.title.lower()} failure", tags=sorted({*fc.tags, "class"}),
                          remediation=fc.id))
    return RuleSet(rules)


def generate_rules(clusters: Iterable[Cluster], min_count: int = 1, include_class_rules: bool = False) -> RuleSet:
    rules = [rule_from_cluster(c) for c in clusters if c.count >= min_count]
    rs = RuleSet(rules)
    if include_class_rules:
        rs = rs.merge(class_rules())
    return rs


# --------------------------------------------------------------------------------------
# harness
# --------------------------------------------------------------------------------------
@dataclass
class CaseResult:
    name: str
    passed: bool
    matched: list[str]
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "matched": self.matched, "detail": self.detail}


def _case_event(case: dict[str, Any]) -> ErrorEvent:
    from .parsers import parse_string  # local import to avoid a cycle

    if "text" in case:
        events = parse_string(str(case["text"]), source=case.get("source"))
        if not events:
            raise RuleError(f"case {case.get('name')!r}: text contains no error")
        return events[0]
    err = case.get("error")
    if not isinstance(err, dict):
        raise RuleError(f"case {case.get('name')!r}: needs 'error' object or 'text'")
    ev = ErrorEvent.from_dict(err)
    annotate(ev)
    return ev


def run_cases(ruleset: RuleSet, cases: list[dict[str, Any]]) -> list[CaseResult]:
    """Run rule test cases: ``expect`` ids (subset unless ``exact``), ``expect_none``, ``expect_severity``."""
    out = []
    for i, case in enumerate(cases):
        if not isinstance(case, dict):
            out.append(CaseResult(f"case-{i + 1}", False, [], f"case must be an object, got {type(case).__name__}"))
            continue
        name = str(case.get("name", f"case-{i + 1}"))
        try:
            ev = _case_event(case)
        except RuleError as exc:
            out.append(CaseResult(name, False, [], str(exc)))
            continue
        matches = ruleset.match(ev)
        ids = [m.rule.id for m in matches]
        problems = []
        expect = case.get("expect", [])
        if isinstance(expect, str):
            expect = [expect]
        missing = [e for e in expect if e not in ids]
        if missing:
            problems.append(f"expected {missing} to match")
        if case.get("exact") and set(ids) != set(expect):
            problems.append(f"unexpected matches {sorted(set(ids) - set(expect))}")
        for bad in case.get("expect_not", []):
            if bad in ids:
                problems.append(f"{bad} should not match")
        if case.get("expect_none") and ids:
            problems.append(f"expected no match, got {ids}")
        if "expect_severity" in case:
            top = matches[0].rule.severity if matches else None
            if top != case["expect_severity"]:
                problems.append(f"expected top severity {case['expect_severity']!r}, got {top!r}")
        if "expect_remediation" in case:
            rem = matches[0].rule.remediation if matches else None
            if rem != case["expect_remediation"]:
                problems.append(f"expected remediation {case['expect_remediation']!r}, got {rem!r}")
        out.append(CaseResult(name, not problems, ids, "; ".join(problems)))
    return out


def self_test(ruleset: RuleSet, clusters: Iterable[Cluster]) -> list[CaseResult]:
    """Every generated rule must match the examples of the cluster it was generated from."""
    by_fp = {c.fingerprint: c for c in clusters}
    out = []
    for rule in ruleset.rules:
        fp = rule.meta.get("generated_from")
        if not fp or fp not in by_fp:
            continue
        c = by_fp[fp]
        misses = [e.location for e in c.examples if not rule.matches(e)]
        out.append(CaseResult(f"{rule.id} ⊇ cluster {fp}", not misses, [rule.id] if not misses else [],
                              f"did not match {misses}" if misses else ""))
    return out
