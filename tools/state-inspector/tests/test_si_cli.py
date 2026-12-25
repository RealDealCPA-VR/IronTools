"""End-to-end CLI tests: run ``python -m state_inspector`` in a subprocess."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1]
SRC = TOOL / "src"
EXAMPLES = TOOL / "examples"
BEFORE = EXAMPLES / "snapshots" / "before.json"
AFTER = EXAMPLES / "snapshots" / "after.json"


def run(*args: str, input_text: str | None = None, cwd: Path | None = None, timeout: float = 60) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(SRC) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    return subprocess.run(
        [sys.executable, "-m", "state_inspector", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, input=input_text, cwd=cwd or TOOL, timeout=timeout,
    )


def test_help_and_version():
    r = run("--help")
    assert r.returncode == 0
    for cmd in ("snapshot", "show", "diff", "query", "health", "deps", "serve", "tools"):
        assert cmd in r.stdout
    assert "0.1.0" in run("--version").stdout


def test_snapshot_show_roundtrip(tmp_path):
    out = tmp_path / "snap.json"
    r = run("snapshot", "-c", "system,environment,databases,dependencies", "--root", str(EXAMPLES / "sample-project"), "-o", str(out))
    assert r.returncode == 0, r.stderr
    assert "saved to" in r.stdout and out.exists()
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["schema"] == "irontools.state-inspector/snapshot"
    assert set(doc["collectors"]) == {"system", "environment", "databases", "dependencies"}
    assert doc["collectors"]["databases"]["data"]["sqlite"][0]["path"].endswith("shop.db")
    r = run("show", str(out), "--json")
    assert json.loads(r.stdout)["dependencies"]["issues"] >= 2
    r = run("show", str(out), "--collector", "databases")
    assert "orders rows=3" in r.stdout and "view open_orders" in r.stdout
    r = run("show", str(out), "--full")
    assert "[system]" in r.stdout and "[dependencies]" in r.stdout


def test_snapshot_json_stdout_and_bad_collector():
    r = run("snapshot", "-c", "environment", "--json")
    assert r.returncode == 0
    assert json.loads(r.stdout)["collectors"]["environment"]["ok"] is True
    r = run("snapshot", "-c", "bogus")
    assert r.returncode == 2 and "unknown collector" in r.stderr


def test_show_invalid_file(tmp_path):
    bad = tmp_path / "x.json"
    bad.write_text("[]")
    r = run("show", str(bad))
    assert r.returncode == 2 and "invalid snapshot" in r.stderr


def test_diff_cli():
    r = run("diff", str(BEFORE), str(AFTER))
    assert r.returncode == 0
    assert "+ opened: tcp 127.0.0.1:6379 by redis-server" in r.stdout
    assert "~ redis-server: status 'stopped' -> 'running'" in r.stdout
    d = json.loads(run("diff", str(BEFORE), str(AFTER), "--json").stdout)
    assert d["summary"]["processes"] == {"added": 3, "removed": 1}


@pytest.mark.parametrize(
    "args,check",
    [
        (["port", "5432"], lambda o: o["owners"][0]["process"] == "postgres"),
        (["service", "cron"], lambda o: o["running"] is True),
        (["package", "django"], lambda o: o["version"] == "5.0.6"),
        (["process", "sshd"], lambda o: o[0]["pid"] == 812),
        (["alive", "812"], lambda o: o["alive"] is True),
        (["runtime", "node"], lambda o: o["version"] == "20.11.1"),
        (["env", "SECRET_KEY"], lambda o: o["masked"] is True),
        (["network[port=22].process"], lambda o: o == ["sshd"]),
    ],
)
def test_query_cli_from_snapshot(args, check):
    r = run("query", *args, "--snapshot", str(BEFORE))
    assert r.returncode == 0, r.stderr
    assert check(json.loads(r.stdout))


def test_query_cli_scalar_and_errors():
    r = run("query", "network#count", "--snapshot", str(BEFORE))
    assert r.stdout.strip() == "3"
    r = run("query", "processes[", "--snapshot", str(BEFORE))
    assert r.returncode == 2 and "error" in r.stderr
    r = run("query", "a", "b", "c", "--snapshot", str(BEFORE))
    assert r.returncode == 2


def test_query_cli_live_sqlite():
    r = run("query", "sqlite", str(EXAMPLES / "sample-project" / "data" / "shop.db"))
    data = json.loads(r.stdout)
    assert {t["name"] for t in data["tables"]} == {"customers", "orders", "open_orders"}


def test_health_cli(tmp_path):
    f = tmp_path / "ready.txt"
    f.write_text("ok")
    r = run("health", "--file", str(f), "--max-age", "600", "--cmd", f'"{sys.executable}" -c "print(1)"' if sys.platform == "win32" else f"{sys.executable} -c 'print(1)'")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2/2 checks passed" in r.stdout
    r = run("health", "--file", str(tmp_path / "missing.txt"), "--json")
    assert r.returncode == 1
    assert json.loads(r.stdout)["failed"] == 1
    r = run("health")
    assert r.returncode == 2


def test_deps_cli():
    r = run("deps", "--root", str(EXAMPLES / "sample-project"), "--json")
    assert r.returncode == 1  # the sample project has deliberate errors
    data = json.loads(r.stdout)
    issues = {(i["name"], i["issue"]) for i in data["issues"]}
    assert ("zz-shop-payments-sdk", "missing") in issues
    assert ("pytest", "version_mismatch") in issues
    assert ("pywin32", "missing") not in issues
    assert "installed" not in data
    r = run("deps", "--root", str(EXAMPLES / "sample-project"), "--fail-on", "never", "--declared")
    assert r.returncode == 0 and "zz-shop-payments-sdk" in r.stdout


def test_tools_cli():
    mcp = json.loads(run("tools").stdout)
    assert any(t["name"] == "port_owner" and "inputSchema" in t for t in mcp)
    oa = json.loads(run("tools", "--format", "openai").stdout)
    assert oa[0]["type"] == "function"


def test_collectors_cli():
    r = run("collectors")
    assert "dependencies" in r.stdout
    assert len(json.loads(run("collectors", "--json").stdout)) == 9


def test_serve_cli_session():
    session = (EXAMPLES / "rpc-session.jsonl").read_text(encoding="utf-8")
    r = run("serve", "--snapshot", str(BEFORE), input_text=session)
    assert r.returncode == 0, r.stderr
    responses = [json.loads(line) for line in r.stdout.splitlines()]
    assert [x["id"] for x in responses] == [1, 2, 3, 4, 5, 6]
    port = json.loads(responses[2]["result"]["content"][0]["text"])
    assert port["owners"][0]["pid"] == 1500
    q = json.loads(responses[4]["result"]["content"][0]["text"])
    assert q["result"] == [4242]


def test_agent_client_example():
    r = subprocess.run([sys.executable, str(EXAMPLES / "agent_client.py")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "who owns :6379 -> redis-server" in r.stdout


@pytest.mark.parametrize(
    "args",
    [
        ("health", "--checks", "does-not-exist-checks.json"),
        ("health", "--port", "notaport"),
        ("health", "--port", "99999"),
        ("query", "process", "[bad", "--snapshot", str(BEFORE)),
        ("query", 'processes[name~"[bad"]', "--snapshot", str(BEFORE)),
        ("query", "", "--snapshot", str(BEFORE)),
    ],
)
def test_cli_invalid_inputs_exit_2_without_traceback(args):
    r = run(*args)
    assert r.returncode == 2
    assert "error:" in r.stderr and "Traceback" not in r.stderr


def test_cli_health_ipv6_port_syntax():
    r = run("health", "--port", "[::1]:1", "--timeout-check", "0.2", "--json")
    assert r.returncode == 1
    data = json.loads(r.stdout)
    assert data["checks"][0]["name"] == "port ::1:1"


def test_cli_serve_utf8_input():
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "env_var", "arguments": {"name": "café"}}}, ensure_ascii=False)
    r = run("serve", "--snapshot", str(BEFORE), input_text=req + "\n")
    assert r.returncode == 0, r.stderr
    resp = json.loads(r.stdout.splitlines()[0])
    assert json.loads(resp["result"]["content"][0]["text"])["name"] == "café"


@pytest.mark.parametrize("payload", ["[{}]", "[123]"])
def test_cli_health_malformed_checks_entries(tmp_path, payload):
    f = tmp_path / "bad_checks.json"
    f.write_text(payload, encoding="utf-8")
    r = run("health", "--checks", str(f))
    assert r.returncode == 2
    assert "error:" in r.stderr and "Traceback" not in r.stderr
