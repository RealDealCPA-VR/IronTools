from __future__ import annotations

import sys
from pathlib import Path

import pytest

from experiment_engine.checking import Checker, compare_output, output_size
from experiment_engine.spec import hash_value
from experiment_engine.worker import expand_argv, failed_unit, run_unit

HERE = Path(__file__).resolve().parent


def payload(tmp_path, target=None, command=None, case_input=(3, 1, 2), expected=None, **kw):
    case_input = list(case_input) if isinstance(case_input, tuple) else case_input
    cand = {"name": "c", "kind": "python" if target else "command", "target": target, "command": command or [],
            "paths": [str(HERE)], "call": kw.pop("call", "single"), "input": kw.pop("input_mode", "stdin"),
            "output": kw.pop("output_mode", "stdout"), "parse": kw.pop("parse", "text"), "env": {}}
    p = {"candidate": cand,
         "case": {"id": "k", "input": case_input, "expected": expected if expected is not None else None,
                  "has_expected": expected is not None, "input_hash": hash_value(case_input)},
         "trials": 3, "warmup": 1, "timeout": 5.0, "seed": 1, "workdir": str(tmp_path / "w"),
         "measure_memory": True, "compare": {"mode": "exact"}, "checker": None, "checker_paths": [], "custom_metrics": []}
    p.update(kw)
    return p


def test_compare_modes():
    assert compare_output((1, 2), [1, 2], {"mode": "exact"})[0]
    assert compare_output(" a\nb  \n", "a\nb", {"mode": "text"})[0]
    assert compare_output({"a": (1,)}, {"a": [1]}, {"mode": "json"})[0]
    assert compare_output({"x": 1.0000001}, {"x": 1}, {"mode": "float", "tolerance": 1e-3})[0]
    assert not compare_output({"x": 1.1}, {"x": 1}, {"mode": "float", "tolerance": 1e-3})[0]
    assert compare_output([3, 1], [1, 3], {"mode": "unordered"})[0]
    assert compare_output("anything", 1, {"mode": "none"})[0]
    ok, why = compare_output([1], [2], {"mode": "exact"})
    assert not ok and "expected" in why
    with pytest.raises(ValueError):
        compare_output(1, 1, {"mode": "nope"})


def test_checker_variants():
    c = Checker({"mode": "exact"}, "xe_candidates:sorted_checker", [str(HERE)])
    assert c.check([2, 1], [1, 2], None, False) == (True, "not sorted")
    assert not c.check([2, 1], [2, 1], None, False)[0]
    assert Checker({"mode": "exact"}).check(1, 5, None, False) == (True, "")  # nothing to compare: ok
    boom = Checker({"mode": "exact"}, "xe_candidates:raises", [str(HERE)])
    ok, why = boom.check([1], [1], None, False)
    assert not ok and "checker raised" in why
    assert output_size("héllo") == 6 and output_size([1, 2]) == 6 and output_size(b"ab") == 2


def test_python_unit_correct_with_metrics(tmp_path):
    res = run_unit(payload(tmp_path, "xe_candidates:good_sort", expected=[1, 2, 3]))
    recs = res["records"]
    assert len(recs) == 3 and all(r["ok"] and r["correct"] for r in recs)
    m = recs[0]["metrics"]
    assert m["wall_time"] > 0 and "cpu_time" in m and m["peak_memory"] > 0 and m["output_size"] == 9
    assert recs[0]["output_preview"] == "[1, 2, 3]" and recs[0]["output_hash"] == hash_value([1, 2, 3])


def test_input_mutation_does_not_leak_between_trials(tmp_path):
    res = run_unit(payload(tmp_path, "xe_candidates:inplace_sort", expected=[1, 2, 3]))
    assert all(r["ok"] and r["correct"] and r["error_kind"] is None for r in res["records"])


def test_exceptions_and_wrong_answers(tmp_path):
    bad = run_unit(payload(tmp_path, "xe_candidates:raises", expected=[1, 2, 3]))["records"]
    assert all(not r["ok"] and r["error_kind"] == "exception" and "kaboom" in r["error"] for r in bad)
    wrong = run_unit(payload(tmp_path, "xe_candidates:wrong_sort", expected=[1, 2, 3]))["records"]
    assert all(r["ok"] and not r["correct"] and "expected" in r["detail"] for r in wrong)
    missing = run_unit(payload(tmp_path, "xe_candidates:nope"))["records"]
    assert missing[0]["error_kind"] == "import"


