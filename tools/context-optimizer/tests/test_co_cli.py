from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
TASK = "Fix the bug where the coupon discount is applied after tax in Invoice.total"


def run(*args, check=True, stdin=None, cwd=None):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run([sys.executable, "-m", "context_optimizer", *args], capture_output=True, text=True,
                          env=env, input=stdin, cwd=cwd, timeout=60, encoding="utf-8")
    if check and proc.returncode != 0:
        raise AssertionError(f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc


def test_select_text_and_json():
    out = run("select", TASK, str(EX / "project"), "-b", "900").stdout
    assert out.startswith("selected ") and "billing/invoice.py#L45-51" in out
    m = json.loads(run("select", TASK, str(EX / "project"), "-b", "900", "--json").stdout)
    assert m["format"] == "context-optimizer/manifest" and m["tokens_used"] <= 900


def test_pack_writes_markdown_and_manifest(workdir):
    md, man = workdir / "ctx.md", workdir / "ctx.json"
    proc = run("pack", TASK, str(EX / "project"), "-b", "700", "--mode", "minimal", "-o", str(md), "--manifest", str(man))
    assert "wrote" in proc.stderr
    text = md.read_text(encoding="utf-8")
    assert text.startswith("# Context") and "Invoice" in text
    data = json.loads(man.read_text(encoding="utf-8"))
    assert data["strategy"].startswith("optimizer/minimal") and data["included"]
    stdout_pack = run("pack", TASK, str(EX / "project"), "-b", "700", "--no-header").stdout
    assert not stdout_pack.startswith("# Context") and "## billing/" in stdout_pack


def test_explain_and_task_file(workdir):
    tf = workdir / "task.txt"
    tf.write_text("How do I configure the default tax region?", encoding="utf-8")
    out = run("explain", "--task-file", str(tf), "-b", "500", str(EX / "project")).stdout
    assert "Included:" in out and "Excluded" in out and "billing/tax.py" in out
    data = json.loads(run("explain", "--task-file", str(tf), "-b", "500", "--json", str(EX / "project")).stdout)
    assert data["included"] and data["excluded"]


def test_stdin_source_and_strategies():
    out = run("select", "why did the deploy fail", str(EX / "project" / "docs"), "--stdin-source", "deploy.log",
              "-b", "300", stdin="10:00 INFO start\n10:01 ERROR deploy failed: disk full\n").stdout
    assert "deploy.log" in out
    m = json.loads(run("select", TASK, str(EX / "project"), "-b", "500", "--strategy", "bm25", "--json").stdout)
    assert m["strategy"] == "bm25"


def test_eval_table_and_json():
    out = run("eval", str(EX / "tasks.json"), "--strategies", "optimizer,bm25").stdout
    assert "| optimizer |" in out and "| bm25" in out
    data = json.loads(run("eval", str(EX / "tasks.json"), "--strategies", "optimizer", "--task-id", "tax-config",
                          "--json", "--oracle").stdout)
    assert len(data["results"]) == 1 and data["oracle"][0]["task_id"] == "tax-config"


def test_chunk_and_tokens():
    out = run("chunk", str(EX / "project" / "billing" / "tax.py")).stdout
    assert "def tax_rate_for" in out and "chunks," in out
    data = json.loads(run("chunk", str(EX / "project" / "billing" / "tax.py"), "--json", "--show", "signatures").stdout)
    assert data[1]["tokens"]["full"] >= data[1]["tokens"]["signatures"] and "..." in data[1]["text"]
    tok = json.loads(run("tokens", str(EX / "project" / "billing"), "--json").stdout)
    assert tok["total"] == sum(f["tokens"] for f in tok["files"]) and tok["estimator"] == "heuristic"
    stdin = run("tokens", "-", stdin="hello world").stdout
    assert "<stdin>" in stdin


def test_errors():
    p = run("select", TASK, "does/not/exist", check=False)
    assert p.returncode == 2 and "error:" in p.stderr
    p = run("select", TASK, check=False)
    assert p.returncode == 2 and "source" in p.stderr
    p = run("eval", str(EX / "tasks.json"), "--strategies", "nope", check=False)
    assert p.returncode == 2
    p = run("select", TASK, str(EX / "project"), "--weights", "bogus=1", check=False)
    assert p.returncode == 2


def test_help_lists_commands():
    out = run("--help").stdout
    for cmd in ("select", "pack", "explain", "eval", "chunk", "tokens"):
        assert cmd in out
    assert "0.1.0" in run("--version").stdout


def test_cli_edge_cases_stdin_only_pack_json_tokens_exclude(workdir):
    # --stdin-source works without positional file/dir sources
    out = run("select", "disk full error", "--stdin-source", "deploy.log", "-b", "200",
              stdin="10:00 ERROR disk full — UTF-8 €\n").stdout
    assert "deploy.log" in out
    # pack --json returns markdown + manifest JSON
    p = json.loads(run("pack", TASK, str(EX / "project"), "-b", "500", "--json").stdout)
    assert "markdown" in p and p["manifest"]["format"] == "context-optimizer/manifest"
    # tokens honours --exclude
    tok_all = json.loads(run("tokens", str(EX / "project" / "billing"), "--json").stdout)
    tok_ex = json.loads(run("tokens", str(EX / "project" / "billing"), "--exclude", "legacy_*.py", "--json").stdout)
    assert any("legacy_tax.py" in f["path"] for f in tok_all["files"])
    assert not any("legacy_tax.py" in f["path"] for f in tok_ex["files"])
    # invalid --levels and eval --budget 0 return exit 2 with helpful messages
    bad_lvl = run("select", TASK, str(EX / "project"), "--levels", "bogus", check=False)
    assert bad_lvl.returncode == 2 and "unknown compression level" in bad_lvl.stderr
    bad_b = run("eval", str(EX / "tasks.json"), "--budget", "0", check=False)
    assert bad_b.returncode == 2 and "budget" in bad_b.stderr
    # missing tiktoken exits 2 with a clean error message (not a traceback)
    import importlib.util
    if importlib.util.find_spec("tiktoken") is None:
        bad_tik = run("tokens", "--estimator", "tiktoken", str(EX / "project" / "billing" / "tax.py"), check=False)
        assert bad_tik.returncode == 2 and "tiktoken" in bad_tik.stderr and "Traceback" not in bad_tik.stderr
