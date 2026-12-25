"""Generated tests for skill 'back-up-configuration-file-notify-team': replay every source trace through mock tools.

Each fixture holds the parameters of one recorded run, the exact tool calls it made (with
their recorded outputs) and its outcome. The skill must make the same calls, in the same
order, with the same arguments, and return the same outcome.
"""
from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parent
FIXTURES = sorted((HERE / "fixtures").glob("*.json"))


def _load_skill():
    spec = importlib.util.spec_from_file_location('compiled_skill_back_up_configuration_file_notify_team', PACKAGE / "skill.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SKILL = _load_skill()


def _norm(value):
    return json.loads(json.dumps(value, sort_keys=True))


class MockTools:
    def __init__(self, calls):
        self.expected = list(calls)
        self.pos = 0

    def __getitem__(self, name):
        if not any(c["tool"] == name for c in self.expected):
            raise KeyError(name)
        return lambda **kwargs: self._call(name, kwargs)

    def _call(self, name, kwargs):
        assert self.pos < len(self.expected), f"unexpected extra call {name}({kwargs})"
        exp = self.expected[self.pos]
        assert exp["tool"] == name, f"call #{self.pos}: expected tool {exp['tool']}, got {name}"
        assert _norm(kwargs) == _norm(exp["args"]), f"call #{self.pos} {name}: args differ"
        self.pos += 1
        return copy.deepcopy(exp["output"])


def _case(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("fixture", FIXTURES, ids=[f.stem for f in FIXTURES])
def test_replays_source_trace(fixture):
    case = _case(fixture)
    tools = MockTools(case["calls"])
    outcome = SKILL.run(case["params"], tools)
    assert tools.pos == len(case["calls"]), "skill stopped before making every recorded call"
    if case["check_outcome"]:
        assert _norm(outcome) == _norm(case["outcome"])


def test_has_fixtures():
    assert FIXTURES, "no source-trace fixtures were generated"


def test_spec_matches_module():
    spec = json.loads((PACKAGE / "skill.json").read_text(encoding="utf-8"))
    assert spec["name"] == SKILL.NAME
    assert spec["version"] == SKILL.VERSION
    assert spec["parameters"] == SKILL.PARAMETERS
    assert spec["tools"] == SKILL.TOOLS


def test_missing_required_parameters_rejected():
    required = SKILL.PARAMETERS.get("required", [])
    if not required:
        pytest.skip("skill has no required parameters")
    with pytest.raises(SKILL.SkillError):
        SKILL.run({}, {})


def test_missing_tool_reported():
    case = _case(FIXTURES[0])
    if not case["calls"]:
        pytest.skip("first fixture makes no calls")
    with pytest.raises(SKILL.SkillError):
        SKILL.run(case["params"], {})
