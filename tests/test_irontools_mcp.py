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
    "flight_recorder_import",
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
    "gui_mapper_tree",
    "experiment_engine_gate",
    "decision_distiller_rules",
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
    assert len(MCP_TOOL_DEFINITIONS) == 20
    for t in tl["result"]["tools"]:
        assert t["inputSchema"]["type"] == "object"

    # Verify code_indexer_search advertises polyglot lang enum + respect_gitignore
    ci_schema = next(t for t in tl["result"]["tools"] if t["name"] == "code_indexer_search")["inputSchema"]
    for expected_lang in ("python", "js", "ts", "go", "rust", "java", "csharp"):
        assert expected_lang in ci_schema["properties"]["lang"]["enum"]
    assert ci_schema["properties"]["respect_gitignore"]["type"] == "boolean"
    assert ci_schema["properties"]["respect_gitignore"]["default"] is True

    # Resources list & read
    rl = srv.handle_one({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    assert rl is not None
    uris = {r["uri"] for r in rl["result"]["resources"]}
    assert uris == {"irontools://catalog", "irontools://irontrace-spec", "irontools://irontrace-schema"}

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

    schema_res = srv.handle_one(
        {"jsonrpc": "2.0", "id": 61, "method": "resources/read", "params": {"uri": "irontools://irontrace-schema"}}
    )
    assert schema_res is not None
    schema_doc = json.loads(schema_res["result"]["contents"][0]["text"])
    assert schema_doc["$schema"].endswith("2020-12/schema")
    assert set(schema_doc["required"]) == {"v", "run_id", "seq", "ts", "type", "data"}
    assert "runStartData" in schema_doc["$defs"]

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

    # 5. Bool/non-bool strict type rejection across MCP tools
    srv4 = IronToolsMcpServer(workspace=irontools_repo_root)
    trace_fail = "tools/flight-recorder/examples/runs/demo-invoice-failure.jsonl"
    py_repo = "tools/code-indexer/examples/inventory_py"
    for tool_name, bad_args in (
        ("flight_recorder_validate", {"path": trace_fail, "strict_types": "false"}),
        ("flight_recorder_validate", {"path": trace_fail, "strict_types": 1}),
        ("flight_recorder_timeline", {"path": trace_fail, "max_depth": True}),
        ("code_indexer_search", {"repo": py_repo, "query": "price", "limit": True}),
        ("code_indexer_impact", {"repo": py_repo, "symbol": "apply_discount", "depth": False}),
        ("context_optimizer_pack", {"task": "price", "texts": [{"text": "abc"}], "budget": True}),
        ("knowledge_compiler_compile", {"paths": ["tools/knowledge-compiler/examples"], "export_mcp": "false"}),
        ("exception_engine_analyze", {"path": trace_fail, "include_runbooks": "false"}),
        ("workflow_distiller_analyze", {"paths": [trace_fail], "min_examples": True}),
        ("workflow_distiller_analyze", {"paths": [trace_fail], "threshold": True}),
    ):
        res = _call_tool(srv4, tool_name, bad_args)
        assert res["isError"] is True, f"expected strict type rejection for {tool_name}({bad_args})"


# ---------------------------------------------------------------------------
# All 20 MCP tools end-to-end tests
# ---------------------------------------------------------------------------

def test_mcp_all_20_tools(irontools_repo_root: Path, tmp_path: Path) -> None:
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

    # 5. flight_recorder_import (auto-detect OTel sample, in-memory)
    fr_imp = _parse_tool_json(
        _call_tool(
            srv,
            "flight_recorder_import",
            {"path": "tools/flight-recorder/examples/imports/otel_sample.json", "format": "auto"},
        )
    )
    assert fr_imp["detected_format"] == "otel"
    assert fr_imp["validation"]["ok"] is True
    assert fr_imp["event_count"] >= 2
    assert len(fr_imp["events"]) == fr_imp["event_count"]
    assert fr_imp["output_path"] is None

    # 6. objective_verifier_check_trace
    ov_cc = _parse_tool_json(
        _call_tool(
            srv,
            "objective_verifier_check_trace",
            {"trace": trace_over, "root": "tools/objective-verifier/examples/workspace"},
        )
    )
    assert ov_cc["discrepancy"] is True

    # 7. objective_verifier_verify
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

    # 8. code_indexer_search
    py_repo = "tools/code-indexer/examples/inventory_py"
    ci_s = _parse_tool_json(_call_tool(srv, "code_indexer_search", {"repo": py_repo, "query": "discount price"}))
    assert ci_s["symbols_indexed"] > 0
    assert ci_s["respect_gitignore"] is True
    assert len(ci_s["hits"]) > 0

    # 9. code_indexer_cycles
    ci_c = _parse_tool_json(_call_tool(srv, "code_indexer_cycles", {"repo": py_repo}))
    assert "cycle_count" in ci_c
    assert isinstance(ci_c["cycles"], list)

    # 10. code_indexer_impact
    ci_i = _parse_tool_json(
        _call_tool(srv, "code_indexer_impact", {"repo": py_repo, "symbol": "apply_discount", "depth": 3})
    )
    assert len(ci_i["matched"]) >= 1
    assert "impact" in ci_i

    # 11. state_inspector_snapshot (fast subset)
    si_s = _parse_tool_json(_call_tool(srv, "state_inspector_snapshot", {"collectors": ["system", "git"]}))
    assert "summary" in si_s
    assert "snapshot" in si_s

    # 12. state_inspector_diff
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

    # 13. context_optimizer_pack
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

    # 14. knowledge_compiler_compile
    kc_c = _parse_tool_json(
        _call_tool(srv, "knowledge_compiler_compile", {"paths": ["tools/knowledge-compiler/examples"]})
    )
    assert kc_c["procedures_count"] > 0
    assert "mcp" in kc_c

    # 15. gui_mapper_export_tools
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

    # 16. gui_mapper_tree (HTML and desktop UIA)
    gm_tree = _parse_tool_json(
        _call_tool(
            srv,
            "gui_mapper_tree",
            {"path": "tools/gui-mapper/examples/web/login.html"},
        )
    )
    assert gm_tree["total_elements"] > 0
    assert gm_tree["interactive_count"] > 0
    assert gm_tree["tree"]["schema"] == "irontools.gui-mapper/tree"
    gm_desktop = _parse_tool_json(
        _call_tool(
            srv,
            "gui_mapper_tree",
            {"path": "tools/gui-mapper/examples/desktop/calculator-uia.json", "include_tree": False},
        )
    )
    assert gm_desktop["interactive_count"] > 0
    assert "tree" not in gm_desktop

    # 17. experiment_engine_gate (real run_experiment output + policy edge cases)
    from irontools.registry import import_tool

    ee_exp = import_tool("experiment-engine")
    real_exp_res = ee_exp.run_experiment(
        irontools_repo_root / "tools" / "experiment-engine" / "examples" / "sorting" / "experiment.json",
        trials=2,
        warmup=0,
        mode="serial",
    )
    real_exp_path = tmp_path / "real_sorting_results.json"
    ee_exp.save_results(real_exp_res, real_exp_path)
    eg_real = _parse_tool_json(_call_tool(srv, "experiment_engine_gate", {"path": str(real_exp_path)}))
    assert eg_real["verdict"] == "PASS"
    assert eg_real["passed"] is True
    assert len(eg_real["leaderboard"]) >= 2

    exp_results = {
        "experiment": {"name": "demo-sort", "trials": 4, "warmup": 0, "selection": {"correctness_threshold": 0.9}},
        "input_integrity": True,
        "records": [],
        "decision": {
            "status": "winner",
            "winner": "fast_sort",
            "tied": [],
            "ranking": ["fast_sort", "buggy_sort"],
            "justification": "fast_sort won significantly",
            "gate": {
                "fast_sort": {"rate": 1.0, "correct": 4, "total": 4, "errors": 0, "passed": True, "first_failure": ""},
                "buggy_sort": {"rate": 0.5, "correct": 2, "total": 4, "errors": 2, "passed": False, "first_failure": "boom"},
            },
        },
        "summaries": {
            "fast_sort": {"trials": 4, "correct": 4, "errors": {}, "metrics": {}},
            "buggy_sort": {"trials": 4, "correct": 2, "errors": {"err": 2}, "metrics": {}},
        },
    }
    exp_res_path = tmp_path / "exp_results.json"
    exp_res_path.write_text(json.dumps(exp_results), encoding="utf-8")
    eg_pass = _parse_tool_json(
        _call_tool(
            srv,
            "experiment_engine_gate",
            {"path": str(exp_res_path), "candidate": "fast_sort", "require_winner": True, "max_failure_rate": 0.05},
        )
    )
    assert eg_pass["verdict"] == "PASS"
    assert eg_pass["passed"] is True
    assert eg_pass["winner"] == "fast_sort"
    assert eg_pass["reasons"] == []

    eg_fail = _parse_tool_json(
        _call_tool(
            srv,
            "experiment_engine_gate",
            {"path": str(exp_res_path), "fail_on_gated": True, "max_failure_rate": 0.1},
        )
    )
    assert eg_fail["verdict"] == "FAIL"
    assert eg_fail["passed"] is False
    assert any("gated-out" in r for r in eg_fail["reasons"])
    assert any("failure rate" in r for r in eg_fail["reasons"])

    eg_missing_cand = _parse_tool_json(
        _call_tool(srv, "experiment_engine_gate", {"path": str(exp_res_path), "candidate": "nonexistent"})
    )
    assert eg_missing_cand["verdict"] == "FAIL"
    assert any("not found" in r for r in eg_missing_cand["reasons"])

    # Valid results JSON omitting optional "summaries" must return empty leaderboard instead of KeyError
    no_summaries = {k: v for k, v in exp_results.items() if k != "summaries"}
    no_sum_path = tmp_path / "exp_no_summaries.json"
    no_sum_path.write_text(json.dumps(no_summaries), encoding="utf-8")
    eg_no_sum = _parse_tool_json(
        _call_tool(srv, "experiment_engine_gate", {"path": str(no_sum_path), "candidate": "fast_sort"})
    )
    assert eg_no_sum["verdict"] == "PASS"
    assert eg_no_sum["leaderboard"] == []

    # 18. decision_distiller_rules (train from CSV and load saved model)
    csv_path = tmp_path / "tiny_decisions.csv"
    rows = ["amount,category,decision"]
    for i in range(12):
        rows.append(f"{50 + i * 5},office,approve")
        rows.append(f"{5000 + i * 100},travel,reject")
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    dd_trained = _parse_tool_json(
        _call_tool(
            srv,
            "decision_distiller_rules",
            {"data": str(csv_path), "label": "decision", "target_accuracy": 0.9},
        )
    )
    assert dd_trained["mode"] == "trained"
    assert dd_trained["rules_count"] >= 2
    assert "IF " in dd_trained["rules_text"]
    assert dd_trained["coverage"] is not None
    assert dd_trained["cv_accuracy"] >= 0.8

    # Save a model and reload via decision_distiller_rules
    dd_mod = import_tool("decision-distiller")
    ds_obj = dd_mod.load_dataset(csv_path, label="decision")
    saved_model_path = tmp_path / "saved_model.json"
    dd_mod.DecisionModel.train(ds_obj, seed=0, target_accuracy=0.9).save(saved_model_path)
    dd_loaded = _parse_tool_json(
        _call_tool(srv, "decision_distiller_rules", {"model": str(saved_model_path)})
    )
    assert dd_loaded["mode"] == "loaded"
    assert dd_loaded["rules_count"] == dd_trained["rules_count"]
    assert set(dd_loaded["classes"]) == {"approve", "reject"}

    # 19. workflow_distiller_analyze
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

    # 20. exception_engine_analyze
    ee_a = _parse_tool_json(_call_tool(srv, "exception_engine_analyze", {"path": trace_fail}))
    assert ee_a["total_events"] >= 1
    assert ee_a["cluster_count"] >= 1
    assert "runbook" in ee_a["clusters"][0]

    # Tool execution error returns isError=True cleanly instead of crashing server
    err_res = _call_tool(srv, "flight_recorder_validate", {"path": "does_not_exist_9999.jsonl"})
    assert err_res["isError"] is True
    assert "error" in json.loads(err_res["content"][0]["text"])


def test_mcp_code_indexer_polyglot_and_gitignore(tmp_path: Path) -> None:
    repo = tmp_path / "poly_repo"
    repo.mkdir()
    (repo / ".gitignore").write_text("ignored_dir/\n*.gen.py\n", encoding="utf-8")
    (repo / "ignored_dir").mkdir()
    (repo / "ignored_dir" / "secret_calc.py").write_text(
        "def hidden_payroll_formula(x):\n    return x * 2\n", encoding="utf-8"
    )
    (repo / "auto.gen.py").write_text("def generated_stub():\n    return 1\n", encoding="utf-8")
    (repo / "app.py").write_text("def py_compute_tax(amount):\n    return amount * 0.1\n", encoding="utf-8")
    (repo / "web.js").write_text("export function jsComputeTax(amount) { return amount * 0.1; }\n", encoding="utf-8")
    (repo / "typed.ts").write_text("export function tsComputeTax(amount: number): number { return amount * 0.1; }\n", encoding="utf-8")
    (repo / "svc.go").write_text("package svc\n\nfunc GoComputeTax(amount float64) float64 { return amount * 0.1 }\n", encoding="utf-8")
    (repo / "lib.rs").write_text("pub fn rust_compute_tax(amount: f64) -> f64 { amount * 0.1 }\n", encoding="utf-8")
    (repo / "Tax.java").write_text("public class TaxService { public double javaComputeTax(double amount) { return amount * 0.1; } }\n", encoding="utf-8")
    (repo / "Tax.cs").write_text("namespace Billing { public class TaxCalc { public double CSharpComputeTax(double amount) => amount * 0.1; } }\n", encoding="utf-8")

    srv = IronToolsMcpServer(workspace=tmp_path)

    # Default respect_gitignore=True hides ignored_dir/secret_calc.py
    r_ignored = _parse_tool_json(
        _call_tool(srv, "code_indexer_search", {"repo": "poly_repo", "query": "hidden_payroll_formula"})
    )
    assert r_ignored["respect_gitignore"] is True
    assert all(h["name"] != "hidden_payroll_formula" for h in r_ignored["hits"])

    # respect_gitignore=False reveals ignored_dir/secret_calc.py
    r_unignored = _parse_tool_json(
        _call_tool(
            srv,
            "code_indexer_search",
            {"repo": "poly_repo", "query": "hidden_payroll_formula", "respect_gitignore": False},
        )
    )
    assert r_unignored["respect_gitignore"] is False
    assert any(h["name"] == "hidden_payroll_formula" for h in r_unignored["hits"])

    # Polyglot lang filters including js/ts aliases
    for lang_arg, expected_sym in (
        ("python", "py_compute_tax"),
        ("js", "jsComputeTax"),
        ("ts", "tsComputeTax"),
        ("go", "GoComputeTax"),
        ("rust", "rust_compute_tax"),
        ("java", "javaComputeTax"),
        ("csharp", "CSharpComputeTax"),
    ):
        res = _parse_tool_json(
            _call_tool(
                srv,
                "code_indexer_search",
                {"repo": "poly_repo", "query": expected_sym, "lang": lang_arg},
            )
        )
        assert any(h["name"] == expected_sym for h in res["hits"]), f"missing {expected_sym} for lang={lang_arg}: {res}"

    # Invalid lang & non-bool respect_gitignore fail cleanly
    assert _call_tool(srv, "code_indexer_search", {"repo": "poly_repo", "query": "tax", "lang": "cobol"})["isError"] is True
    assert _call_tool(srv, "code_indexer_search", {"repo": "poly_repo", "query": "tax", "respect_gitignore": "yes"})["isError"] is True


def test_mcp_flight_recorder_import_formats_and_confinement(
    irontools_repo_root: Path, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    srv = IronToolsMcpServer(workspace=ws)

    # Import all 6 real-world formats via inline text + confined output write
    imports_dir = irontools_repo_root / "tools" / "flight-recorder" / "examples" / "imports"
    samples = [
        ("otel_sample.json", "otel"),
        ("openai_sample.json", "openai"),
        ("anthropic_sample.json", "anthropic"),
        ("gemini_sample.json", "gemini"),
        ("claude_code_sample.jsonl", "claude-code"),
        ("langgraph_sample.json", "langgraph"),
    ]
    for fname, expected_fmt in samples:
        raw_text = (imports_dir / fname).read_text(encoding="utf-8")
        out_rel = f"out/{expected_fmt}.jsonl"
        res = _parse_tool_json(
            _call_tool(
                srv,
                "flight_recorder_import",
                {"text": raw_text, "format": "auto", "output": out_rel, "include_events": False},
            )
        )
        assert res["detected_format"] == expected_fmt
        assert res["validation"]["ok"] is True
        assert "events" not in res
        written = ws / out_rel
        assert written.is_file()
        assert Path(res["output_path"]).resolve() == written.resolve()

    # Path traversal in output must be blocked
    escape_res = _call_tool(
        srv,
        "flight_recorder_import",
        {
            "text": (imports_dir / "openai_sample.json").read_text(encoding="utf-8"),
            "output": "../escaped.jsonl",
        },
    )
    assert escape_res["isError"] is True
    assert "escapes workspace" in json.loads(escape_res["content"][0]["text"])["error"]
    assert not (tmp_path / "escaped.jsonl").exists()

    # URL schemes (including cdp://) rejected in gui_mapper_tree and gui_mapper_export_tools (no SSRF)
    for url_arg in ("http://127.0.0.1:9222/json", "ws://127.0.0.1:9222/devtools", "cdp://127.0.0.1:9222"):
        assert _call_tool(srv, "gui_mapper_tree", {"path": url_arg})["isError"] is True
        assert _call_tool(srv, "gui_mapper_export_tools", {"path": url_arg})["isError"] is True


def test_mcp_wheel_installed_resources_without_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import irontools.mcp_server as mcp_mod

    monkeypatch.setattr(mcp_mod, "find_repo_root", lambda start=None: None)
    srv = IronToolsMcpServer(workspace=tmp_path)

    spec_resp = srv.handle_one(
        {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "irontools://irontrace-spec"}}
    )
    assert spec_resp is not None
    assert "IronTrace v1 Specification" in spec_resp["result"]["contents"][0]["text"]

    schema_resp = srv.handle_one(
        {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "irontools://irontrace-schema"}}
    )
    assert schema_resp is not None
    schema_obj = json.loads(schema_resp["result"]["contents"][0]["text"])
    assert schema_obj["$schema"].endswith("2020-12/schema")
    assert set(schema_obj["required"]) == {"v", "run_id", "seq", "ts", "type", "data"}
    assert "runStartData" in schema_obj["$defs"]
    assert len(schema_obj["allOf"]) == 11

    cat_resp = srv.handle_one(
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "irontools://catalog"}}
    )
    assert cat_resp is not None
    assert len(json.loads(cat_resp["result"]["contents"][0]["text"])["tools"]) == 15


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
        assert len(r3["result"]["tools"]) == 20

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
