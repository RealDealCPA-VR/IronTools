"""Tests for the zero-dependency native IronTools MCP JSON-RPC 2.0 server."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from irontools.cli import main as cli_main
from irontools.config import loads_toml
from irontools.mcp_server import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCP_CLIENTS,
    MCP_TOOL_DEFINITIONS,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    IronToolsMcpServer,
    _in_memory_roundtrip,
    render_mcp_config,
)

EXPECTED_MCP_TOOLS = {
    "irontools_doctor",
    "flight_recorder_validate",
    "flight_recorder_timeline",
    "flight_recorder_diff",
    "objective_verifier_check_trace",
    "objective_verifier_verify",
    "code_indexer_search",
    "code_indexer_cycles",
    "code_indexer_impact",
    "state_inspector_snapshot",
    "state_inspector_diff",
    "context_optimizer_pack",
    "knowledge_compiler_compile",
    "gui_mapper_export_tools",
    "workflow_distiller_analyze",
    "exception_engine_analyze",
}


def _call_tool(server: IronToolsMcpServer, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    resp = server.handle_one(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert resp is not None and "result" in resp, f"unexpected response: {resp}"
    return resp["result"]


def _parse_tool_json(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is False, f"tool returned error: {result}"
    assert result["content"][0]["type"] == "text"
    parsed = json.loads(result["content"][0]["text"])
    assert isinstance(parsed, dict)
    return parsed


# ---------------------------------------------------------------------------
# Protocol lifecycle & dual transport framing tests
# ---------------------------------------------------------------------------

def test_mcp_lifecycle_and_errors(irontools_repo_root: Path) -> None:
    srv = IronToolsMcpServer(workspace=irontools_repo_root)

    init_resp = srv.handle_one(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "pytest"}},
        }
    )
    assert init_resp is not None
    assert init_resp["result"]["protocolVersion"] == "2024-11-05"
    assert init_resp["result"]["serverInfo"]["name"] == "irontools"
    assert "tools" in init_resp["result"]["capabilities"]
    assert "resources" in init_resp["result"]["capabilities"]

    # Notification produces no response
    assert srv.handle_one({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    # Ping
    ping_resp = srv.handle_one({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

    # Tools list
    tl = srv.handle_one({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert tl is not None
    tool_names = {t["name"] for t in tl["result"]["tools"]}
    assert tool_names == EXPECTED_MCP_TOOLS
    assert len(MCP_TOOL_DEFINITIONS) == 16
    for t in tl["result"]["tools"]:
        assert t["inputSchema"]["type"] == "object"

    # Resources list & read
    rl = srv.handle_one({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    assert rl is not None
    uris = {r["uri"] for r in rl["result"]["resources"]}
    assert uris == {"irontools://catalog", "irontools://irontrace-spec"}

    cat = srv.handle_one(
        {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "irontools://catalog"}}
    )
    assert cat is not None
    cat_doc = json.loads(cat["result"]["contents"][0]["text"])
    assert len(cat_doc["tools"]) == 15

    spec = srv.handle_one(
        {"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "irontools://irontrace-spec"}}
    )
    assert spec is not None
    assert "IronTrace" in spec["result"]["contents"][0]["text"]
    assert "run_start" in spec["result"]["contents"][0]["text"]

    # Error handling
    assert srv.handle_one({"jsonrpc": "2.0", "id": 7, "method": "no/such/method"})["error"]["code"] == METHOD_NOT_FOUND
    assert srv.handle_one({"id": 8})["error"]["code"] == INVALID_REQUEST
    assert (
        srv.handle_one(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "no_such_tool"}}
        )["error"]["code"]
        == INVALID_PARAMS
    )
    assert (
        srv.handle_one(
            {"jsonrpc": "2.0", "id": 10, "method": "resources/read", "params": {"uri": "irontools://nope"}}
        )["error"]["code"]
        == INVALID_PARAMS
    )

    # Shutdown
    sh = srv.handle_one({"jsonrpc": "2.0", "id": 11, "method": "shutdown"})
    assert sh == {"jsonrpc": "2.0", "id": 11, "result": {}}
    assert srv.shutdown_requested is True


def test_mcp_dual_framing_newline_and_content_length(irontools_repo_root: Path) -> None:
    srv = IronToolsMcpServer(workspace=irontools_repo_root)

    # 1. Newline-delimited JSON-RPC + parse error recovery
    raw_ndjson = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"
        + "{not valid json\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "shutdown"}) + "\n"
    ).encode("utf-8")
    out_ndjson = _in_memory_roundtrip(srv, raw_ndjson).decode("utf-8").splitlines()
    assert len(out_ndjson) == 3
    assert json.loads(out_ndjson[0]) == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert json.loads(out_ndjson[1])["error"]["code"] == PARSE_ERROR
    assert json.loads(out_ndjson[2]) == {"jsonrpc": "2.0", "id": 2, "result": {}}

    # 2. Content-Length HTTP-style framing (with multi-byte UTF-8 text)
    srv2 = IronToolsMcpServer(workspace=irontools_repo_root)
    req_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": "cl-1",
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "caf\u00e9-client"}},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    framed_req = f"Content-Length: {len(req_body)}\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n".encode(
        "ascii"
    ) + req_body
    out_framed = _in_memory_roundtrip(srv2, framed_req)
    header_part, _, body_part = out_framed.partition(b"\r\n\r\n")
    assert header_part.lower().startswith(b"content-length:")
    declared_len = int(header_part.split(b":", 1)[1].strip())
    assert declared_len == len(body_part)
    resp = json.loads(body_part.decode("utf-8"))
    assert resp["id"] == "cl-1"
    assert resp["result"]["serverInfo"]["name"] == "irontools"


def test_mcp_framing_resilience_stdout_isolation_and_bool_rejection(irontools_repo_root: Path) -> None:
    # 1. Malformed newline line containing ':' must NOT swallow subsequent valid request
    srv = IronToolsMcpServer(workspace=irontools_repo_root)
    raw = b'bad: json\n{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
    lines = _in_memory_roundtrip(srv, raw).decode("utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["error"]["code"] == PARSE_ERROR
    assert json.loads(lines[1]) == {"jsonrpc": "2.0", "id": 1, "result": {}}

    # 2. Negative Content-Length must NOT drain stdin; subsequent ping still processed
    srv2 = IronToolsMcpServer(workspace=irontools_repo_root)
    ping_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}).encode("utf-8")
    raw_neg = (
        b"Content-Length: -5\r\n\r\n"
        + f"Content-Length: {len(ping_body)}\r\n\r\n".encode("ascii")
        + ping_body
    )
    out_neg = _in_memory_roundtrip(srv2, raw_neg)
    # Parse both framed responses cleanly
    import io

    out_stream = io.BytesIO(out_neg)
    f1 = IronToolsMcpServer._read_next_frame(out_stream)
    f2 = IronToolsMcpServer._read_next_frame(out_stream)
    assert f1 is not None and f1[1] is True
    assert json.loads(f1[0])["error"]["code"] == PARSE_ERROR
    assert f2 is not None and f2[1] is True
    assert json.loads(f2[0]) == {"jsonrpc": "2.0", "id": 2, "result": {}}

    # 3. Partial-read stream (1 byte per read()) works with Content-Length framing
    class _OneByteReader(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            if size is not None and size > 1:
                return super().read(1)
            return super().read(size)

    req_body = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}).encode("utf-8")
    framed = f"Content-Length: {len(req_body)}\r\n\r\n".encode("ascii") + req_body
    out_partial = io.BytesIO()
    IronToolsMcpServer(workspace=irontools_repo_root).serve(stdin=_OneByteReader(framed), stdout=out_partial)
    f_partial = IronToolsMcpServer._read_next_frame(io.BytesIO(out_partial.getvalue()))
    assert f_partial is not None and json.loads(f_partial[0]) == {"jsonrpc": "2.0", "id": 3, "result": {}}

    # 4. Stray print() inside a tool handler is redirected away from JSON-RPC stdout
    srv3 = IronToolsMcpServer(workspace=irontools_repo_root)
    orig_doctor = srv3._handlers["irontools_doctor"]

    def _noisy_doctor(args: dict[str, Any]) -> dict[str, Any]:
        print("STRAY STDOUT NOISE")
        return orig_doctor(args)

    srv3._handlers["irontools_doctor"] = _noisy_doctor
    call_req = (
        json.dumps(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "irontools_doctor", "arguments": {}}}
        )
        + "\n"
    ).encode("utf-8")
    out_noisy = _in_memory_roundtrip(srv3, call_req).decode("utf-8")
    assert "STRAY STDOUT NOISE" not in out_noisy
    parsed_noisy = json.loads(out_noisy.strip())
    assert parsed_noisy["id"] == 4 and parsed_noisy["result"]["isError"] is False

    # 5. Bool values rejected for integer/numeric params across tools
    srv4 = IronToolsMcpServer(workspace=irontools_repo_root)
    trace_fail = "tools/flight-recorder/examples/runs/demo-invoice-failure.jsonl"
    py_repo = "tools/code-indexer/examples/inventory_py"
    for tool_name, bad_args in (
        ("flight_recorder_timeline", {"path": trace_fail, "max_depth": True}),
        ("code_indexer_search", {"repo": py_repo, "query": "price", "limit": True}),
        ("code_indexer_impact", {"repo": py_repo, "symbol": "apply_discount", "depth": False}),
        ("context_optimizer_pack", {"task": "price", "texts": [{"text": "abc"}], "budget": True}),
        ("workflow_distiller_analyze", {"paths": [trace_fail], "min_examples": True}),
        ("workflow_distiller_analyze", {"paths": [trace_fail], "threshold": True}),
    ):
        res = _call_tool(srv4, tool_name, bad_args)
        assert res["isError"] is True, f"expected bool rejection for {tool_name}({bad_args})"


# ---------------------------------------------------------------------------
# All 16 MCP tools end-to-end tests
# ---------------------------------------------------------------------------

def test_mcp_all_16_tools(irontools_repo_root: Path, tmp_path: Path) -> None:
    srv = IronToolsMcpServer(workspace=irontools_repo_root)

    # 1. irontools_doctor
    doc = _parse_tool_json(_call_tool(srv, "irontools_doctor"))
    assert doc["tools_healthy"] == 15
    assert doc["tools_total"] == 15

    # 2. flight_recorder_validate
    trace_fail = "tools/flight-recorder/examples/runs/demo-invoice-failure.jsonl"
    trace_over = "tools/objective-verifier/examples/traces/agent_overclaims.jsonl"
    val = _parse_tool_json(_call_tool(srv, "flight_recorder_validate", {"path": trace_fail}))
    assert val["ok"] is True
    assert val["events"] > 0

    # 3. flight_recorder_timeline
    tl = _parse_tool_json(_call_tool(srv, "flight_recorder_timeline", {"path": trace_fail, "charset": "ascii"}))
    assert tl["run_id"]
    assert tl["timeline"]

    # 4. flight_recorder_diff
    diff = _parse_tool_json(
        _call_tool(srv, "flight_recorder_diff", {"path_a": trace_fail, "path_b": trace_over})
    )
    assert diff["a"] != diff["b"]
    assert "status" in diff
    assert "rendered" in diff

    # 5. objective_verifier_check_trace
    ov_cc = _parse_tool_json(
        _call_tool(
            srv,
            "objective_verifier_check_trace",
            {"trace": trace_over, "root": "tools/objective-verifier/examples/workspace"},
        )
    )
    assert ov_cc["discrepancy"] is True

    # 6. objective_verifier_verify
    sample_file = tmp_path / "hello.txt"
    sample_file.write_text("hello irontools\n", encoding="utf-8")
    ov_v = _parse_tool_json(
        _call_tool(
            srv,
            "objective_verifier_verify",
            {"text": "hello.txt exists", "root": str(tmp_path)},
        )
    )
    assert ov_v["verdict"] == "ACHIEVED"

    # 7. code_indexer_search
    py_repo = "tools/code-indexer/examples/inventory_py"
    ci_s = _parse_tool_json(_call_tool(srv, "code_indexer_search", {"repo": py_repo, "query": "discount price"}))
    assert ci_s["symbols_indexed"] > 0
    assert len(ci_s["hits"]) > 0

    # 8. code_indexer_cycles
    ci_c = _parse_tool_json(_call_tool(srv, "code_indexer_cycles", {"repo": py_repo}))
    assert "cycle_count" in ci_c
    assert isinstance(ci_c["cycles"], list)

    # 9. code_indexer_impact
    ci_i = _parse_tool_json(
        _call_tool(srv, "code_indexer_impact", {"repo": py_repo, "symbol": "apply_discount", "depth": 3})
    )
    assert len(ci_i["matched"]) >= 1
    assert "impact" in ci_i

    # 10. state_inspector_snapshot (fast subset)
    si_s = _parse_tool_json(_call_tool(srv, "state_inspector_snapshot", {"collectors": ["system", "git"]}))
    assert "summary" in si_s
    assert "snapshot" in si_s

    # 11. state_inspector_diff
    si_d = _parse_tool_json(
        _call_tool(
            srv,
            "state_inspector_diff",
            {
                "old_path": "tools/state-inspector/examples/snapshots/before.json",
                "new_path": "tools/state-inspector/examples/snapshots/after.json",
            },
        )
    )
    assert isinstance(si_d, dict)

    # 12. context_optimizer_pack
    co_p = _parse_tool_json(
        _call_tool(
            srv,
            "context_optimizer_pack",
            {
                "task": "apply discount to item price",
                "paths": [py_repo],
                "texts": [{"path": "notes.md", "text": "Discounts apply before tax.", "lang": "markdown"}],
                "budget": 600,
            },
        )
    )
    assert co_p["tokens_used"] <= 600
    assert co_p["packed"]

    # 13. knowledge_compiler_compile
    kc_c = _parse_tool_json(
        _call_tool(srv, "knowledge_compiler_compile", {"paths": ["tools/knowledge-compiler/examples"]})
    )
    assert kc_c["procedures_count"] > 0
    assert "mcp" in kc_c

    # 14. gui_mapper_export_tools
    gm_mcp = _parse_tool_json(
        _call_tool(
            srv,
            "gui_mapper_export_tools",
            {"path": "tools/gui-mapper/examples/web/login.html", "format": "mcp"},
        )
    )
    assert gm_mcp["count"] > 0
    gm_oai = _parse_tool_json(
        _call_tool(
            srv,
            "gui_mapper_export_tools",
            {"path": "tools/gui-mapper/examples/web/login.html", "format": "openai"},
        )
    )
    assert gm_oai["count"] == gm_mcp["count"]

    # 15. workflow_distiller_analyze
    wd_a = _parse_tool_json(
        _call_tool(
            srv,
            "workflow_distiller_analyze",
            {
                "paths": ["tools/workflow-distiller/examples/traces/support/train"],
                "prices": "tools/workflow-distiller/examples/prices.json",
            },
        )
    )
    assert wd_a["totals"]["saved"]["calls"] > 0

    # 16. exception_engine_analyze
    ee_a = _parse_tool_json(_call_tool(srv, "exception_engine_analyze", {"path": trace_fail}))
    assert ee_a["total_events"] >= 1
    assert ee_a["cluster_count"] >= 1
    assert "runbook" in ee_a["clusters"][0]

    # Tool execution error returns isError=True cleanly instead of crashing server
    err_res = _call_tool(srv, "flight_recorder_validate", {"path": "does_not_exist_9999.jsonl"})
    assert err_res["isError"] is True
    assert "error" in json.loads(err_res["content"][0]["text"])


# ---------------------------------------------------------------------------
# Real stdio subprocess MCP session test
# ---------------------------------------------------------------------------

def test_mcp_real_stdio_subprocess_session(irontools_repo_root: Path) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(irontools_repo_root / "src")
    proc = subprocess.Popen(
        [sys.executable, "-m", "irontools", "mcp", "serve", "--workspace", str(irontools_repo_root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(irontools_repo_root),
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    def send(obj: dict[str, Any]) -> None:
        proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def recv() -> dict[str, Any]:
        line = proc.stdout.readline()
        assert line, f"EOF waiting for MCP response; stderr={proc.stderr.read().decode('utf-8', 'replace')}"
        return json.loads(line.decode("utf-8"))

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        r1 = recv()
        assert r1["id"] == 1
        assert r1["result"]["serverInfo"]["name"] == "irontools"

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert recv()["result"] == {}

        send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        r3 = recv()
        assert len(r3["result"]["tools"]) == 16

        send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "flight_recorder_validate",
                    "arguments": {"path": "tools/flight-recorder/examples/runs/demo-invoice-failure.jsonl"},
                },
            }
        )
        r4 = recv()
        assert r4["result"]["isError"] is False
        assert json.loads(r4["result"]["content"][0]["text"])["ok"] is True

        send({"jsonrpc": "2.0", "id": 5, "method": "shutdown"})
        assert recv()["result"] == {}
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# MCP client config generator tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("client", list(MCP_CLIENTS))
def test_mcp_config_generator_all_clients(
    client: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["mcp", "config", "--client", client, "--workspace", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out == render_mcp_config(client=client, workspace=tmp_path)
    if client == "codex":
        parsed_fb = loads_toml(out, force_fallback=True)
        parsed_std = loads_toml(out, force_fallback=False)
        assert parsed_fb == parsed_std
        assert parsed_fb["mcp_servers"]["irontools"]["command"] == "irontools"
        assert "serve" in parsed_fb["mcp_servers"]["irontools"]["args"]
    else:
        doc = json.loads(out)
        if client == "generic":
            assert doc["command"] == "irontools"
            assert doc["transport"] == "stdio"
        else:
            assert doc["mcpServers"]["irontools"]["command"] == "irontools"
            assert "serve" in doc["mcpServers"]["irontools"]["args"]
