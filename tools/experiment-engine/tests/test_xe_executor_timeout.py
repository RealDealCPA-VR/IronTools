from __future__ import annotations

from pathlib import Path

from experiment_engine.executor import Executor
from test_xe_executor import unit


def test_hang_alone_is_killed_and_pool_restarted(tmp_path):
    ex = Executor("process", workers=2, grace=0.5)
    results = ex.run([unit(tmp_path, "hang", timeout=0.4), unit(tmp_path, "good_sort")])
    by = {r["candidate"]: r["records"] for r in results}
    assert all(r["error_kind"] == "timeout" and "budget" in r["error"] for r in by["hang"])
    assert all(r["correct"] for r in by["good_sort"])
    assert ex.restarts == 1 and ex.crashes == 0
