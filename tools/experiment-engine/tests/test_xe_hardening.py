from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import pytest

from experiment_engine.checking import compare_output
from experiment_engine.compare import compare_results
from experiment_engine.executor import Executor
from experiment_engine.report import svg_bars, svg_boxplot
from experiment_engine.selection import normalized_samples, select
from experiment_engine.spec import Objective, SelectionSpec, SpecError, parse_experiment, validate
from experiment_engine.worker import run_unit
from test_xe_executor import unit as exec_unit
from test_xe_worker import payload as worker_payload

TOOL = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "experiment_engine", *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=180)


def test_executor_survives_broken_pool_during_submit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Real 2-worker process pool with two crashing units and three healthy units:
    # depending on scheduling, crash1 and crash2 may land in the same pool (1 restart)
    # or separate pools (2 restarts); either way both crashes are isolated and all 5 units finish.
    ex = Executor("process", workers=2, grace=1.0)
    units = [
        exec_unit(tmp_path, "crash", name="crash1"),
        exec_unit(tmp_path, "good_sort", name="g1"),
        exec_unit(tmp_path, "good_sort", name="g2"),
        exec_unit(tmp_path, "crash", name="crash2"),
        exec_unit(tmp_path, "inplace_sort", name="g3"),
    ]
    results = ex.run(units)
    assert len(results) == 5
    by = {r["candidate"]: r["records"] for r in results}
    assert set(by) == {"crash1", "crash2", "g1", "g2", "g3"}
    assert all(r["error_kind"] == "crash" for r in by["crash1"])
    assert all(r["error_kind"] == "crash" for r in by["crash2"])
    assert all(r["ok"] and r["correct"] for name in ("g1", "g2", "g3") for r in by[name])
    assert ex.crashes == 2 and ex.restarts >= 1

    # Deterministic check of the pool.submit() BrokenProcessPool recovery path:
    # simulate a pool breaking on the 2nd submit while the 1st unit is in flight and a 3rd is queued.
    det_ex = Executor("process", workers=2, grace=1.0)
    real_new_pool = det_ex._new_pool
    pool_creations = 0
    submit_breaks = 0

    class _BreakOnSecondSubmitPool:
        def __init__(self, real_pool) -> None:
            self._real = real_pool
            self._submits = 0

        def submit(self, fn, *args, **kwargs):
            nonlocal submit_breaks
            self._submits += 1
            if self._submits == 2:
                submit_breaks += 1
                raise BrokenProcessPool("simulated pool break during submit")
            return self._real.submit(fn, *args, **kwargs)

        def shutdown(self, *args, **kwargs):
            return self._real.shutdown(*args, **kwargs)

        def __getattr__(self, name: str):
            return getattr(self._real, name)

    def _wrapped_new_pool():
        nonlocal pool_creations
        pool_creations += 1
        real_pool = real_new_pool()
        return _BreakOnSecondSubmitPool(real_pool) if pool_creations == 1 else real_pool

    monkeypatch.setattr(det_ex, "_new_pool", _wrapped_new_pool)
    det_units = [
        exec_unit(tmp_path / "det_g1", "good_sort", name="g1"),
        exec_unit(tmp_path / "det_g2", "good_sort", name="g2"),
        exec_unit(tmp_path / "det_g3", "inplace_sort", name="g3"),
    ]
    det_results = det_ex.run(det_units)
    assert submit_breaks == 1 and pool_creations == 2
    assert det_ex.restarts == 1 and det_ex.crashes == 0
    assert len(det_results) == 3
    det_by = {r["candidate"]: r["records"] for r in det_results}
    assert set(det_by) == {"g1", "g2", "g3"}
    assert all(r["ok"] and r["correct"] for name in ("g1", "g2", "g3") for r in det_by[name])


def test_selection_zero_median_and_negative_metrics_and_missing_max() -> None:
    # Zero median (e.g. Windows cpu_time where fast candidate is 0.0 and slow is 0.0156)
    records = []
    for t in range(12):
        records.append({"candidate": "fast", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
                        "error": None, "error_kind": None, "detail": "", "metrics": {"cpu_time": 0.0}})
        records.append({"candidate": "slow", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
                        "error": None, "error_kind": None, "detail": "", "metrics": {"cpu_time": 0.0156}})
    ns = normalized_samples(records, "cpu_time", ["fast", "slow"])
    assert max(ns["fast"]) < min(ns["slow"])
    d = select(records, ["fast", "slow"], SelectionSpec(objectives=[Objective("cpu_time", "min")]))
    assert d.winner == "fast"

    # Negative custom metric (e.g. log-likelihood, higher is better: -2.0 beats -10.0)
    neg_records = []
    for t in range(12):
        neg_records.append({"candidate": "good", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
                            "error": None, "error_kind": None, "detail": "", "metrics": {"loglik": -2.0}})
        neg_records.append({"candidate": "bad", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
                            "error": None, "error_kind": None, "detail": "", "metrics": {"loglik": -10.0}})
    d_neg = select(neg_records, ["good", "bad"], SelectionSpec(objectives=[Objective("loglik", "max")]))
    assert d_neg.winner == "good"

    # Missing max metric must NOT rank ahead of a candidate that has a valid value
    miss_records = [
        {"candidate": "present", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
         "error": None, "error_kind": None, "detail": "", "metrics": {"wall_time": 1.0, "score": 5.0}}
        for t in range(6)
    ] + [
        {"candidate": "missing_score", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
         "error": None, "error_kind": None, "detail": "", "metrics": {"wall_time": 1.0}}
        for t in range(6)
    ]
    d_miss = select(miss_records, ["present", "missing_score"], SelectionSpec(objectives=[
        Objective("wall_time", "min"), Objective("score", "max")
    ]))
    assert d_miss.ranking[0] == "present"


