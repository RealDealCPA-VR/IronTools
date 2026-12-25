from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from model_profiler.metrics import aggregate
from model_profiler.providers import ProviderError, http_json, load_mock_profiles
from model_profiler.routing import Weights, build_routing_table
from model_profiler.runner import RunConfig, Runner, collect_items
from model_profiler.scorers import (
    check_constraint,
    extract_answer_number,
    extract_numbers,
    score,
    validate_schema,
)
from model_profiler.stats import compare_paired, paired_bootstrap, percentile, sign_test, wilson_interval
from model_profiler.store import ItemResult, load_results

TOOL = Path(__file__).resolve().parents[1]


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "model_profiler", *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=120)


def test_scorers_hardening() -> None:
    # Answer containing an equation picks the RHS final result, not the first operand
    assert extract_answer_number("The answer is 12 + 3 = 15") == 15.0
    assert extract_answer_number("Answer: 7 (computed as 3 + 4)") == 7.0
    # Non-finite floats like 1e999 are excluded from extract_numbers
    assert extract_numbers("1e999 and 42") == [42.0]

    # validate_schema distinguishes bool vs int in enum and const
    assert validate_schema(True, {"enum": [0, 1]})
    assert validate_schema(False, {"const": 0})
    assert validate_schema(True, {"enum": [True, False]}) == []

    # strict json mode distinguishes True vs 1
    assert not score('{"a": true}', {"a": 1}, {"type": "json", "strict": True}).passed
    assert score('{"a": true}', {"a": True}, {"type": "json", "strict": True}).passed

    # normalized_exact skips empty normalized choices instead of matching at position 0
    assert not score("some random answer", "yes", {"type": "normalized_exact", "choices": ["---", "yes"]}).passed

    # regex supports multiline flag 'm'
    assert score("alpha\nbeta\ngamma", None, {"type": "regex", "pattern": "^beta$", "flags": "m"}).passed

    # ends_with handles punctuated target values cleanly
    assert check_constraint("All finished DONE!", {"type": "ends_with", "value": "DONE!"})[0]


def test_stats_and_routing_hardening(tmp_path: Path) -> None:
    # Invalid percentile / wilson inputs raise ValueError
    with pytest.raises(ValueError):
        percentile([1, 2], 120)
    with pytest.raises(ValueError):
        wilson_interval(5, 3)

    # Single-item paired comparison is never statistically significant
    diff, lo, hi, p = paired_bootstrap([1.0], [0.0])
    assert diff == 1.0 and p == 1.0
    assert compare_paired([1.0], [0.0]).significant is False

    # sign_test rejects mismatched lengths and handles large n cleanly
    with pytest.raises(ValueError):
        sign_test([1.0], [1.0, 0.0])
    wa, wb, ties, p_big = sign_test([1.0] * 1200, [0.0] * 1200)
    assert wa == 1200 and wb == 0 and ties == 0 and 0.0 <= p_big < 1e-100

    # Dead model (n_ok=0, latency=0ms) is NOT placed on Pareto front and loses tie-break to a working model
    results = [
        ItemResult(model="working", item_id="i1", category="math", ok=True, passed=False, score=0.0, latency_ms=200.0),
        ItemResult(model="dead", item_id="i1", category="math", ok=False, passed=False, score=0.0, latency_ms=0.0),
    ]
    metrics = aggregate(results)
    table = build_routing_table(metrics, min_accuracy=0.5, results=results)
    assert table.route("math") == "working"
    assert table.routes["math"].pareto == ["working"]

    # Weights.parse rejects missing '=' and negative weights
    with pytest.raises(ValueError):
        Weights.parse("quality")
    with pytest.raises(ValueError):
        Weights.parse("quality=-1")

    # save_json / save_python create missing parent directories
    nested_json = tmp_path / "a" / "b" / "routes.json"
    nested_py = tmp_path / "c" / "d" / "route.py"
    table.save_json(nested_json)
    table.save_python(nested_py)
    assert nested_json.is_file() and nested_py.is_file()


def test_providers_runner_store_and_cli_hardening(tmp_path: Path) -> None:
    # Unsupported URL scheme rejected before urllib opens file://
    with pytest.raises(ProviderError, match="unsupported URL scheme"):
        http_json("file:///etc/passwd")

    # Malformed mock profiles file raises clear ValueError
    bad_prof = tmp_path / "bad_prof.json"
    bad_prof.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        load_mock_profiles(str(bad_prof))

    # Runner validates concurrency, retries, timeout, and limit=0
    with pytest.raises(ValueError):
        Runner(RunConfig(models=["mock:swift-3b"], retries=-1))
    with pytest.raises(ValueError):
        Runner(RunConfig(models=["mock:swift-3b"], concurrency=0))
    with pytest.raises(ValueError):
        Runner(RunConfig(models=["mock:swift-3b"], timeout=0))
    assert collect_items(RunConfig(models=["mock:swift-3b"], suites=["math"], limit=0)) == []

    # load_results tolerates non-dict JSON lines alongside valid rows
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "results.jsonl").write_text(
        json.dumps(ItemResult(model="mock:swift-3b", item_id="m1", category="math", ok=True, passed=True, score=1.0).to_dict())
        + "\n123\nnull\n{broken\n",
        encoding="utf-8-sig",
    )
    loaded = load_results(run_dir)
    assert len(loaded) == 1 and loaded[0].item_id == "m1"

    # CLI missing --custom file returns exit 2 cleanly (no traceback) and report creates parent dirs
    r_miss = _cli("run", "-m", "mock:swift-3b", "--custom", str(tmp_path / "missing.jsonl"), "--dry-run")
    assert r_miss.returncode == 2 and "error:" in r_miss.stderr
    nested_rep = tmp_path / "reports" / "sub" / "out.md"
    assert _cli("report", str(run_dir), "--out", str(nested_rep)).returncode == 0
    assert nested_rep.is_file()
