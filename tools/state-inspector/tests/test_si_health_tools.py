from __future__ import annotations

import io
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from state_inspector import Inspector, load_snapshot
from state_inspector.health import HealthCheckError, check_file, check_http, check_port, load_checks, run_check, run_checks
from state_inspector.server import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, PARSE_ERROR, JsonRpcServer
from state_inspector.tools import TOOLS, ToolError, ToolSession, call_tool, catalog, validate

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "snapshots"


@pytest.fixture
def tcp_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def loop():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                c, _ = srv.accept()
                c.close()
            except OSError:
                continue

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    yield port
    stop.set()
    t.join(2)
    srv.close()


@pytest.fixture
def http_server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                body = b'{"status": "ok"}'
                self.send_response(200)
            else:
                body = b"nope"
                self.send_response(503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ----------------------------------------------------------------------------- health


def test_check_port(tcp_server):
    assert check_port(tcp_server)[0] is True
    ok, detail = check_port(free_port(), timeout=0.5)
    assert ok is False and "refused" in detail


def test_check_http(http_server):
    assert check_http(http_server + "/health", contains="ok")[0] is True
    ok, detail = check_http(http_server + "/down")
    assert not ok and "503" in detail
    assert check_http(http_server + "/down", status=503)[0] is True
    assert check_http(http_server + "/health", contains="nope")[0] is False
    assert check_http("ftp://x")[0] is False
    assert check_http(f"http://127.0.0.1:{free_port()}/", timeout=0.5)[0] is False


def test_check_file(tmp_path):
    f = tmp_path / "app.log"
    assert check_file(str(f))[0] is False
    f.write_text("server ready\n")
    assert check_file(str(f), max_age=60, min_size=1, contains="ready")[0] is True
    old = time.time() - 3600
    os.utime(f, (old, old))
    ok, detail = check_file(str(f), max_age=60)
    assert not ok and "stale" in detail
    assert check_file(str(f), min_size=10_000)[0] is False
    assert check_file(str(f), contains="error")[0] is False


def test_run_checks_mixed(tcp_server, tmp_path):
    (tmp_path / "x").write_text("x")
    insp = Inspector(snapshot=load_snapshot(EXAMPLES / "before.json"), live=False)
    report = run_checks([
        {"type": "port", "port": tcp_server},
        {"type": "file", "path": str(tmp_path / "x"), "max_age": 600},
        {"type": "process", "name": "^sshd$"},
        {"type": "process", "pid": 99999},
        {"type": "service", "name": "cron"},
        {"type": "service", "name": "redis-server"},
        {"type": "command", "argv": [sys.executable, "-c", "print('pong')"], "contains": "pong"},
        {"type": "command", "argv": [sys.executable, "-c", "import sys; sys.exit(2)"], "exit_code": 2},
        {"type": "command", "argv": [sys.executable, "-c", "pass"], "contains": "missing"},
    ], insp)
    oks = [c["ok"] for c in report["checks"]]
    assert oks == [True, True, True, False, True, False, True, True, False]
    assert report["ok"] is False and report["passed"] == 6 and report["failed"] == 3
    assert report["checks"][0]["name"].startswith("port 127.0.0.1:")


def test_run_check_invalid():
    with pytest.raises(HealthCheckError):
        run_check({"type": "bogus"})
    with pytest.raises(HealthCheckError):
        run_check({"type": "port"})
    with pytest.raises(HealthCheckError):
        run_check({"type": "command", "argv": []})


def test_load_checks(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"checks": [{"type": "port", "port": 1}]}))
    assert load_checks(p) == [{"type": "port", "port": 1}]
    p.write_text('"nope"')
    with pytest.raises(HealthCheckError):
        load_checks(p)


# ----------------------------------------------------------------------------- tool catalog


def test_catalog_formats():
    mcp = catalog("mcp")
    names = [t["name"] for t in mcp]
    assert len(names) == len(set(names)) == len(TOOLS)
    assert {"port_owner", "service_status", "package_info", "find_processes", "health_check", "query", "snapshot", "diff_snapshots"} <= set(names)
    for t in mcp:
        assert t["inputSchema"]["type"] == "object" and t["description"]
    oa = catalog("openai")
    assert oa[0]["type"] == "function" and "parameters" in oa[0]["function"]
    with pytest.raises(ToolError):
        catalog("xml")


def test_validate_schema_subset():
    schema = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 5}, "e": {"type": "string", "enum": ["a"]},
                                                "l": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
              "required": ["n"], "additionalProperties": False}
    assert validate({"n": 3, "e": "a", "l": ["x"]}, schema) == []
    errs = validate({"n": True, "e": "b", "l": [], "z": 1}, schema)
    assert len(errs) == 4
    assert validate({}, schema) == ["$: missing required property 'n'"]
    assert validate({"n": 9}, schema) == ["$.n: 9 > maximum 5"]
    assert validate({"n": 1, "l": [1]}, schema) == ["$.l[0]: expected string, got int"]


