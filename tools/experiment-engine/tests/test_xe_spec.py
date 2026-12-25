from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from experiment_engine import SpecError, hash_value, load_experiment, materialize_cases, parse_experiment, validate

HERE = Path(__file__).resolve().parent


def minimal(**over):
    data = {"name": "t", "candidates": [{"name": "a", "callable": "xe_candidates:good_sort"}],
            "benchmark": {"cases": [{"id": "x", "input": [2, 1], "expected": [1, 2]}]}}
    data.update(over)
    return data


def test_defaults_and_resolution():
    exp = parse_experiment(minimal(), HERE)
    assert exp.trials == 5 and exp.warmup == 1 and exp.selection.mode == "lexicographic"
    assert [m.name for m in exp.metrics][0] == "correctness"
    assert exp.selection.objectives[0].metric == "wall_time"
    c = exp.candidates[0]
    assert c.kind == "python" and c.paths == [str(HERE)]
    assert validate(exp) == [] and validate(exp, deep=True) == []


def test_command_candidate_string_and_options(tmp_path):
    exp = parse_experiment(minimal(candidates=[
        {"name": "cmd", "command": "python tool.py --fast", "input": "file", "parse": "json", "env": {"X": 1}}]), tmp_path)
    c = exp.candidates[0]
    assert c.kind == "command" and c.command == ["python", "tool.py", "--fast"]
    assert c.env == {"X": "1"} and c.input == "file" and c.parse == "json"


def test_metrics_and_objectives_parsing():
    exp = parse_experiment(minimal(metrics=["wall_time", {"name": "len", "function": "xe_candidates:length_metric",
                                                           "goal": "max"}],
                                   selection={"mode": "weighted", "objectives": ["wall_time", {"metric": "len", "weight": 2}]}),
                           HERE)
    assert exp.metric("len").goal == "max" and exp.metric("len").paths == [str(HERE)]
    assert exp.selection.objectives[1].goal == "max" and exp.selection.objectives[1].weight == 2
    assert validate(exp, deep=True) == []


@pytest.mark.parametrize("change,needle", [
    ({"candidates": []}, "no candidates"),
    ({"candidates": [{"name": "a", "callable": "x:y"}, {"name": "a", "callable": "x:z"}]}, "duplicate candidate"),
    ({"candidates": [{"name": "a", "callable": "nocolon"}]}, "module:function"),
    ({"candidates": [{"name": "a", "callable": "x:y", "call": "weird"}]}, "call must be"),
    ({"candidates": [{"name": "a", "command": ["x"], "input": "pigeon"}]}, "input must be"),
    ({"candidates": [{"name": "a", "command": ["x"], "output": "file"}]}, "output_file"),
    ({"benchmark": {}}, "no cases"),
    ({"benchmark": {"cases": [{"input": 1}], "compare": "fuzzy"}}, "compare mode"),
    ({"metrics": ["bogus"]}, "unknown metric"),
    ({"selection": {"objectives": [{"metric": "cpu_time"}]}, "metrics": ["wall_time"]}, "not in metrics"),
    ({"selection": {"mode": "vibes"}}, "selection mode"),
    ({"selection": {"correctness_threshold": 2}}, "correctness_threshold"),
    ({"selection": {"alpha": 0}}, "alpha"),
    ({"trials": 0}, "trials"),
    ({"timeout": 0}, "timeout"),
    ({"execution": {"mode": "gpu"}}, "execution mode"),
    ({"tournament": {"enabled": True, "keep": 1.5}}, "tournament.keep"),
])
def test_validation_errors(change, needle):
    exp = parse_experiment(minimal(**change), HERE)
    problems = validate(exp)
    assert any(needle in p for p in problems), problems


def test_structural_errors():
    with pytest.raises(SpecError, match="either"):
        parse_experiment(minimal(candidates=[{"name": "a", "callable": "x:y", "command": ["z"]}]), HERE)
    with pytest.raises(SpecError, match="needs"):
        parse_experiment(minimal(candidates=[{"name": "a"}]), HERE)
    with pytest.raises(SpecError, match="input"):
        parse_experiment(minimal(benchmark={"cases": [{"expected": 1}]}), HERE)
    with pytest.raises(SpecError, match="not found"):
        load_experiment(HERE / "nope.json")


def test_deep_validation_reports_import_errors():
    exp = parse_experiment(minimal(candidates=[{"name": "a", "callable": "xe_candidates:does_not_exist"}]), HERE)
    assert validate(exp) == []
    assert any("cannot import" in p for p in validate(exp, deep=True))


def test_cases_from_file_and_generator(tmp_path):
    (tmp_path / "cases.jsonl").write_text('# c\n{"id": "f1", "input": [3, 1]}\n', encoding="utf-8")
    (tmp_path / "cases.json").write_text('[{"id": "j1", "input": [9]}]', encoding="utf-8")
    exp = parse_experiment(minimal(benchmark={"cases": [{"input": [1]}], "cases_file": "cases.jsonl",
                                              "generator": "xe_candidates:make_cases", "generator_args": {"n": 2},
                                              "path": str(HERE)}), tmp_path)
    cases = materialize_cases(exp)
    assert [c.id for c in cases] == ["case-000", "f1", "c0", "c1"]
    assert not cases[1].has_expected and cases[0].input == [1]
    assert materialize_cases(exp)[2].input == cases[2].input  # seeded
    exp2 = parse_experiment(minimal(benchmark={"cases_file": "cases.json"}), tmp_path)
    assert materialize_cases(exp2)[0].id == "j1"
    dup = parse_experiment(minimal(benchmark={"cases": [{"id": "a", "input": 1}, {"id": "a", "input": 2}]}), tmp_path)
    with pytest.raises(SpecError, match="duplicate case"):
        materialize_cases(dup)


def test_hash_is_canonical():
    assert hash_value({"a": 1, "b": [1, 2]}) == hash_value({"b": [1, 2], "a": 1})
    assert hash_value([1, 2]) != hash_value([2, 1])
    assert len(hash_value("x")) == 16


def test_toml_and_json_loading(tmp_path):
    toml = tmp_path / "exp.toml"
    toml.write_text(f"""
name = "toml-exp"
trials = 3
[[candidates]]
name = "a"
callable = "xe_candidates:good_sort"
path = "{HERE.as_posix()}"
[benchmark]
cases = [{{ id = "x", input = [2, 1], expected = [1, 2] }}]
[selection]
objectives = [{{ metric = "wall_time" }}]
""", encoding="utf-8")
    if sys.version_info >= (3, 11):
        exp = load_experiment(toml)
        assert exp.name == "toml-exp" and exp.trials == 3 and validate(exp, deep=True) == []
    else:  # no tomllib: a clear error pointing at JSON
        with pytest.raises(SpecError, match="Python 3.11"):
            load_experiment(toml)
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(SpecError, match="invalid JSON"):
        load_experiment(bad)
    js = tmp_path / "e.json"
    js.write_text(json.dumps(minimal(name="j")), encoding="utf-8")
    assert load_experiment(js).source == str(js)
