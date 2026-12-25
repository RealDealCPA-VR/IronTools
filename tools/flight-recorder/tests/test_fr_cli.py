"""End-to-end CLI tests: ``python -m flight_recorder`` in a subprocess."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-m", "flight_recorder", *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=cwd or ROOT, env=env, timeout=120)


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("cli") / "store"
    proc = cli("record-demo", "--scenario", "all", "--store", str(root))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.count("recorded") == 3
    return root


def test_record_demo_to_file(tmp_path: Path) -> None:
    out = tmp_path / "one.jsonl"
    proc = cli("record-demo", "--scenario", "variant", "--out", str(out), "--json")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data[0]["run_id"] == "demo-invoice-variant" and out.exists()


def test_list_and_filters(store: Path) -> None:
    proc = cli("list", "--store", str(store))
    assert proc.returncode == 0 and "3 run(s)" in proc.stdout
    proc = cli("list", "--store", str(store), "--status", "failure", "--json")
    rows = json.loads(proc.stdout)
    assert [r["run_id"] for r in rows] == ["demo-invoice-failure"]
    proc = cli("list", "--store", str(store), "--errors", "--reindex", "--json")
    assert [r["run_id"] for r in json.loads(proc.stdout)] == ["demo-invoice-failure"]


def test_show_by_id_and_json(store: Path) -> None:
    proc = cli("show", "demo-invoice-success", "--store", str(store), "--limit", "3")
    assert proc.returncode == 0 and "run       demo-invoice-success" in proc.stdout and "more (use --all)" in proc.stdout
    proc = cli("show", "demo-invoice-success", "--store", str(store), "--json")
    assert len(json.loads(proc.stdout)["events"]) == 23


def test_timeline_html_stats(store: Path, tmp_path: Path, examples_dir: Path) -> None:
    run = str(examples_dir / "runs" / "demo-invoice-failure.jsonl")
    proc = cli("timeline", run)
    assert proc.returncode == 0 and "ValueError" in proc.stdout and "├─" in proc.stdout
    proc = cli("timeline", run, "--ascii", "--json")
    assert json.loads(proc.stdout)["kind"] == "run"
    out = tmp_path / "v.html"
    proc = cli("html", run, "-o", str(out))
    assert proc.returncode == 0 and out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    proc = cli("stats", "--store", str(store), "--json")
    assert json.loads(proc.stdout)["runs"] == 3
    proc = cli("stats", run)
    assert "read_file" in proc.stdout and "tokens" in proc.stdout


def test_diff_exit_codes(examples_dir: Path) -> None:
    a = str(examples_dir / "runs" / "demo-invoice-success.jsonl")
    b = str(examples_dir / "runs" / "demo-invoice-variant.jsonl")
    assert cli("diff", a, a, "--exit-code").returncode == 0
    proc = cli("diff", a, b, "--exit-code")
    assert proc.returncode == 1 and "inputs.dir" in proc.stdout
    data = json.loads(cli("diff", a, b, "--json").stdout)
    assert data["identical"] is False and data["counts"]["added"] == 3


def test_validate(examples_dir: Path, tmp_path: Path) -> None:
    proc = cli("validate", str(examples_dir / "runs"))
    assert proc.returncode == 0 and proc.stdout.count("valid") == 3
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"v":1,"run_id":"r","seq":0,"ts":1,"type":"decision","data":{"thought":"x"}}\n', encoding="utf-8")
    proc = cli("validate", str(bad), "--json")
    assert proc.returncode == 1
    assert json.loads(proc.stdout)[0]["ok"] is False


def test_replay_check(examples_dir: Path, tmp_path: Path) -> None:
    run = str(examples_dir / "runs" / "demo-invoice-success.jsonl")
    ok = cli("replay-check", run, "--agent", "flight_recorder.demo:invoice_agent", "--out", str(tmp_path / "r.jsonl"))
    assert ok.returncode == 0 and "OK" in ok.stdout and (tmp_path / "r.jsonl").exists()
    bad = cli("replay-check", run, "--agent", "flight_recorder.demo:invoice_agent_reversed", "--json")
    assert bad.returncode == 1
    assert json.loads(bad.stdout)["first_divergence_seq"] == 7
    lenient = cli("replay-check", run, "--agent", "flight_recorder.demo:invoice_agent_reversed", "--lenient")
    assert lenient.returncode == 1 and "out_of_order" in lenient.stdout


def test_replay_check_with_file_agent(tmp_path: Path, examples_dir: Path) -> None:
    out = tmp_path / "w.jsonl"
    proc = subprocess.run([sys.executable, str(examples_dir / "demo_agent.py"), "--out", str(out)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    proc = cli("replay-check", str(out), "--agent", f"{examples_dir / 'demo_agent.py'}:agent")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_errors_are_reported_cleanly(tmp_path: Path) -> None:
    proc = cli("show", "nope", "--store", str(tmp_path / "missing"))
    assert proc.returncode == 2 and "error:" in proc.stderr
    good_run = tmp_path / "good.jsonl"
    assert cli("record-demo", "--out", str(good_run)).returncode == 0
    proc = cli("replay-check", str(good_run), "--agent", "nocolon")
    assert proc.returncode == 2 and "--agent must look like" in proc.stderr
    proc = cli("replay-check", str(good_run), "--agent", r"C:\missing\agent.py")
    assert proc.returncode == 2 and "--agent must look like" in proc.stderr
    proc = cli("record-demo", "--scenario", "all", "--out", str(tmp_path / "all.jsonl"))
    assert proc.returncode == 2 and "directory" in proc.stderr
    proc = cli("list", "--store", str(tmp_path), "--order", "drop_table")
    assert proc.returncode == 2
    proc = cli("list", "--store", str(tmp_path), "--min-duration", "nan")
    assert proc.returncode == 2 and "non-negative finite" in proc.stderr
    bad_bin = tmp_path / "bin.jsonl"
    bad_bin.write_bytes(b"\xff\xfe\x00")
    proc = cli("show", str(bad_bin))
    assert proc.returncode == 2 and "error:" in proc.stderr and "Traceback" not in proc.stderr
    bad_agent = tmp_path / "broken_agent.py"
    bad_agent.write_text("def broken(:\n", encoding="utf-8")
    proc = cli("replay-check", str(good_run), "--agent", f"{bad_agent}:broken")
    assert proc.returncode == 2 and "error:" in proc.stderr and "Traceback" not in proc.stderr
    proc = cli("show", str(good_run), "--limit", "-1")
    assert proc.returncode == 2
    proc = cli("timeline", str(good_run), "--depth", "0")
    assert proc.returncode == 2


def test_cli_glob_expansion_and_env_store(tmp_path: Path, examples_dir: Path) -> None:
    # Literal glob (as passed by Windows PowerShell / cmd.exe) must expand in stats and validate
    pattern = str(examples_dir / "runs" / "*.jsonl")
    proc = cli("stats", pattern, "--json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["runs"] == 3
    proc = cli("validate", pattern, "--json")
    assert proc.returncode == 0, proc.stderr
    assert len(json.loads(proc.stdout)) == 3

    # Dynamic FLIGHT_RECORDER_STORE reading without creating runs/ subdir on read-only list
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "sample.jsonl").write_bytes((examples_dir / "runs" / "demo-invoice-success.jsonl").read_bytes())
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["FLIGHT_RECORDER_STORE"] = str(plain)
    proc = subprocess.run([sys.executable, "-m", "flight_recorder", "list", "--json"],
                          capture_output=True, text=True, encoding="utf-8", cwd=ROOT, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert [r["run_id"] for r in json.loads(proc.stdout)] == ["demo-invoice-success"]
    assert not (plain / "runs").exists()
