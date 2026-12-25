from __future__ import annotations

import json
from pathlib import Path

import pytest

from exception_engine.models import ErrorEvent, ExceptionInfo, Frame
from exception_engine.normalize import annotate
from exception_engine.parsers import parse_file
from exception_engine.rules import (
    Rule,
    RuleError,
    RuleSet,
    apply_ops,
    class_rules,
    evaluate,
    event_view,
    generate_rules,
    run_cases,
    self_test,
    validate_condition,
)
from exception_engine.store import Store

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def ev(exc_type: str = "ValueError", msg: str = "boom", frames: list[Frame] | None = None, source: str = "app",
       context: dict | None = None, chain: list[ExceptionInfo] | None = None) -> ErrorEvent:
    return annotate(ErrorEvent(ExceptionInfo(exc_type, msg, frames or []), chain=chain or [], source=source,
                               context=context or {}))


def v(e: ErrorEvent) -> dict:
    return event_view(e)


def test_type_predicates() -> None:
    e = ev("requests.exceptions.HTTPError")
    assert evaluate({"type": "HTTPError"}, v(e))
    assert evaluate({"type": "requests.exceptions.HTTPError"}, v(e))
    assert evaluate({"type": ["KeyError", "HTTPError"]}, v(e))
    assert evaluate({"type": {"regex": "^HTTP"}}, v(e))
    assert not evaluate({"type": "KeyError"}, v(e))


def test_cause_type_and_message() -> None:
    e = ev("DbDown", "db unavailable after 3 tries", chain=[ExceptionInfo("ConnectionRefusedError", "x")])
    assert evaluate({"cause_type": "ConnectionRefusedError"}, v(e))
    assert evaluate({"message": "unavailable after \\d+"}, v(e))
    assert evaluate({"message": {"contains": "after 3"}}, v(e))
    assert evaluate({"message": {"regex": "DB UNAVAILABLE", "flags": "i"}}, v(e))
    assert not evaluate({"message": {"regex": "DB UNAVAILABLE"}}, v(e))
    assert evaluate({"template": "after <NUM> tries"}, v(e))


def test_frame_predicate_positions() -> None:
    frames = [Frame("/srv/app/main.py", 1, "main"), Frame("/srv/app/parse.py", 9, "parse_amount")]
    e = ev(frames=frames)
    assert evaluate({"frame": {"module": "app\\.parse", "function": "^parse_amount$"}}, v(e))
    assert evaluate({"frame": {"function": "main"}}, v(e))
    assert not evaluate({"frame": {"function": "main", "position": "innermost"}}, v(e))
    assert evaluate({"frame": {"file": "parse\\.py$", "position": "innermost"}}, v(e))


def test_field_ops() -> None:
    e = ev(context={"status_code": 503, "tags": ["a", "b"], "nested": {"k": "v"}, "n": "7"})
    view = v(e)
    assert evaluate({"field": "context.status_code", "eq": 503}, view)
    assert evaluate({"field": "context.status_code", "eq": "503"}, view)
    assert evaluate({"field": "context.status_code", "gte": 500, "lt": 600}, view)
    assert evaluate({"field": "context.status_code", "in": [502, 503]}, view)
    assert evaluate({"field": "context.status_code", "not_in": [429]}, view)
    assert evaluate({"field": "context.status_code", "ne": 500}, view)
    assert evaluate({"field": "context.tags", "contains": "b"}, view)
    assert evaluate({"field": "context.tags.0", "eq": "a"}, view)
    assert evaluate({"field": "context.nested.k", "startswith": "v"}, view)
    assert evaluate({"field": "context.n", "gt": 6}, view)
    assert evaluate({"field": "context.missing", "exists": False}, view)
    assert evaluate({"field": "context.nested"}, view)  # bare field = exists
    assert not evaluate({"field": "context.missing", "eq": 1}, view)
    assert not evaluate({"field": "context.nested.k", "gt": 3}, view)  # non-numeric compare is False