def test_call_tool_with_snapshot():
    session = ToolSession(snapshot_path=EXAMPLES / "before.json")
    res = call_tool("port_owner", {"port": 8000}, session)
    assert res["owners"][0]["pid"] == 4242
    assert call_tool("service_status", {"name": "ssh"}, session)["running"] is True
    assert call_tool("package_info", {"name": "psycopg"}, session)["version"] == "3.1.18"
    assert call_tool("find_processes", {"pattern": "postgres", "limit": 1}, session)["count"] == 1
    assert call_tool("query", {"expr": "git.branch"}, session)["result"] == ["main"]
    assert call_tool("env_var", {"name": "DJANGO_SETTINGS_MODULE"}, session)["value"] == "shop.settings.dev"
    assert call_tool("runtime_version", {"name": "git"}, session)["version"] == "2.43.0"
    assert call_tool("git_status", {}, session)["is_repo"] is True
    assert call_tool("process_alive", {"name": "sshd"}, session)["alive"] is True
    dr = call_tool("dependency_report", {}, session)
    assert "installed" not in dr and dr["manifests"] == ["requirements.txt"]
    diff = call_tool("diff_snapshots", {"old": str(EXAMPLES / "before.json"), "new": str(EXAMPLES / "after.json")})
    assert diff["summary"]["total_changes"] > 0
    assert [c["name"] for c in call_tool("list_collectors")][:2] == ["system", "processes"]
    with pytest.raises(ToolError):
        call_tool("process_alive", {}, session)
    with pytest.raises(ToolError):
        call_tool("port_owner", {"port": "80"}, session)
    with pytest.raises(ToolError):
        call_tool("nope")


def test_call_tool_live(tmp_path):
    session = ToolSession(root=tmp_path)
    (tmp_path / "requirements.txt").write_text("pytest\n")
    out = call_tool("snapshot", {"collectors": ["environment", "dependencies"], "save_to": str(tmp_path / "s.json")}, session)
    assert out["summary"]["dependencies"]["declared"] == 1
    assert (tmp_path / "s.json").exists()
    res = call_tool("collect", {"collector": "environment"}, session)
    assert res["ok"] and res["name"] == "environment"
    res = call_tool("health_check", {"checks": [{"type": "command", "argv": [sys.executable, "-c", "pass"]}]}, session)
    assert res["ok"] is True


# ----------------------------------------------------------------------------- JSON-RPC server


def rpc(server: JsonRpcServer, method: str, params=None, id_=1):
    msg = {"jsonrpc": "2.0", "method": method, "id": id_}
    if params is not None:
        msg["params"] = params
    return json.loads(server.handle_line(json.dumps(msg)))


def test_server_protocol():
    srv = JsonRpcServer(ToolSession(snapshot_path=EXAMPLES / "before.json"))
    init = rpc(srv, "initialize", {"protocolVersion": "2024-11-05"})
    assert init["result"]["serverInfo"]["name"] == "irontools-state-inspector"
    assert srv.handle_line(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})) is None
    assert rpc(srv, "ping")["result"] == {}
    tools = rpc(srv, "tools/list")["result"]["tools"]
    assert any(t["name"] == "port_owner" for t in tools)
    res = rpc(srv, "tools/call", {"name": "port_owner", "arguments": {"port": 5432}})["result"]
    assert res["isError"] is False
    payload = json.loads(res["content"][0]["text"])
    assert payload["owners"][0]["process"] == "postgres"
    assert res["structuredContent"]["port"] == 5432
    # list results are wrapped
    res = rpc(srv, "tools/call", {"name": "listening_ports", "arguments": {}})["result"]
    assert len(res["structuredContent"]["result"]) == 3
    # tool-level failure is reported in-band
    res = rpc(srv, "tools/call", {"name": "diff_snapshots", "arguments": {"old": "missing.json", "new": "missing.json"}})["result"]
    assert res["isError"] is True


def test_server_errors():
    srv = JsonRpcServer()
    assert json.loads(srv.handle_line("{not json"))["error"]["code"] == PARSE_ERROR
    assert json.loads(srv.handle_line('{"jsonrpc": "1.0", "method": "x", "id": 1}'))["error"]["code"] == INVALID_REQUEST
    assert rpc(srv, "nope")["error"]["code"] == METHOD_NOT_FOUND
    assert rpc(srv, "tools/call", {"name": "nope"})["error"]["code"] == INVALID_PARAMS
    assert rpc(srv, "tools/call", {"name": "port_owner", "arguments": {"port": -1}})["error"]["code"] == INVALID_PARAMS
    assert rpc(srv, "tools/call", {"arguments": {}})["error"]["code"] == INVALID_PARAMS
    assert json.loads(srv.handle_line('{"jsonrpc":"2.0","method":"ping","id":1,"params":[1]}'))["error"]["code"] == INVALID_PARAMS
    assert json.loads(srv.handle_line("[]"))["error"]["code"] == INVALID_REQUEST
    assert srv.handle_line("   ") is None
    assert srv.handle_line('{"jsonrpc": "2.0", "method": "nope"}') is None  # notification: no reply


