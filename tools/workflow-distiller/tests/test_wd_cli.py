"""End-to-end tests: the CLI in a subprocess, on the shipped examples."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]  # not imported from conftest: other tools have one too
SRC = ROOT / "src"
EXAMPLES = ROOT / "examples"

TRAIN = EXAMPLES / "traces" / "support" / "train"
HOLDOUT = EXAMPLES / "traces" / "support" / "holdout"
EXPENSES = EXAMPLES / "traces" / "expenses"
PRICES = EXAMPLES / "prices.json"


def run(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(SRC), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "workflow_distiller", *map(str, args)], capture_output=True,
                          text=True, encoding="utf-8", env=env, cwd=cwd, timeout=120)


@pytest.fixture(scope="module")
def distilled(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("distilled")
    r = run("distill", TRAIN, "-o", out, "--prices", PRICES)
    assert r.returncode == 0, r.stderr
    return out


def test_version_and_help():
    r = run("--version")
    assert r.returncode == 0 and "workflow-distiller" in r.stdout
    assert "analyze" in run("--help").stdout


def test_analyze_text_and_json():
    r = run("analyze", TRAIN, "--prices", PRICES)
    assert r.returncode == 0, r.stderr
    assert "12 call-site(s)" in r.stdout and "10 replaceable" in r.stdout
    r = run("analyze", TRAIN, EXPENSES, "--json")
    plan = json.loads(r.stdout)
    kinds = {s["best"]["kind"] for s in plan["call_sites"] if s["decision"] == "replace"}
    assert kinds == {"extract", "json", "classify", "lookup", "constant", "transform", "date", "arithmetic", "sort",
                     "fill"}
    kept = [s for s in plan["call_sites"] if s["decision"] == "keep"]
    assert len(kept) == 3 and all(s["reason"].startswith("free-form") for s in kept)


def test_distill_writes_three_files(distilled):
    names = sorted(p.name for p in distilled.iterdir())
    assert names == ["distilled_workflow.py", "plan.json", "report.md"]
    report = (distilled / "report.md").read_text(encoding="utf-8")
    assert "## Savings" in report and "## Call-sites" in report and "Before / after" in report
    plan = json.loads((distilled / "plan.json").read_text(encoding="utf-8"))
    assert plan["totals"]["saved"]["calls"] == 90 and plan["totals"]["before"]["calls"] == 108
    assert plan["prices"]["acme-large"]["output"] == 75.0


def test_generated_module_routes_and_falls_back(distilled):
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import distilled_workflow as d\n"
        "calls = []\n"
        "llm = d.DistilledLLM(lambda p, **k: calls.append(p) or 'from-llm')\n"
        "print(llm('Convert the date January 2, 2027 to ISO format (YYYY-MM-DD). Reply with the date only.'))\n"
        "print(llm('Write a sonnet'))\n"
        "print(llm.stats['distilled'], llm.stats['fallback'], len(calls))\n"
    )
    r = subprocess.run([sys.executable, "-c", code, str(distilled)], capture_output=True, text=True, timeout=60,
                       cwd=distilled.parent)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["2027-01-02", "from-llm", "1", "1", "1"]


def test_distill_dry_run_writes_nothing(tmp_path):
    out = tmp_path / "nothing"
    r = run("distill", EXPENSES, "-o", out, "--dry-run", "--json")
    assert r.returncode == 0, r.stderr
    info = json.loads(r.stdout)
    assert info["dry_run"] and info["replaced"] == 2 and info["kept"] == 1
    assert not out.exists()


def test_report_from_plan(distilled, tmp_path):
    r = run("report", distilled / "plan.json")
    assert r.returncode == 0 and r.stdout.startswith("# Workflow Distiller report")
    r = run("report", distilled / "plan.json", "--format", "text")
    assert "REPLACE" in r.stdout
    out = tmp_path / "r.md"
    mod = tmp_path / "again.py"
    r = run("report", distilled / "plan.json", "-o", out, "--module", mod)
    assert r.returncode == 0 and out.exists() and "def route(" in mod.read_text(encoding="utf-8")
    summary = json.loads(run("report", distilled / "plan.json", "--json").stdout)
    assert len(summary["replaced"]) == 10 and len(summary["kept"]) == 2


def test_verify_plan_and_module_on_holdout(distilled):
    r = run("verify", HOLDOUT, "--plan", distilled / "plan.json", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    rep = json.loads(r.stdout)
    assert rep["total_calls"] == 36 and rep["distilled"] == 30 and rep["agreement"] == 1.0 and rep["ok"]
    r = run("verify", HOLDOUT, "--module", distilled / "distilled_workflow.py")
    assert r.returncode == 0, r.stderr
    assert "PASS" in r.stdout and "30 answered" in r.stdout


def test_verify_fails_on_tampered_plan(distilled, tmp_path):
    plan = json.loads((distilled / "plan.json").read_text(encoding="utf-8"))
    for s in plan["call_sites"]:
        if s["best"] and s["best"]["kind"] == "constant":
            s["best"]["spec"]["value"] = "fr"
    bad = tmp_path / "bad-plan.json"
    bad.write_text(json.dumps(plan), encoding="utf-8")
    r = run("verify", HOLDOUT, "--plan", bad)
    assert r.returncode == 1
    assert "FAIL" in r.stdout and "expected 'en', got 'fr'" in r.stdout
    assert run("verify", HOLDOUT, "--plan", bad, "--threshold", "0.8").returncode == 0


def test_verify_module_dry_run_and_errors(distilled, tmp_path):
    r = run("verify", HOLDOUT, "--module", distilled / "distilled_workflow.py", "--dry-run")
    assert r.returncode == 0 and "dry run" in r.stdout and "no shell" in r.stdout
    broken = tmp_path / "broken.py"
    broken.write_text("raise SystemExit(5)\n", encoding="utf-8")
    r = run("verify", HOLDOUT, "--module", broken)
    assert r.returncode == 2 and "distilled module failed" in r.stderr
    assert run("verify", HOLDOUT).returncode != 0
    r = run("analyze", tmp_path / "missing")
    assert r.returncode != 0 and "no such file" in r.stderr
    r = run("analyze", TRAIN, "--only", "bogus")
    assert r.returncode != 0 and "unknown synthesizer" in r.stderr


def test_expenses_example(tmp_path):
    r = run("distill", EXPENSES, "-o", tmp_path / "exp", "--json")
    info = json.loads(r.stdout)
    assert info["replaced"] == 2 and info["kept"] == 1


def test_examples_are_reproducible(tmp_path):
    r = subprocess.run([sys.executable, str(EXAMPLES / "make_traces.py"), str(tmp_path)], capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    fresh = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*.jsonl"))
    shipped = sorted(p.relative_to(EXAMPLES / "traces") for p in (EXAMPLES / "traces").rglob("*.jsonl"))
    assert fresh == shipped and len(fresh) == 16
    for rel in fresh:
        assert (tmp_path / rel).read_bytes() == (EXAMPLES / "traces" / rel).read_bytes(), rel


def test_shipped_distilled_outputs_are_current(tmp_path):
    for name, src in (("support", TRAIN), ("expenses", EXPENSES)):
        out = tmp_path / name
        assert run("distill", src, "-o", out, "--prices", PRICES).returncode == 0
        for f in ("distilled_workflow.py", "plan.json", "report.md"):
            fresh = (out / f).read_text(encoding="utf-8")
            shipped = (EXAMPLES / "distilled" / name / f).read_text(encoding="utf-8")
            if f == "plan.json":  # trace paths differ between the two invocations
                a, b = json.loads(fresh), json.loads(shipped)
                a.pop("traces"), b.pop("traces")
                assert a == b, name
            else:
                assert fresh == shipped, (name, f)


def test_cli_prog_and_exit_code_2_on_bad_inputs(tmp_path):
    assert "irontools-workflow-distiller" in run("--help").stdout
    for argv in (
        ("analyze", tmp_path / "missing"),
        ("analyze", TRAIN, "--only", "bogus"),
        ("analyze", EXPENSES, "--threshold", "1.5"),
        ("distill", EXPENSES, "-o", tmp_path / "o", "--module-name", "../evil"),
        ("report", EXPENSES),  # directory instead of plan file
        ("verify", HOLDOUT),
        ("verify", HOLDOUT, "--module", tmp_path / "missing.py"),
        ("verify", HOLDOUT, "--plan", EXAMPLES / "distilled" / "support" / "plan.json", "--timeout", "0"),
    ):
        r = run(*map(str, argv))
        assert r.returncode == 2, (argv, r.returncode, r.stderr)
        assert "Traceback" not in r.stderr, (argv, r.stderr)

    slow = tmp_path / "slow.py"
    slow.write_text("import time\ndef route(p, **k):\n    time.sleep(5)\n", encoding="utf-8")
    r_to = run("verify", EXPENSES, "--module", slow, "--timeout", "0.3")
    assert r_to.returncode == 2 and "timed out" in r_to.stderr and "Traceback" not in r_to.stderr


def test_verify_plan_dry_run_and_report_json_with_module(distilled, tmp_path):
    r = run("verify", HOLDOUT, "--plan", distilled / "plan.json", "--dry-run", "--json")
    assert r.returncode == 0, r.stderr
    info = json.loads(r.stdout)
    assert info["dry_run"] is True and info["backend"] == "plan" and len(info["traces"]) == 3

    mod = tmp_path / "nested" / "rebuilt.py"
    out = tmp_path / "nested" / "summary.json"
    r2 = run("report", distilled / "plan.json", "--json", "--module", mod, "-o", out)
    assert r2.returncode == 0, r2.stderr
    assert mod.is_file() and "def route(" in mod.read_text(encoding="utf-8")
    assert json.loads(out.read_text(encoding="utf-8"))["call_sites"] == 12


def test_cp1252_json_unicode_and_generated_module_stdin_cli(distilled, tmp_path):
    uni = tmp_path / "uni.jsonl"
    evs = [
        {"v": 1, "run_id": "r1", "seq": 0, "ts": 1.0, "type": "run_start",
         "data": {"goal": "g", "agent": "a", "inputs": {}}},
        {"v": 1, "run_id": "r1", "seq": 1, "ts": 1.1, "type": "llm_call",
         "data": {"model": "m", "prompt": "Translate: 日本語 1", "response": "こんにちは ✅",
                  "tokens_in": 5, "tokens_out": 5, "latency_ms": 100}},
        {"v": 1, "run_id": "r2", "seq": 2, "ts": 1.2, "type": "llm_call",
         "data": {"model": "m", "prompt": "Translate: 日本語 2", "response": "こんにちは ✅",
                  "tokens_in": 5, "tokens_out": 5, "latency_ms": 100}},
        {"v": 1, "run_id": "r3", "seq": 3, "ts": 1.3, "type": "llm_call",
         "data": {"model": "m", "prompt": "Translate: 日本語 3", "response": "こんにちは ✅",
                  "tokens_in": 5, "tokens_out": 5, "latency_ms": 100}},
        {"v": 1, "run_id": "r1", "seq": 4, "ts": 1.4, "type": "run_end",
         "data": {"status": "success", "outcome": None}},
    ]
    uni.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in evs) + "\n", encoding="utf-8")
    env_cp = dict(os.environ, PYTHONPATH=str(SRC), PYTHONIOENCODING="cp1252")
    r = subprocess.run([sys.executable, "-m", "workflow_distiller", "analyze", str(uni), "--json"],
                       capture_output=True, text=True, encoding="cp1252", env=env_cp, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["call_sites"][0]["best"]["spec"]["value"] == "こんにちは ✅"

    mod = distilled / "distilled_workflow.py"
    r_ok = subprocess.run([sys.executable, str(mod)],
                          input="Convert the date May 1, 2027 to ISO format (YYYY-MM-DD). Reply with the date only.\n",
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r_ok.returncode == 0 and r_ok.stdout.strip() == "2027-05-01"
    r_fb = subprocess.run([sys.executable, str(mod)], input="Write a sonnet\n",
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r_fb.returncode == 3 and "<llm>" in r_fb.stderr


def test_examples_conform_to_irontrace_v1():
    files = sorted((EXAMPLES / "traces").rglob("*.jsonl"))
    assert len(files) == 16
    for path in files:
        events = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert events[0]["type"] == "run_start"
        assert events[-1]["type"] == "run_end"
        assert {"goal", "agent", "inputs"} <= set(events[0]["data"])
        assert isinstance(events[0]["data"]["inputs"], dict)
        assert {"status", "outcome"} <= set(events[-1]["data"])
        for expected_seq, ev in enumerate(events):
            assert ev["v"] == 1
            assert ev["seq"] == expected_seq
            assert isinstance(ev["ts"], (int, float)) and not isinstance(ev["ts"], bool)