def test_combinators() -> None:
    e = ev("KeyError", "'sku'", source="staging")
    view = v(e)
    assert evaluate({"all": [{"type": "KeyError"}, {"not": {"source": "prod"}}]}, view)
    assert evaluate({"any": [{"type": "X"}, {"message": "sku"}]}, view)
    assert not evaluate({"all": [{"type": "KeyError"}, {"source": "staging"}, {"always": False}]}, view)
    assert evaluate({"class": "schema_drift"}, view)
    assert evaluate({"fingerprint": e.fingerprint[:4]}, view)
    assert evaluate({"source": {"regex": "^stag"}}, view)


@pytest.mark.parametrize(
    "cond",
    [
        {},
        {"all": []},
        {"bogus": 1},
        {"eq": 3},
        {"message": "("},
        {"class": "nope"},
        {"any": [{"type": "x"}, {"weird": 1}]},
    ],
)
def test_validation_errors(cond: dict) -> None:
    with pytest.raises(RuleError):
        validate_condition(cond)


def test_apply_ops_unknown_operator() -> None:
    with pytest.raises(RuleError):
        apply_ops(True, 1, {"approx": 1})


def test_rule_roundtrip_and_ordering(tmp_path: Path) -> None:
    rs = RuleSet.from_dict({"rules": [
        {"id": "low", "severity": "low", "when": {"type": "KeyError"}},
        {"id": "crit", "severity": "critical", "when": {"message": "sku"}},
        {"id": "off", "severity": "high", "enabled": False, "when": {"always": True}},
    ]})
    p = tmp_path / "r.json"
    rs.save(p)
    rs2 = RuleSet.load(p)
    hits = rs2.match(ev("KeyError", "'sku'"))
    assert [h.rule.id for h in hits] == ["crit", "low"]
    assert json.loads(p.read_text(encoding="utf-8"))["version"] == 1


def test_ruleset_errors(tmp_path: Path) -> None:
    with pytest.raises(RuleError):
        RuleSet([Rule("a", {"always": True}), Rule("a", {"always": True})])
    with pytest.raises(RuleError):
        Rule.from_dict({"id": "x", "severity": "urgent", "when": {"always": True}})
    with pytest.raises(RuleError):
        Rule.from_dict({"id": "x"})
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(RuleError):
        RuleSet.load(bad)


def test_generated_rules_match_their_clusters_only(tmp_path: Path) -> None:
    with Store() as store:
        for name in ("app.log", "partner_errors.json", "agent_run.jsonl"):
            store.add(parse_file(EXAMPLES / name))
        clusters = store.clusters(examples=5)
    rs = generate_rules(clusters)
    assert len(rs) == len(clusters)
    results = self_test(rs, clusters)
    assert results and all(r.passed for r in results)
    # each cluster's example is matched by its own generated rule
    for c in clusters:
        ids = {m.rule.id for m in rs.match(c.examples[0])}
        assert f"EE-{c.fingerprint[:10]}" in ids
    disk = next(r for r in rs.rules if r.remediation == "disk_full")
    assert disk.severity == "critical"
    assert "storage" in disk.tags
    # a different failure is not matched by the ValueError rule
    val_rule = next(r for r in rs.rules if r.description.startswith("ValueError") and "frame" in json.dumps(r.when))
    assert not val_rule.matches(ev("ValueError", "could not convert string to float: '1'",
                                   frames=[Frame("/x/other.py", 1, "zzz")]))


def test_class_rules_and_merge() -> None:
    cr = class_rules()
    assert len(cr) == 13
    hits = cr.match(ev("OSError", "[Errno 28] No space left on device"))
    assert hits[0].rule.id == "EE-class-disk_full"
    merged = RuleSet([Rule("EE-class-disk_full", {"always": False})]).merge(cr)
    assert len(merged) == 13
    assert merged.rules[0].when == {"always": False}


