from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from objective_verifier.engine import ACHIEVED, INCONCLUSIVE, NOT_ACHIEVED, PARTIAL, verify
from objective_verifier.spec import Check, Group, SpecError, load_objective, parse_objective

PASS = {"type": "file_exists", "path": "here.txt"}
FAIL = {"type": "file_exists", "path": "missing.txt"}
ERR = {"type": "json_path", "path": "missing.json", "json_path": "$.a"}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "here.txt").write_text("x", encoding="utf-8")
    return tmp_path


def v(root: Path, checks, **kw):
    return verify({"objective": "t", "checks": checks, **kw}, root=root)


def test_all_pass_is_achieved(root: Path) -> None:
    r = v(root, [PASS, PASS])
    assert r.verdict == ACHIEVED and r.confidence == 1.0 and r.score == 1.0 and r.exit_code == 0
    assert [c.id for c in r.checks] == ["file_exists-1", "file_exists-2"]


def test_partial_and_not_achieved(root: Path) -> None:
    r = v(root, [PASS, PASS, FAIL])
    assert r.verdict == PARTIAL and r.score == pytest.approx(2 / 3, abs=1e-3) and r.exit_code == 2
    r = v(root, [PASS, FAIL, FAIL])
    assert r.verdict == NOT_ACHIEVED and r.exit_code == 1
    r = v(root, [PASS, PASS, FAIL], partial_threshold=0.9)
    assert r.verdict == NOT_ACHIEVED


def test_weights_change_score(root: Path) -> None:
    r = v(root, [dict(PASS, weight=1), dict(FAIL, weight=3)])
    assert r.score == pytest.approx(0.25) and r.verdict == NOT_ACHIEVED
    r = v(root, [dict(PASS, weight=3), dict(FAIL, weight=1)])
    assert r.score == pytest.approx(0.75) and r.verdict == PARTIAL


def test_critical_failure_forces_not_achieved(root: Path) -> None:
    r = v(root, [PASS, PASS, PASS, dict(FAIL, critical=True)])
    assert r.verdict == NOT_ACHIEVED and "critical" in r.reasons[0]


def test_any_and_not_groups(root: Path) -> None:
    assert v(root, {"any": [FAIL, PASS]}).verdict == ACHIEVED
    assert v(root, {"any": [FAIL, FAIL]}).verdict == NOT_ACHIEVED
    assert v(root, {"not": FAIL}).verdict == ACHIEVED
    assert v(root, {"not": PASS}).verdict == NOT_ACHIEVED
    assert v(root, {"all": [PASS, {"any": [ERR, PASS]}]}).verdict == ACHIEVED
    critical_not = v(root, {"all": [PASS, PASS, PASS, {"not": PASS, "critical": True}]})
    assert critical_not.verdict == NOT_ACHIEVED


def test_errors_make_inconclusive(root: Path) -> None:
    r = v(root, [PASS, ERR])
    assert r.verdict == INCONCLUSIVE and r.exit_code == 3
    assert r.coverage == pytest.approx(0.5) and r.confidence < 0.5
    assert any("could not be evaluated" in x for x in r.reasons)
    # a definite failure still decides, even with an errored sibling
    r = v(root, [FAIL, ERR])
    assert r.verdict == NOT_ACHIEVED and 0 < r.confidence < 1


def test_confidence_reflects_reliability_and_parse_confidence(root: Path) -> None:
    r = v(root, [dict(PASS, confidence=0.5)])
    assert r.verdict == ACHIEVED and r.confidence == pytest.approx(0.5)
    r = v(root, [{"type": "process_running", "name": "zz-no-such-proc", "running": False}])
    assert r.confidence == pytest.approx(0.8)


def test_spec_parsing_errors() -> None:
    with pytest.raises(SpecError):
        parse_objective({"objective": "x"})
    with pytest.raises(SpecError):
        parse_objective({"checks": {"all": []}})
    with pytest.raises(SpecError):
        parse_objective({"checks": [{"path": "x"}]})
    with pytest.raises(SpecError):
        parse_objective({"checks": [dict(PASS, weight=-1)]})
    with pytest.raises(SpecError):
        parse_objective({"checks": [PASS], "partial_threshold": 2})
    with pytest.raises(SpecError):
        parse_objective({"checks": 5})
    with pytest.raises(SpecError):
        verify({"checks": [{"type": "warp_drive"}]})


def test_ids_are_unique_and_roundtrip(tmp_path: Path) -> None:
    obj = parse_objective({"objective": "o", "vars": {"a": "1"}, "partial_threshold": 0.7,
                           "checks": {"all": [dict(PASS, id="x"), dict(PASS, id="x"), {"any": [FAIL], "weight": 2}]}})
    assert [c.id for c in obj.leaves()] == ["x", "x~2", "file_exists-3"]
    again = parse_objective(json.loads(obj.to_json()))
    assert [c.id for c in again.leaves()] == ["x", "x~2", "file_exists-3"]
    assert again.partial_threshold == 0.7 and again.vars == {"a": "1"}
    assert isinstance(again.checks, Group) and again.checks.children[2].weight == 2


def test_root_resolution_and_vars(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "build").mkdir(parents=True)
    (ws / "build" / "a.txt").write_text("x", encoding="utf-8")
    spec_dir = tmp_path / "specs"
    spec_dir.mkdir()
    spec = spec_dir / "s.json"
    spec.write_text(json.dumps({"objective": "o", "root": "../ws", "vars": {"out": "${root}/build"},
                                "checks": [{"type": "file_exists", "path": "${out}/a.txt"},
                                           {"type": "command", "argv": ["${python}", "-c", "print(1)"]}]}), encoding="utf-8")
    obj = load_objective(spec)
    assert obj.root == ws.resolve()
    assert verify(obj).verdict == ACHIEVED
    assert load_objective(spec, root=tmp_path).root == tmp_path.resolve()
    assert obj.substitute("${python}") == sys.executable
    assert obj.substitute("${env:OV_DEFINITELY_UNSET_VAR}") == ""
    bad = spec_dir / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(SpecError):
        load_objective(bad)


def test_result_serialisation(root: Path) -> None:
    r = v(root, {"all": [PASS, {"any": [FAIL, PASS], "weight": 2}]})
    d = r.to_dict()
    json.dumps(d)
    assert d["verdict"] == ACHIEVED and d["counts"] == {"pass": 2, "fail": 1, "error": 0, "skipped": 0}
    assert d["tree"]["children"][1]["kind"] == "any"


def test_verify_accepts_objective_objects(root: Path) -> None:
    obj = parse_objective({"checks": [PASS]})
    assert verify(obj, root=root).verdict == ACHIEVED
    obj2 = parse_objective({"checks": [Check("file_exists", {"path": "here.txt"}).to_dict()]}, root=root)
    assert verify(obj2).verdict == ACHIEVED