def test_weighted_mode_requires_a_better_and_compare_zero_base() -> None:
    # Weighted mode: equal medians with heavy right tail on 'a' must NOT crown 'a' over 'b'
    records = []
    a_vals = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 9.0, 9.0, 9.0, 9.0]
    b_vals = [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]
    for t, (av, bv) in enumerate(zip(a_vals, b_vals)):
        records.append({"candidate": "a", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
                        "error": None, "error_kind": None, "detail": "", "metrics": {"wall_time": av}})
        records.append({"candidate": "b", "case_id": "c1", "trial": t, "round": 0, "ok": True, "correct": True,
                        "error": None, "error_kind": None, "detail": "", "metrics": {"wall_time": bv}})
    d = select(records, ["a", "b"], SelectionSpec(mode="weighted", objectives=[Objective("wall_time", "min", 1.0)]))
    assert d.winner != "a"

    # compare_results detects regression from 0.0 -> 0.5
    old = {"input_hashes": {"c1": "h"}, "fingerprint": {}, "decision": {"winner": "a", "status": "winner"},
           "records": [{"candidate": "a", "case_id": "c1", "ok": True, "correct": True, "metrics": {"cpu_time": 0.0}} for _ in range(10)]}
    new = {"input_hashes": {"c1": "h"}, "fingerprint": {}, "decision": {"winner": "a", "status": "winner"},
           "records": [{"candidate": "a", "case_id": "c1", "ok": True, "correct": True, "metrics": {"cpu_time": 0.5}} for _ in range(10)]}
    cmp = compare_results(old, new)
    assert any(r["metric"] == "cpu_time" and r["verdict"] == "regression" for r in cmp["rows"])


def test_worker_checking_spec_svg_and_cli_hardening(tmp_path: Path) -> None:
    # Command launch failure with warmup=0 records error_kind="launch" instead of crashing
    missing = run_unit(worker_payload(tmp_path, command=[str(tmp_path / "does-not-exist")], warmup=0))["records"]
    assert len(missing) == 3 and all(r["error_kind"] == "launch" for r in missing)

    # Command with output="file" that forgets to write output_file records error_kind="output"
    noop = [sys.executable, "-c", "pass", "{output_file}"]
    res = run_unit(worker_payload(tmp_path, command=noop, output_mode="file", warmup=0))["records"]
    assert res[0]["error_kind"] == "output" and not res[0]["ok"]

    # Checking distinguishes bool vs int in exact, json, and float modes
    assert not compare_output(True, 1, {"mode": "exact"})[0]
    assert not compare_output(False, 0, {"mode": "json"})[0]
    assert not compare_output(True, 1, {"mode": "float", "tolerance": 1e-9})[0]
    assert compare_output(True, True, {"mode": "float", "tolerance": 1e-9})[0]

    # Spec parsing raises SpecError on bad types and preserves quotes cleanly in string commands
    with pytest.raises(SpecError):
        parse_experiment({"candidates": "not-a-list", "benchmark": {"cases": [{"input": 1}]}}, HERE)
    with pytest.raises(SpecError):
        parse_experiment({"candidates": [], "benchmark": {"cases": [{"input": 1}]}, "trials": True}, HERE)
    exp = parse_experiment({
        "candidates": [{"name": "c", "command": '{python} -c "print(1)"'}],
        "benchmark": {"cases": [{"input": 1}]},
    }, HERE)
    assert exp.candidates[0].command == ["{python}", "-c", "print(1)"]
    assert any("workers" in p for p in validate(parse_experiment({
        "candidates": [{"name": "a", "callable": "xe_candidates:good_sort"}],
        "benchmark": {"cases": [{"input": 1}]},
        "execution": {"workers": -1},
    }, HERE)))

    # SVG helpers handle zero / negative values cleanly and produce valid XML
    ET.fromstring(svg_boxplot([("a", [0.0, 0.0]), ("b", [-1.0, 0.5, 2.0])], title="zero/neg"))
    ET.fromstring(svg_bars([("a", -0.1), ("b", 0.5)], title="bars", pct=False))

    # CLI --trials 0 fails validation cleanly instead of silently ignoring 0; report creates parent dirs
    exp_file = tmp_path / "e.json"
    exp_file.write_text(json.dumps({
        "name": "cli-test",
        "candidates": [{"name": "a", "callable": "xe_candidates:good_sort", "path": str(HERE)}],
        "benchmark": {"cases": [{"id": "c1", "input": [2, 1], "expected": [1, 2]}]},
        "execution": {"mode": "serial"},
    }), encoding="utf-8")
    assert _cli("run", str(exp_file), "--trials", "0").returncode == 2
    res_file = tmp_path / "r.json"
    assert _cli("run", str(exp_file), "--trials", "2", "--warmup", "0", "--out", str(res_file), "--quiet").returncode == 0
    nested_html = tmp_path / "nested" / "dir" / "out.html"
    assert _cli("report", str(res_file), "--out", str(nested_html)).returncode == 0
    assert nested_html.is_file()
