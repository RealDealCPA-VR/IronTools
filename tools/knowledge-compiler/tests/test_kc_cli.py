"""End-to-end CLI tests: ``python -m knowledge_compiler``."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"


def kc(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-m", "knowledge_compiler", *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=cwd or ROOT, timeout=120)


def test_version_and_help():
    r = kc("--version")
    assert r.returncode == 0 and "0.1.0" in r.stdout
    r = kc("--help")
    for cmd in ("compile", "list", "show", "validate", "render", "run", "export", "diff", "call"):
        assert cmd in r.stdout


def test_compile_list_show(tmp_path):
    out = tmp_path / "bundle.kc.json"
    lock = tmp_path / "kc.lock.json"
    r = kc("compile", str(EX), "-o", str(out), "--lock", str(lock))
    assert r.returncode == 0, r.stderr
    assert "procedure(s)" in r.stdout and out.exists() and lock.exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["format"] == "knowledge-compiler/bundle"
    r = kc("list", str(out), "--json")
    names = {t["name"] for t in json.loads(r.stdout)}
    assert {"health_check_service", "list_items", "invctl_export"} <= names
    r = kc("list", str(out), "--kind", "http")
    assert "list_items" in r.stdout and "health_check_service" not in r.stdout
    r = kc("show", "rotate_api_key", str(out))
    assert r.returncode == 0 and "captures -> new_key" in r.stdout and "write_file" in r.stdout
    r = kc("show", "list_items", str(out), "--json")
    assert json.loads(r.stdout)["inputSchema"]["properties"]["limit"]["type"] == "integer"
    r = kc("show", "nope", str(out))
    assert r.returncode == 2


def test_validate_exit_codes(tmp_path):
    r = kc("validate", str(EX))
    assert r.returncode == 0, r.stdout
    assert "KC120" in r.stdout
    r = kc("validate", str(EX), "--strict")
    assert r.returncode == 1
    r = kc("validate", str(EX), "--name", "health_check_service", "--json", "-p", "port=99")
    d = json.loads(r.stdout)
    assert r.returncode == 1 and any(i["code"] == "KC101" for i in d["issues"])
    bad = tmp_path / "bad.md"
    bad.write_text("# Bad\n\n1. Run:\n\n   ```bash\n   echo \"open\n   ```\n", encoding="utf-8")
    r = kc("validate", str(bad))
    assert r.returncode == 1 and "KC110" in r.stdout


def test_render_and_dry_run():
    r = kc("render", "health_check_service", str(EX / "runbook.md"), "-p", "service_name=inv", "-p", "port=9000")
    assert r.returncode == 0, r.stderr
    assert "http://localhost:9000/health/inv" in r.stdout
    r = kc("render", "health_check_service", str(EX / "runbook.md"))
    assert r.returncode == 1 and "unbound" in r.stderr
    r = kc("render", "health_check_service", str(EX / "runbook.md"), "-p", "port=abc", "-p", "service_name=x")
    assert r.returncode == 2 and "cannot convert" in r.stderr
    r = kc("run", "rotate_api_key", str(EX / "runbook.md"), "--dry-run", "--json",
           "-p", "service_name=s", "-p", "region=us-east")
    d = json.loads(r.stdout)
    assert d["dry_run"] and d["steps"][0]["commands"][0]["kind"] == "write_file"


def test_run_with_log_and_trace(tmp_path):
    log = tmp_path / "run.json"
    trace = tmp_path / "trace.jsonl"
    r = kc("run", "bootstrap_workspace", str(EX / "runbook.md"), "-p", "owner=ops", "--log", str(log),
           "--trace", str(trace))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASSED" in r.stdout
    d = json.loads(log.read_text(encoding="utf-8"))
    assert d["status"] == "passed" and len(d["steps"]) == 3
    events = [json.loads(l) for l in trace.read_text(encoding="utf-8").splitlines()]
    assert events[0]["type"] == "run_start" and events[-1]["type"] == "run_end"
    assert events[-1]["data"]["status"] == "success"
    r = kc("run", "purge_old_log_files", str(EX / "runbook.md"), "--workdir", str(tmp_path / "sb"))
    assert r.returncode == 1 and "REFUSED" in r.stdout
    r = kc("run", "verify_release_candidate", str(EX / "guide.rst"), "-p", "version=1.0.0", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["status"] == "passed"


def test_export_formats(tmp_path):
    r = kc("export", str(EX), "--format", "mcp")
    assert r.returncode == 0 and "inputSchema" in json.loads(r.stdout)["tools"][0]
    r = kc("export", str(EX), "--format", "openai")
    assert json.loads(r.stdout)[0]["type"] == "function"
    out = tmp_path / "tools_mod.py"
    r = kc("export", str(EX), "-f", "python", "-o", str(out))
    assert r.returncode == 0 and out.exists()
    compile(out.read_text(encoding="utf-8"), str(out), "exec")


def test_diff_cli(tmp_path):
    v1 = tmp_path / "v1.md"
    v2 = tmp_path / "v2.md"
    v1.write_text("# Ops\n\n## A\n\n1. Run `echo a`\n\n## B\n\n1. Run `echo b`\n", encoding="utf-8")
    v2.write_text("# Ops\n\n## A\n\n1. Run `echo a changed`\n\n## B\n\n1. Run `echo b`\n", encoding="utf-8")
    old = tmp_path / "old.json"
    assert kc("compile", str(v1), "-o", str(old)).returncode == 0
    r = kc("diff", str(old), str(v2), "--exit-code")
    assert r.returncode == 1 and "~ a [procedure] changed" in r.stdout
    r = kc("diff", str(v1), str(v1), "--exit-code", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["changed"] is False
    lock = tmp_path / "lock.json"
    kc("compile", str(v1), "--lock", str(lock))
    r = kc("diff", str(lock), str(v2), "--json", "--validate")
    d = json.loads(r.stdout)
    assert [c["name"] for c in d["changes"]] == ["a"] and "validation" in d


def test_call_cli():
    r = kc("call", "list_items", str(EX), "-p", "limit=2")
    assert r.returncode == 0 and json.loads(r.stdout)["url"].endswith("/items?limit=2")
    r = kc("call", "invctl_purge", str(EX), "-p", "category=misc", "-p", "yes=true")
    assert json.loads(r.stdout)["argv"] == ["invctl", "purge", "--category", "misc", "--yes"]
    r = kc("call", "health_check_service", str(EX))
    assert r.returncode == 2
    r = kc("call", "get_item", str(EX))
    assert r.returncode == 2 and "missing required" in r.stderr


def test_missing_file():
    r = kc("list", "does-not-exist.md")
    assert r.returncode == 2 and "no such file" in r.stderr


def test_cli_edge_cases_diff_lock_new_and_params_json(tmp_path):
    v1 = tmp_path / "v1.md"
    v1.write_text("# Ops\n\n1. Run `echo hi`\n", encoding="utf-8")
    lock = tmp_path / "kc.lock.json"
    assert kc("compile", str(v1), "--lock", str(lock)).returncode == 0
    # lock file as NEW argument returns clean exit 2 (not AssertionError)
    r = kc("diff", str(v1), str(lock))
    assert r.returncode == 2 and "lock file" in r.stderr
    # non-object --params-json returns exit 2
    bad_params = tmp_path / "bad.json"
    bad_params.write_text("[1, 2]", encoding="utf-8")
    r = kc("render", "ops", str(v1), "--params-json", str(bad_params))
    assert r.returncode == 2 and "JSON object" in r.stderr
    # directory compilation skips .venv / node_modules
    venv_doc = tmp_path / ".venv" / "README.md"
    venv_doc.parent.mkdir()
    venv_doc.write_text("# Ignored\n\n1. Run `echo nope`\n", encoding="utf-8")
    r = kc("list", str(tmp_path), "--json")
    assert r.returncode == 0
    assert [t["name"] for t in json.loads(r.stdout)] == ["ops"]
