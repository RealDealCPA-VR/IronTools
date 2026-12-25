from __future__ import annotations

from pathlib import Path

import pytest

from experiment_engine.executor import Executor
from experiment_engine.spec import hash_value

HERE = Path(__file__).resolve().parent


def unit(tmp_path, target, name=None, trials=2, timeout=5.0):
    data = [3, 1, 2]
    return {"candidate": {"name": name or target, "kind": "python", "target": f"xe_candidates:{target}",
                          "paths": [str(HERE)], "call": "single"},
            "case": {"id": f"k-{target}", "input": data, "expected": [1, 2, 3], "has_expected": True,
                     "input_hash": hash_value(data)},
            "trials": trials, "warmup": 0, "timeout": timeout, "seed": 0, "workdir": str(tmp_path / target),
            "measure_memory": False, "compare": {"mode": "exact"}, "checker": None, "checker_paths": [],
            "custom_metrics": []}


def test_process_mode_isolates_crashes_and_hangs(tmp_path):
    ex = Executor("process", workers=3, grace=1.0)
    units = [unit(tmp_path, "good_sort"), unit(tmp_path, "crash"), unit(tmp_path, "hang", timeout=0.5),
             unit(tmp_path, "wrong_sort"), unit(tmp_path, "inplace_sort")]
    seen = []
    results = ex.run(units, on_result=seen.append)
    by = {r["candidate"]: r["records"] for r in results}
    assert len(results) == 5 and len(seen) == 5
    assert all(r["ok"] and r["correct"] for r in by["good_sort"])
    assert all(r["ok"] and r["correct"] for r in by["inplace_sort"])
    assert all(r["error_kind"] == "crash" for r in by["crash"])
    assert all(r["error_kind"] == "timeout" for r in by["hang"])
    assert all(r["ok"] and not r["correct"] for r in by["wrong_sort"])
    assert ex.restarts >= 1 and ex.crashes == 1
    pids = {r["pid"] for r in results if r["pid"]}
    import os
    assert os.getpid() not in pids  # python candidates really ran in other processes


@pytest.mark.parametrize("mode", ["thread", "serial"])
def test_thread_and_serial_modes(tmp_path, mode):
    ex = Executor(mode, workers=2)
    results = ex.run([unit(tmp_path, "good_sort"), unit(tmp_path, "raises")])
    by = {r["candidate"]: r["records"] for r in results}
    assert all(r["correct"] for r in by["good_sort"])
    assert by["raises"][0]["error_kind"] == "exception"


def test_bad_mode():
    with pytest.raises(ValueError):
        Executor("quantum")
