from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    import os
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run([sys.executable, "-m", "model_profiler", *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=cwd, timeout=120)


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("cli") / "run"
    p = cli("run", "-m", "mock:swift-3b", "-m", "mock:sage-14b", "--suite", "math,reasoning,classification",
            "--limit", "8", "--out", str(out), "--seed", "1", "--quiet")
    assert p.returncode == 0, p.stderr
    assert "run " in p.stdout and "overall" in p.stdout
    return out


def test_version_and_help():
    p = cli("--version")
    assert p.returncode == 0 and "0.1.0" in p.stdout
    assert cli().returncode == 2


def test_models_mock_json():
    p = cli("models", "--json")
    data = json.loads(p.stdout)
    assert "mock:atlas-8b" in data["models"]


def test_models_unreachable_server_errors():
    p = cli("models", "--provider", "ollama", "--base-url", "http://127.0.0.1:9", "--timeout", "1")
    assert p.returncode == 1 and "error" in p.stderr


def test_suites_list_show_export(tmp_path):
    p = cli("suites", "--json")
    rows = json.loads(p.stdout)
    assert len(rows) == 8 and all(r["items"] >= 15 for r in rows)
    show = cli("suites", "--show", "code")
    assert "code-00-is_palindrome" in show.stdout
    out = tmp_path / "x.jsonl"
    exp = cli("suites", "--suite", "math", "--export", str(out))
    assert exp.returncode == 0 and len(out.read_text(encoding="utf-8").splitlines()) == 20
    custom = cli("suites", "--custom", str(EXAMPLES / "custom_suite.jsonl"), "--json")
    assert json.loads(custom.stdout)[0]["items"] >= 5


def test_run_dry_run_json():
    p = cli("run", "-m", "mock:swift-3b,mock:atlas-8b", "--suite", "math", "--limit", "4", "--dry-run", "--json")
    assert json.loads(p.stdout)["calls"] == 8


def test_run_requires_model_and_valid_spec():
    assert cli("run", "--suite", "math").returncode == 2
    bad = cli("run", "-m", "nonsense", "--dry-run")
    assert bad.returncode == 2 and "provider:model" in bad.stderr


def test_report_formats(run_dir, tmp_path):
    md = cli("report", str(run_dir))
    assert md.returncode == 0 and "## Accuracy by category" in md.stdout
    html_path = tmp_path / "r.html"
    h = cli("report", str(run_dir), "--format", "html", "--out", str(html_path))
    assert h.returncode == 0 and "<svg" in html_path.read_text(encoding="utf-8")
    js = cli("report", str(run_dir), "--format", "json", "--cost", str(EXAMPLES / "costs.json"))
    data = json.loads(js.stdout)
    assert data["metrics"] and "routing" in data
    assert any(m["total_cost"] > 0 for m in data["metrics"])
    assert cli("report", str(tmp_path / "missing")).returncode == 1


def test_route_command(run_dir, tmp_path):
    jp, pp = tmp_path / "routes.json", tmp_path / "routes_helper.py"
    p = cli("route", str(run_dir), "--weights", "quality=1,latency=0", "--out", str(jp), "--python", str(pp))
    assert p.returncode == 0 and "reasoning" in p.stdout
    assert json.loads(jp.read_text(encoding="utf-8"))["routes"]["reasoning"]["model"] == "mock:sage-14b"
    one = cli("route", str(run_dir), "--weights", "quality=1,latency=0", "--category", "reasoning")
    assert one.stdout.strip() == "mock:sage-14b"
    assert cli("route", str(run_dir), "--weights", "bogus=1").returncode == 1
    js = cli("route", str(run_dir), "--json")
    assert "routes" in json.loads(js.stdout)


def test_compare_command(run_dir):
    p = cli("compare", str(run_dir), "mock:sage-14b", "mock:swift-3b")
    assert p.returncode == 0 and "overall" in p.stdout and "verdict" in p.stdout
    js = json.loads(cli("compare", str(run_dir), "mock:sage-14b", "mock:swift-3b", "--json").stdout)
    assert js["_all"]["n"] == 24 and "verdict" in js["_all"]
    assert cli("compare", str(run_dir), "mock:sage-14b", "mock:ghost").returncode == 1


def test_run_resume_cli(tmp_path):
    out = tmp_path / "r"
    first = cli("run", "-m", "mock:atlas-8b", "--suite", "math", "--limit", "6", "--out", str(out), "--max-calls",
                "4", "--json")
    assert json.loads(first.stdout)["status"] == "partial"
    again = cli("run", "-m", "mock:atlas-8b", "--suite", "math", "--limit", "6", "--out", str(out))
    assert again.returncode == 2 and "--resume" in again.stderr
    resumed = json.loads(cli("run", "-m", "mock:atlas-8b", "--suite", "math", "--limit", "6", "--out", str(out),
                             "--resume", "--json").stdout)
    assert resumed["status"] == "complete" and resumed["skipped"] == 4 and resumed["new_results"] == 2


def test_custom_suite_and_mock_profiles(tmp_path):
    out = tmp_path / "c"
    p = cli("run", "-m", "mock:careful-2b", "--mock-profiles", str(EXAMPLES / "mock_profiles.json"),
            "--custom", str(EXAMPLES / "custom_suite.jsonl"), "--out", str(out), "--json")
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["status"] == "complete"
