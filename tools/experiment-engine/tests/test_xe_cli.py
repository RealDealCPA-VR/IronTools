from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def cli(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run([sys.executable, "-m", "experiment_engine", *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, timeout=180)


@pytest.fixture(scope="module")
def results_file(tmp_path_factory):
    out = tmp_path_factory.mktemp("xe") / "inv.results.json"
    p = cli("run", str(EXAMPLES / "invoice_parser" / "experiment.json"), "--trials", "4", "--out", str(out), "--quiet")
    assert p.returncode == 0, p.stderr
    assert "gated out" in p.stdout and "results:" in p.stdout
    return out


def test_version_and_usage():
    assert "0.1.0" in cli("--version").stdout
    assert cli().returncode == 2


def test_validate(tmp_path):
    ok = cli("validate", str(EXAMPLES / "sorting" / "experiment.json"))
    assert ok.returncode == 0 and "valid" in ok.stdout
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"name": "b", "candidates": [{"name": "a", "callable": "x:y"}],
                               "benchmark": {"cases": [{"input": 1}]}, "trials": 0}), encoding="utf-8")
    p = cli("validate", str(bad))
    assert p.returncode == 1 and "trials" in p.stdout
    js = json.loads(cli("validate", str(bad), "--json").stdout)
    assert js["valid"] is False
    assert cli("validate", str(tmp_path / "missing.json")).returncode == 1


def test_dry_run_executes_nothing():
    p = cli("run", str(EXAMPLES / "external_command" / "experiment.json"), "--dry-run", "--json")
    plan = json.loads(p.stdout)
    assert p.returncode == 0 and plan["units"] == 4 * 6 and plan["problems"] == []
    text = cli("run", str(EXAMPLES / "sorting" / "experiment.json"), "--dry-run", "--tournament")
    assert "tournament rounds" in text.stdout and "insertion_sort" in text.stdout


def test_report_leaderboard(results_file, tmp_path):
    md = cli("report", str(results_file))
    assert md.returncode == 0 and "# Experiment: invoice-line-parser-shootout" in md.stdout
    html = tmp_path / "r.html"
    assert cli("report", str(results_file), "--out", str(html)).returncode == 0
    assert "<svg" in html.read_text(encoding="utf-8")
    lb = json.loads(cli("leaderboard", str(results_file), "--json").stdout)
    assert lb[-1]["candidate"] == "buggy"
    assert "WINNER" in cli("leaderboard", str(results_file)).stdout or "tied" in cli("leaderboard", str(results_file)).stdout
    assert cli("report", str(tmp_path / "none.json")).returncode == 1


def test_compare_and_fail_on_regression(results_file, tmp_path):
    p = cli("compare", str(results_file), str(results_file))
    assert p.returncode == 0 and "unchanged" in p.stdout
    data = json.loads(results_file.read_text(encoding="utf-8"))
    for r in data["records"]:
        if r["candidate"] == "split" and r["ok"]:
            r["metrics"]["wall_time"] *= 4
    slow = tmp_path / "slow.json"
    slow.write_text(json.dumps(data), encoding="utf-8")
    reg = cli("compare", str(results_file), str(slow), "--fail-on-regression")
    assert reg.returncode == 3 and "regression" in reg.stdout
    js = json.loads(cli("compare", str(results_file), str(slow), "--json").stdout)
    assert js["regressions"][0]["candidate"] == "split"


def test_run_json_with_report(tmp_path):
    out, rep = tmp_path / "x.json", tmp_path / "x.md"
    p = cli("run", str(EXAMPLES / "invoice_parser" / "experiment.json"), "--trials", "2", "--warmup", "0",
            "--mode", "thread", "--out", str(out), "--report", str(rep), "--json")
    data = json.loads(p.stdout)
    assert data["status"] in ("winner", "tie") and "buggy" in data["ranking"]
    assert rep.read_text(encoding="utf-8").startswith("# Experiment")
