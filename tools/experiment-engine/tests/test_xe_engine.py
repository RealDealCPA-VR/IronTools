from __future__ import annotations

import copy
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from experiment_engine import (
    Engine,
    compare_results,
    leaderboard,
    load_experiment,
    load_results,
    parse_experiment,
    render_html,
    render_markdown,
    run_experiment,
    save_results,
)
from experiment_engine.spec import SpecError

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parent / "examples"


@pytest.fixture(scope="module")
def invoice_results():
    return run_experiment(EXAMPLES / "invoice_parser" / "experiment.json", trials=6, warmup=1)


def test_invoice_example_gates_out_buggy_parser(invoice_results):
    d = invoice_results["decision"]
    assert not d["gate"]["buggy"]["passed"] and d["gate"]["buggy"]["rate"] == pytest.approx(0.8)
    assert d["gate"]["regex"]["passed"] and d["gate"]["split"]["passed"]
    assert d["status"] in ("winner", "tie") and d["ranking"][-1] == "buggy"
    if d["status"] == "winner":
        assert d["winner"] in ("regex", "split")
    assert invoice_results["input_integrity"] is True
    assert set(invoice_results["input_hashes"]) == {f"line-{i:02d}" for i in range(15)}
    fp = invoice_results["fingerprint"]
    assert fp["python"] and fp["cpu_count"] and "host_id" in fp
    s = invoice_results["summaries"]["regex"]
    assert s["trials"] == 90 and s["correct"] == 90 and "description_chars" in s["metrics"]


def test_results_roundtrip_and_reports(invoice_results, tmp_path):
    path = tmp_path / "r.json"
    save_results(invoice_results, path)
    text = path.read_text(encoding="utf-8")
    assert "NaN" not in text
    back = load_results(path)
    assert back["decision"]["ranking"] == invoice_results["decision"]["ranking"]
    md = render_markdown(back)
    assert "## Leaderboard" in md and "gated out" in md and "## Reproducibility" in md and "line-13" in md
    html = render_html(back)
    assert html.startswith("<!DOCTYPE html>") and "<script" not in html
    for svg in re.findall(r"<svg.*?</svg>", html, re.S):
        ET.fromstring(svg)
    rows = leaderboard(back)
    assert rows[-1]["candidate"] == "buggy" and rows[-1]["status"] == "gated out"
    with pytest.raises(ValueError):
        bad = tmp_path / "bad.json"
        bad.write_text("{}", encoding="utf-8")
        load_results(bad)
    with pytest.raises(FileNotFoundError):
        load_results(tmp_path / "missing.json")


def test_compare_identical_and_regression(invoice_results):
    same = compare_results(invoice_results, invoice_results)
    assert not same["regressions"] and not same["improvements"] and not same["winner_changed"]
    assert same["comparable_cases"] == 15 and not same["mismatched_inputs"]
    slower = copy.deepcopy(invoice_results)
    for r in slower["records"]:
        if r["candidate"] == "regex" and r["ok"]:
            r["metrics"]["wall_time"] *= 3
    cmp = compare_results(invoice_results, slower)
    reg = [(r["candidate"], r["metric"]) for r in cmp["regressions"]]
    assert ("regex", "wall_time") in reg and all(c == "regex" for c, _ in reg)
    changed = copy.deepcopy(invoice_results)
    changed["input_hashes"]["line-00"] = "deadbeef"
    changed["fingerprint"]["python"] = "0.0.1"
    cmp2 = compare_results(invoice_results, changed)
    assert cmp2["mismatched_inputs"] == ["line-00"] and "python" in cmp2["environment_changes"]


def test_sorting_tournament_saves_trials():
    exp = load_experiment(EXAMPLES / "sorting" / "experiment.json")
    exp.benchmark.generator_args = {"sizes": [30, 200]}
    exp.trials, exp.warmup = 4, 0
    exp.tournament.enabled = True
    exp.tournament.rounds = 3
    res = Engine(exp).run()
    log = res["tournament"]
    assert log[0]["candidates"] and len(log[0]["eliminated"]) == 2
    assert log[-1]["saved_fraction"] > 0.3
    d = res["decision"]
    assert d["ranking"][0] in ("builtin_sorted", "heap_sort")
    assert "insertion_sort" in res["eliminated"]
    assert len(d["ranking"]) == 5


def test_external_command_example_on_this_platform():
    exp = load_experiment(EXAMPLES / "external_command" / "experiment.json")
    exp.trials, exp.warmup = 2, 0
    exp.benchmark.generator_args = {"n": 2}
    res = Engine(exp).run()
    g = res["decision"]["gate"]
    assert all(g[c]["passed"] for c in ("counter_inproc", "dict_inproc", "cli_stdin", "cli_file")), g
    assert res["decision"]["ranking"][0] in ("counter_inproc", "dict_inproc")
    mem = res["summaries"]["cli_stdin"]["metrics"].get("peak_memory", {})
    assert mem.get("total") is None or mem["total"] > 0


def test_engine_modes_and_progress(tmp_path):
    data = {"name": "mini", "trials": 3, "warmup": 0, "seed": 5,
            "candidates": [{"name": "good", "callable": "xe_candidates:good_sort"},
                           {"name": "wrong", "callable": "xe_candidates:wrong_sort"},
                           {"name": "boom", "callable": "xe_candidates:raises"}],
            "benchmark": {"generator": "xe_candidates:make_cases", "generator_args": {"n": 3},
                          "checker": "xe_candidates:sorted_checker"},
            "metrics": ["wall_time", {"name": "len", "function": "xe_candidates:length_metric", "goal": "max"}],
            "execution": {"mode": "serial"}}
    seen = []
    exp = parse_experiment(data, HERE)
    res = Engine(exp, progress=lambda u, d, t: seen.append((d, t))).run()
    assert seen[-1] == (9, 9)
    d = res["decision"]
    assert d["status"] == "winner" and d["winner"] == "good"
    assert res["summaries"]["boom"]["errors"] == {"exception": 9}
    assert res["summaries"]["good"]["metrics"]["len"]["total"] == 20 + 30 + 40
    plan = Engine(exp).plan()
    assert plan["units"] == 9 and plan["max_trials"] == 27 and len(plan["input_hashes"]) == 3
    thread = run_experiment(exp, mode="thread", trials=2, seed=5)
    assert thread["decision"]["winner"] == "good" and thread["executor"]["mode"] == "thread"


def test_invalid_experiment_refuses_to_run():
    exp = parse_experiment({"name": "x", "candidates": [], "benchmark": {"cases": [{"input": 1}]}}, HERE)
    with pytest.raises(SpecError, match="no candidates"):
        Engine(exp).run()