def test_server_batch_and_serve_loop():
    srv = JsonRpcServer()
    batch = [{"jsonrpc": "2.0", "method": "ping", "id": 1}, {"jsonrpc": "2.0", "method": "ping"}, {"jsonrpc": "2.0", "method": "tools/list", "id": 2}]
    out = json.loads(srv.handle_line(json.dumps(batch)))
    assert [r["id"] for r in out] == [1, 2]
    stdin = io.StringIO('{"jsonrpc":"2.0","method":"ping","id":7}\n\n{"jsonrpc":"2.0","method":"shutdown","id":8}\n{"jsonrpc":"2.0","method":"ping","id":9}\n')
    stdout = io.StringIO()
    assert srv.serve(stdin, stdout) == 0
    lines = [json.loads(x) for x in stdout.getvalue().splitlines()]
    assert [r["id"] for r in lines] == [7, 8]  # stops after shutdown


def test_health_hardening(http_server, tmp_path):
    # Port bounds rejected immediately
    ok, detail = check_port(99999)
    assert not ok and "invalid port" in detail
    with pytest.raises(HealthCheckError):
        run_check({"type": "port", "port": 99999})
    with pytest.raises(HealthCheckError):
        run_check({"type": "process", "name": "[bad"})
    # Non-200 HTTP error body is inspected for `contains`
    assert check_http(http_server + "/down", status=503, contains="nope")[0] is True
    assert check_http(http_server + "/down", status=503, contains="missing")[0] is False
    # Directory rejected by file check
    ok, detail = check_file(str(tmp_path))
    assert not ok and "directory" in detail
    # Non-finite or negative max_age / timeout rejected as HealthCheckError
    sample_file = tmp_path / "f.txt"
    sample_file.write_text("hi", encoding="utf-8")
    with pytest.raises(HealthCheckError):
        run_check({"type": "file", "path": str(sample_file), "max_age": float("nan")})
    with pytest.raises(HealthCheckError):
        run_check({"type": "port", "port": 80, "timeout": float("nan")})
    with pytest.raises(HealthCheckError):
        run_check({"type": "command", "argv": ["echo", "hi"], "timeout": 0})
    # Malformed entries in run_checks raise HealthCheckError instead of KeyError/AttributeError
    with pytest.raises(HealthCheckError):
        run_checks([123])  # type: ignore[list-item]
    with pytest.raises(HealthCheckError):
        run_checks([{}])
    # load_checks wraps OSError/JSON errors as HealthCheckError and tolerates UTF-8 BOM
    with pytest.raises(HealthCheckError):
        load_checks(tmp_path / "missing.json")
    bom = tmp_path / "bom_checks.json"
    bom.write_text('\ufeff{"checks": [{"type": "port", "port": 1}]}', encoding="utf-8")
    assert load_checks(bom) == [{"type": "port", "port": 1}]


def test_server_rejects_falsy_non_object_params_and_arguments():
    srv = JsonRpcServer()
    for line in (
        '{"jsonrpc":"2.0","method":"ping","id":1,"params":[]}',
        '{"jsonrpc":"2.0","method":"ping","id":2,"params":false}',
        '{"jsonrpc":"2.0","method":"tools/call","id":3,"params":{"name":"list_collectors","arguments":[]}}',
    ):
        assert json.loads(srv.handle_line(line))["error"]["code"] == INVALID_PARAMS


def test_tool_session_partial_snapshot_does_not_leak_live(tmp_path):
    snap = {
        "schema": "irontools.state-inspector/snapshot",
        "version": 1,
        "created": 1.0,
        "collectors": {"network": {"ok": True, "data": [{"protocol": "tcp", "address": "127.0.0.1", "port": 5432, "pid": os.getpid(), "process": None, "state": "LISTEN"}]}},
    }
    p = tmp_path / "partial.json"
    p.write_text(json.dumps(snap), encoding="utf-8")
    session = ToolSession(snapshot_path=p)
    # Must NOT enrich PID from live host processes when snapshot omits `processes`
    owner = call_tool("port_owner", {"port": 5432}, session)
    assert owner["in_use"] is True and "cmdline" not in owner["owners"][0]
    assert call_tool("git_status", {}, session) == {"is_repo": False}