def test_post_hoc_timeout_in_process(tmp_path):
    p = payload(tmp_path, "xe_candidates:slow_sort", case_input=list(range(600, 0, -1)), timeout=1e-6)
    recs = run_unit(p)["records"]
    assert recs[0]["error_kind"] == "timeout" and recs[1]["error"] == "skipped after timeout"


def test_call_modes_and_seeding(tmp_path):
    assert run_unit(payload(tmp_path, "xe_candidates:add", case_input=[2, 3], expected=5, call="args"))["records"][0]["correct"]
    kw = payload(tmp_path, "xe_candidates:greet", case_input={"name": "ann", "punctuation": "?"}, expected="hi ann?",
                 call="kwargs")
    assert run_unit(kw)["records"][0]["correct"]
    a = [r["output_hash"] for r in run_unit(payload(tmp_path, "xe_candidates:roll"))["records"]]
    b = [r["output_hash"] for r in run_unit(payload(tmp_path, "xe_candidates:roll"))["records"]]
    assert a == b and len(set(a)) == 3  # same seed per (case, trial), different across trials


def test_custom_metric(tmp_path):
    p = payload(tmp_path, "xe_candidates:good_sort", custom_metrics=[
        {"name": "len", "function": "xe_candidates:length_metric", "paths": [str(HERE)]}])
    assert run_unit(p)["records"][0]["metrics"]["len"] == 3.0


ECHO = [sys.executable, "-c", "import sys, json; d = json.loads(sys.stdin.read()); print(json.dumps(sorted(d)))"]


def test_command_stdin_json(tmp_path):
    recs = run_unit(payload(tmp_path, command=ECHO, parse="json", expected=[1, 2, 3]))["records"]
    assert all(r["ok"] and r["correct"] for r in recs)
    assert recs[0]["metrics"]["wall_time"] > 0
    if sys.platform == "win32" or hasattr(__import__("os"), "wait4"):
        assert recs[0]["metrics"]["peak_memory"] > 1_000_000 and "cpu_time" in recs[0]["metrics"]


def test_command_arg_file_and_output_file(tmp_path):
    arg = [sys.executable, "-c", "import sys; print(sys.argv[1].upper())", "{input}"]
    r = run_unit(payload(tmp_path, command=arg, case_input="abc", expected="ABC", input_mode="arg"))["records"][0]
    assert r["correct"], r
    appended = [sys.executable, "-c", "import sys; print(len(sys.argv[1]))"]
    r = run_unit(payload(tmp_path, command=appended, case_input="abcd", expected="4", input_mode="arg"))["records"][0]
    assert r["correct"], r
    via_file = [sys.executable, "-c", "import sys; open(sys.argv[2], 'w').write(open(sys.argv[1]).read()[::-1])",
                "{input_file}", "{output_file}"]
    r = run_unit(payload(tmp_path, command=via_file, case_input="xyz", expected="zyx", input_mode="file",
                         output_mode="file"))["records"][0]
    assert r["correct"], r
    lines = [sys.executable, "-c", "print('a'); print(); print('b')"]
    r = run_unit(payload(tmp_path, command=lines, case_input="", expected=["a", "b"], input_mode="none",
                         parse="lines"))["records"][0]
    assert r["correct"], r


def test_command_failures(tmp_path):
    exit3 = [sys.executable, "-c", "import sys; sys.stderr.write('bad things\\n'); sys.exit(3)"]
    r = run_unit(payload(tmp_path, command=exit3))["records"][0]
    assert r["error_kind"] == "exit" and "exit code 3" in r["error"] and "bad things" in r["error"]
    notjson = [sys.executable, "-c", "print('hello')"]
    assert run_unit(payload(tmp_path, command=notjson, parse="json"))["records"][0]["error_kind"] == "parse"
    sleepy = [sys.executable, "-c", "import time; time.sleep(30)"]
    recs = run_unit(payload(tmp_path, command=sleepy, timeout=0.5, warmup=0))["records"]
    assert recs[0]["error_kind"] == "timeout" and len(recs) == 3
    missing = run_unit(payload(tmp_path, command=[str(tmp_path / "no-such-binary")]))["records"]
    assert missing[0]["error_kind"] == "launch"


def test_helpers():
    assert expand_argv(["{python}", "x{case_id}"], {"python": "py", "case_id": "7"}) == ["py", "x7"]
    p = {"candidate": {"name": "n"}, "case": {"id": "i", "input_hash": "h"}, "trials": 2}
    f = failed_unit(p, "crash", "died")
    assert len(f["records"]) == 2 and f["records"][0]["error_kind"] == "crash"