def test_run_cases_from_examples() -> None:
    rs = RuleSet.load(EXAMPLES / "rules" / "custom_rules.json")
    cases = json.loads((EXAMPLES / "rules" / "cases.json").read_text(encoding="utf-8"))["cases"]
    results = run_cases(rs, cases)
    assert all(r.passed for r in results), [r.to_dict() for r in results if not r.passed]


def test_run_cases_reports_failures() -> None:
    rs = RuleSet([Rule("r1", {"type": "KeyError"}, severity="low")])
    results = run_cases(rs, [
        {"name": "wrong", "error": {"exc_type": "ValueError", "message": "x"}, "expect": ["r1"]},
        {"name": "sev", "error": {"exc_type": "KeyError", "message": "x"}, "expect_severity": "high"},
        {"name": "none", "error": {"exc_type": "KeyError", "message": "x"}, "expect_none": True},
        {"name": "broken"},
        {"name": "ok", "error": {"exc_type": "KeyError", "message": "x"}, "expect": "r1", "exact": True},
    ])
    assert [r.passed for r in results] == [False, False, False, False, True]
    assert "expected ['r1'] to match" in results[0].detail


@pytest.mark.parametrize(
    "cond",
    [
        {"all": [{"type": "KeyError"}], "source": "prod"},
        {"any": [{"type": "KeyError"}], "not": {"source": "staging"}},
        {"not": {"source": "staging"}, "type": "KeyError"},
        {"frame": "bad"},
        {"frame": {}},
        {"frame": {"function": "(unclosed"}},
        {"frame": {"position": "outermost"}},
        {"frame": {"bogus": "x"}},
        {"type": {"bogus_op": 1}},
        {"type": {"regex": "(unclosed"}},
        {"message": ["ok", "(unclosed"]},
        {"source": {"regex": "(unclosed"}},
        {"class": ["disk_full", "nope"]},
        {"field": "context.x", "in": 123},
    ],
)
def test_validation_hardening(cond: dict) -> None:
    with pytest.raises(RuleError):
        validate_condition(cond)


def test_apply_ops_consistency_and_ruleset_defensive(tmp_path: Path) -> None:
    assert apply_ops(True, 503, {"eq": "503"}) is True
    assert apply_ops(True, 503, {"ne": "503"}) is False
    assert apply_ops(True, True, {"eq": 1}) is False
    assert apply_ops(True, True, {"gt": 0}) is False
    assert apply_ops(True, True, {"in": [1, 2]}) is False
    assert apply_ops(True, None, {"contains": "None"}) is False
    assert apply_ops(True, None, {"startswith": "No"}) is False
    assert apply_ops(True, None, {"endswith": "ne"}) is False
    with pytest.raises(RuleError):
        apply_ops(True, "a", {"in": "abc"})

    for bad in (42, {"rules": "not-a-list"}, {"rules": [123]}, {"rules": [{"id": "x", "when": {"always": True}, "tags": "bad"}]}):
        with pytest.raises(RuleError):
            RuleSet.from_dict(bad)  # type: ignore[arg-type]

    bom_rules = tmp_path / "bom_rules.json"
    bom_rules.write_bytes(b'\xef\xbb\xbf{"version": 1, "rules": [{"id": "r1", "when": {"type": "KeyError"}}]}')
    rs = RuleSet.load(bom_rules)
    assert len(rs) == 1

    # Non-dict case entry produces a failed CaseResult instead of crashing
    res = run_cases(rs, ["not-a-dict"])  # type: ignore[list-item]
    assert len(res) == 1 and res[0].passed is False

    # Message with leading/trailing whitespace passes self_test
    from exception_engine.models import Cluster
    padded = ev("ValueError", "  bad value 42  ")
    c = Cluster(padded.fingerprint, padded.exc_type, padded.template, padded.stack_signature, 1, examples=[padded])
    gen_rs = generate_rules([c])
    checks = self_test(gen_rs, [c])
    assert checks and all(ch.passed for ch in checks)
