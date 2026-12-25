"""Tests for zero-code trace importers (all 6 formats + auto-detection + CLI)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from flight_recorder import (
    IMPORT_FORMATS,
    Redactor,
    RunStore,
    TraceImportError,
    detect_format,
    import_data,
    import_file,
    import_text,
    loads_run,
    validate_file,
)
from flight_recorder.validate import validate_events

ROOT = Path(__file__).resolve().parents[1]

SAMPLES = [
    ("otel", "otel_sample.json"),
    ("openai", "openai_sample.json"),
    ("anthropic", "anthropic_sample.json"),
    ("gemini", "gemini_sample.json"),
    ("claude-code", "claude_code_sample.jsonl"),
    ("langgraph", "langgraph_sample.json"),
]


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "flight_recorder", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        env=env,
        timeout=120,
    )


@pytest.mark.parametrize("expected_fmt,filename", SAMPLES)
def test_all_sample_fixtures_auto_detect_and_validate_cleanly(
    examples_dir: Path, tmp_path: Path, expected_fmt: str, filename: str
) -> None:
    src = examples_dir / "imports" / filename
    assert src.is_file(), f"missing fixture {src}"
    assert detect_format(src) == expected_fmt

    out_auto = tmp_path / f"{expected_fmt}_auto.jsonl"
    run_auto, detected, written = import_file(src, fmt="auto", output=out_auto)
    assert detected == expected_fmt
    assert written == out_auto
    rep = validate_file(out_auto)
    assert rep.ok, rep.render()
    assert rep.errors == [], rep.render()
    assert rep.warnings == [], rep.render()
    assert run_auto.status == "success"
    assert len(run_auto.llm_calls) >= 1
    assert len(run_auto.tool_calls) >= 1

    # Explicit format must also succeed identically
    out_exp = tmp_path / f"{expected_fmt}_explicit.jsonl"
    run_exp, detected2, _ = import_file(src, fmt=expected_fmt, output=out_exp)
    assert detected2 == expected_fmt
    rep2 = validate_file(out_exp)
    assert rep2.ok and rep2.errors == [] and rep2.warnings == []
    assert len(run_exp.events) == len(run_auto.events)


def test_otel_flat_spans_and_error_handling(tmp_path: Path) -> None:
    payload = [
        {
            "trace_id": "abc123",
            "span_id": "s_root",
            "name": "agent_run",
            "start_time": "2026-01-01T00:00:00Z",
            "end_time": "2026-01-01T00:00:02Z",
            "attributes": {"gen_ai.agent.name": "ops-bot"},
        },
        {
            "trace_id": "abc123",
            "span_id": "s_tool",
            "parent_span_id": "s_root",
            "name": "execute_tool",
            "start_time": "2026-01-01T00:00:00.5Z",
            "end_time": "2026-01-01T00:00:01.0Z",
            "attributes": {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "query_db",
                "gen_ai.tool.call.arguments": {"sql": "SELECT 1"},
            },
            "status": {"code": "ERROR", "message": "connection refused"},
        },
    ]
    assert detect_format(payload) == "otel"
    run, fmt = import_data(payload, fmt="auto")
    assert fmt == "otel"
    assert run.status == "failure"
    assert run.agent == "ops-bot"
    tr = run.of_type("tool_result")[0]
    assert tr.data["ok"] is False and tr.data["output"] is None and "connection refused" in tr.data["error"]
    assert len(run.of_type("error")) == 1
    out = tmp_path / "otel_err.jsonl"
    out.write_text(run.to_jsonl(), encoding="utf-8")
    rep = validate_file(out)
    assert rep.ok and rep.errors == [] and rep.warnings == []


def test_openai_responses_api_and_bare_messages(tmp_path: Path) -> None:
    responses_log = [
        {
            "id": "resp_1",
            "object": "response",
            "created_at": 1766600200,
            "model": "gpt-4o",
            "input": [{"role": "user", "content": "Check stock for AAPL"}],
            "output": [
                {"type": "reasoning", "summary": "Call get_quote for AAPL"},
                {"type": "function_call", "call_id": "fc_1", "name": "get_quote", "arguments": '{"symbol":"AAPL"}'},
            ],
            "usage": {"input_tokens": 15, "output_tokens": 12},
        },
        {
            "id": "resp_2",
            "object": "response",
            "created_at": 1766600201,
            "model": "gpt-4o",
            "input": [{"type": "function_call_output", "call_id": "fc_1", "output": '{"price": 210.5}'}],
            "output": [
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "AAPL is $210.50."}]}
            ],
            "usage": {"input_tokens": 30, "output_tokens": 8},
        },
    ]
    assert detect_format(responses_log) == "openai"
    run, _ = import_data(responses_log, fmt="auto")
    assert run.status == "success"
    assert run.outcome == "AAPL is $210.50."
    assert len(run.llm_calls) == 2
    assert len(run.tool_calls) == 1 and run.tool_calls[0].data["args"] == {"symbol": "AAPL"}
    assert len(run.of_type("decision")) == 1
    out = tmp_path / "resp.jsonl"
    out.write_text(run.to_jsonl(), encoding="utf-8")
    rep = validate_file(out)
    assert rep.ok and rep.errors == [] and rep.warnings == []

    # Bare message list with failed tool call & missing usage
    bare = [
        {"role": "user", "content": "Run calc"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "calc", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "division by zero", "is_error": True},
        {"role": "assistant", "content": "Failed to compute."},
    ]
    assert detect_format(bare) == "openai"
    run2, _ = import_data(bare, fmt="auto")
    tr = run2.of_type("tool_result")[0]
    assert tr.data["ok"] is False and tr.data["output"] is None and "division by zero" in tr.data["error"]
    rep2 = validate_events((i, e.to_dict()) for i, e in enumerate(run2.events, start=1))
    assert rep2.ok and rep2.errors == [] and rep2.warnings == []


def test_anthropic_single_response_and_failed_tool_result() -> None:
    single = {
        "id": "msg_single",
        "type": "message",
        "role": "assistant",
        "model": "claude-3-5-haiku-20241022",
        "content": [{"type": "text", "text": "Hello!"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 3},
    }
    assert detect_format(single) == "anthropic"
    run, _ = import_data(single)
    assert run.outcome == "Hello!"
    assert run.llm_calls[0].data["tokens_in"] == 10
    rep = validate_events((i, e.to_dict()) for i, e in enumerate(run.events, start=1))
    assert rep.ok and rep.errors == [] and rep.warnings == []

    failed_tool = {
        "model": "claude-3-5-sonnet-20241022",
        "messages": [
            {"role": "user", "content": "Read /nope"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "tu1", "name": "read", "input": {"p": "/nope"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "FileNotFound", "is_error": True}]},
            {"role": "assistant", "content": [{"type": "text", "text": "File not found."}]},
        ],
    }
    run2, fmt2 = import_data(failed_tool)
    assert fmt2 == "anthropic"
    tr = run2.of_type("tool_result")[0]
    assert tr.data["ok"] is False and tr.data["output"] is None and "FileNotFound" in tr.data["error"]
    rep2 = validate_events((i, e.to_dict()) for i, e in enumerate(run2.events, start=1))
    assert rep2.ok and rep2.errors == [] and rep2.warnings == []


def test_gemini_snake_case_and_error_tool_response() -> None:
    log = {
        "model_version": "gemini-2.5-pro",
        "contents": [
            {"role": "user", "parts": [{"text": "Fetch status"}]},
            {"role": "model", "parts": [{"function_call": {"name": "status_api", "args": {"svc": "auth"}}}]},
            {"role": "user", "parts": [{"function_response": {"name": "status_api", "response": {"error": "503 unavailable"}}}]},
        ],
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": "Auth service is currently unavailable."}]}}
        ],
    }
    assert detect_format(log) == "gemini"
    run, _ = import_data(log)
    tr = run.of_type("tool_result")[0]
    assert tr.data["ok"] is False and tr.data["output"] is None and "503" in tr.data["error"]
    # Missing usageMetadata must fall back to estimated positive tokens
    assert all(c.data["tokens_in"] >= 0 and c.data["tokens_out"] >= 0 for c in run.llm_calls)
    rep = validate_events((i, e.to_dict()) for i, e in enumerate(run.events, start=1))
    assert rep.ok and rep.errors == [] and rep.warnings == []


def test_codex_jsonl_and_langgraph_steps() -> None:
    codex_jsonl = "\n".join(
        json.dumps(x)
        for x in [
            {"type": "session_meta", "timestamp": "2026-01-15T09:00:00Z", "payload": {"id": "cx-99"}},
            {"type": "response_item", "timestamp": "2026-01-15T09:00:01Z", "payload": {"type": "message", "role": "user", "content": "Run tests"}},
            {"type": "item.completed", "timestamp": "2026-01-15T09:00:02Z", "item": {"type": "reasoning", "text": "Execute pytest"}},
            {"type": "item.completed", "timestamp": "2026-01-15T09:00:03Z", "item": {"type": "command_execution", "id": "cmd1", "command": "pytest", "exit_code": 1, "aggregated_output": "1 failed"}},
            {"type": "turn.completed", "usage": {"input_tokens": 40, "output_tokens": 15}},
            {"type": "item.completed", "timestamp": "2026-01-15T09:00:04Z", "item": {"type": "agent_message", "text": "1 test failed."}},
            {"type": "turn.failed", "timestamp": "2026-01-15T09:00:05Z", "error": {"message": "test suite failed"}},
        ]
    )
    run_cx, fmt_cx = import_text(codex_jsonl)
    assert fmt_cx == "claude-code"
    assert run_cx.agent == "codex"
    assert run_cx.status == "failure"
    assert run_cx.of_type("tool_result")[0].data["ok"] is False
    rep_cx = validate_events((i, e.to_dict()) for i, e in enumerate(run_cx.events, start=1))
    assert rep_cx.ok and rep_cx.errors == [] and rep_cx.warnings == []

    lg_steps = {
        "thread_id": "thr-7",
        "graph": "triage_graph",
        "steps": [
            {"node": "classify", "type": "llm", "model": "gpt-4o-mini", "input": "ticket #1", "output": "billing", "latency_ms": 120},
            {"node": "route", "type": "decision", "thought": "route to billing team", "chosen": "billing"},
            {"node": "update", "type": "state", "state": {"queue": "billing"}},
            {"node": "assign", "type": "tool", "tool": "assign_ticket", "args": {"id": 1}, "output": {"assigned": True}, "latency_ms": 35},
        ],
    }
    assert detect_format(lg_steps) == "langgraph"
    run_lg, fmt_lg = import_data(lg_steps)
    assert fmt_lg == "langgraph" and run_lg.run_id == "thr-7"
    assert len(run_lg.of_type("state_change")) == 1
    assert len(run_lg.of_type("decision")) == 1
    rep_lg = validate_events((i, e.to_dict()) for i, e in enumerate(run_lg.events, start=1))
    assert rep_lg.ok and rep_lg.errors == [] and rep_lg.warnings == []


def test_importer_edge_cases_and_redaction() -> None:
    # Empty, malformed, unrecognizable inputs raise TraceImportError
    for bad in ("", "   \n", "{not valid json", "{}", "[]", '{"unrelated": 123}'):
        with pytest.raises(TraceImportError):
            import_text(bad, fmt="auto")

    with pytest.raises(TraceImportError):
        import_data({"choices": []}, fmt="bogus")

    # Unanswered tool_call, duplicate call_ids, orphan tool_result, backwards timestamps -> 0 errors & 0 warnings
    tricky = {
        "model": "gpt-4o",
        "messages": [
            {"role": "user", "content": "Use sk-proj-SECRETKEY1234567890abcdef and api_key=mysecret123", "timestamp": 2000.0},
            {
                "role": "assistant",
                "content": None,
                "timestamp": 1990.0,  # out-of-order timestamp
                "tool_calls": [
                    {"id": "dup", "function": {"name": "t1", "arguments": '{"api_key": "topsecretvalue"}'}},
                    {"id": "dup", "function": {"name": "t2", "arguments": "not-json-args"}},
                ],
            },
            {"role": "tool", "tool_call_id": "orphan_99", "content": "unexpected result"},
        ],
    }
    run, _ = import_data(tricky, fmt="openai")
    rep = validate_events((i, e.to_dict()) for i, e in enumerate(run.events, start=1))
    assert rep.ok, rep.render()
    assert rep.errors == [] and rep.warnings == [], rep.render()
    raw_jsonl = run.to_jsonl()
    assert "SECRETKEY1234567890abcdef" not in raw_jsonl
    assert "topsecretvalue" not in raw_jsonl
    assert "REDACTED" in raw_jsonl

    # Redactor.disabled() preserves text
    run_unredacted, _ = import_data(tricky, fmt="openai", redactor=Redactor.disabled())
    assert "SECRETKEY1234567890abcdef" in run_unredacted.to_jsonl()


def test_import_cli_all_formats_store_stdout_and_errors(examples_dir: Path, tmp_path: Path) -> None:
    # --help smoke check
    h = cli("import", "--help")
    assert h.returncode == 0
    for fmt in IMPORT_FORMATS:
        assert fmt in h.stdout

    store_dir = tmp_path / "store"
    for expected_fmt, filename in SAMPLES:
        src = examples_dir / "imports" / filename
        out = tmp_path / f"cli_{expected_fmt}.jsonl"
        proc = cli("import", str(src), "--format", "auto", "-o", str(out), "--json")
        assert proc.returncode == 0, proc.stderr
        meta = json.loads(proc.stdout)
        assert meta["format"] == expected_fmt
        assert meta["valid"] is True and meta["errors"] == 0 and meta["warnings"] == 0
        # Validate with CLI too
        vproc = cli("validate", str(out), "--json")
        assert vproc.returncode == 0, vproc.stderr
        vrep = json.loads(vproc.stdout)[0]
        assert vrep["ok"] is True and vrep["errors"] == 0 and vrep["warnings"] == 0

    # Import directly into --store
    src = examples_dir / "imports" / "openai_sample.json"
    p_store = cli("import", str(src), "--store", str(store_dir), "--run-id", "imported-oai-1", "--json")
    assert p_store.returncode == 0, p_store.stderr
    assert json.loads(p_store.stdout)["run_id"] == "imported-oai-1"
    store = RunStore(store_dir, create=False)
    assert store.get("imported-oai-1") is not None

    # Import to stdout when neither -o nor --store is given
    p_stdout = cli("import", str(src), "--format", "openai")
    assert p_stdout.returncode == 0, p_stdout.stderr
    streamed = loads_run(p_stdout.stdout)
    assert streamed.status == "success" and len(streamed.llm_calls) == 2

    # Clean error handling on bad/missing files
    bad_file = tmp_path / "bad.json"
    bad_file.write_text('{"unknown": true}\n', encoding="utf-8")
    p_bad = cli("import", str(bad_file))
    assert p_bad.returncode == 2 and "error:" in p_bad.stderr and "Traceback" not in p_bad.stderr
    p_miss = cli("import", str(tmp_path / "missing.json"))
    assert p_miss.returncode == 2 and "error:" in p_miss.stderr


def test_py310_iso_timestamp_normalization() -> None:
    from flight_recorder.importers import _normalize_iso_ts, _parse_ts

    assert _normalize_iso_ts("2026-01-01T00:00:00.5Z") == "2026-01-01T00:00:00.500000+00:00"
    assert _normalize_iso_ts("2026-01-01T00:00:00.123456789Z") == "2026-01-01T00:00:00.123456+00:00"
    assert _normalize_iso_ts("2026-01-01T00:00:00.12+0530") == "2026-01-01T00:00:00.120000+05:30"
    assert _normalize_iso_ts("2026-01-01T00:00:00-0400") == "2026-01-01T00:00:00-04:00"
    assert _normalize_iso_ts("2026-01-01 00:00:00.5+02") == "2026-01-01T00:00:00.500000+02:00"

    t0 = _parse_ts("2026-01-01T00:00:00.5Z")
    t1 = _parse_ts("2026-01-01T00:00:01.0Z")
    assert t0 is not None and t1 is not None
    assert round((t1 - t0) * 1000.0, 1) == 500.0

    # Verify OTel span using .5Z/.0Z computes exact 500.0ms duration
    otel_payload = [
        {
            "trace_id": "ts1",
            "span_id": "s1",
            "name": "execute_tool",
            "start_time": "2026-01-01T00:00:00.5Z",
            "end_time": "2026-01-01T00:00:01.0Z",
            "attributes": {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "ping", "gen_ai.tool.call.result": "pong"},
        }
    ]
    run, _ = import_data(otel_payload, fmt="otel")
    assert run.of_type("tool_result")[0].data["latency_ms"] == 500.0


def test_multiturn_cumulative_turns_openai_anthropic_gemini() -> None:
    # 1. OpenAI 3-turn cumulative log
    oai_turns = {
        "turns": [
            {
                "request": {"model": "gpt-4o", "messages": [{"role": "user", "content": "Paris weather and time?"}]},
                "response": {
                    "object": "chat.completion",
                    "model": "gpt-4o",
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{"id": "c1", "function": {"name": "get_weather", "arguments": '{"city":"Paris"}'}}],
                        }
                    }],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 8},
                },
            },
            {
                "request": {
                    "model": "gpt-4o",
                    "messages": [
                        {"role": "user", "content": "Paris weather and time?"},
                        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "get_weather", "arguments": '{"city":"Paris"}'}}]},
                        {"role": "tool", "tool_call_id": "c1", "name": "get_weather", "content": '{"temp": 18}'},
                    ],
                },
                "response": {
                    "object": "chat.completion",
                    "model": "gpt-4o",
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{"id": "c2", "function": {"name": "get_time", "arguments": '{"city":"Paris"}'}}],
                        }
                    }],
                    "usage": {"prompt_tokens": 25, "completion_tokens": 8},
                },
            },
            {
                "request": {
                    "model": "gpt-4o",
                    "messages": [
                        {"role": "user", "content": "Paris weather and time?"},
                        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "get_weather", "arguments": '{"city":"Paris"}'}}]},
                        {"role": "tool", "tool_call_id": "c1", "name": "get_weather", "content": '{"temp": 18}'},
                        {"role": "assistant", "content": None, "tool_calls": [{"id": "c2", "function": {"name": "get_time", "arguments": '{"city":"Paris"}'}}]},
                        {"role": "tool", "tool_call_id": "c2", "name": "get_time", "content": '"14:00"'},
                    ],
                },
                "response": {
                    "object": "chat.completion",
                    "model": "gpt-4o",
                    "choices": [{"message": {"role": "assistant", "content": "Paris is 18C at 14:00."}}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 10},
                },
            },
        ]
    }
    run_oai, fmt_oai = import_data(oai_turns)
    assert fmt_oai == "openai"
    assert len(run_oai.llm_calls) == 3
    assert len(run_oai.tool_calls) == 2
    assert [tr.data["ok"] for tr in run_oai.of_type("tool_result")] == [True, True]
    assert len(run_oai.llm_calls[-1].data["prompt"]) == 5
    rep_oai = validate_events((i, e.to_dict()) for i, e in enumerate(run_oai.events, start=1))
    assert rep_oai.ok and rep_oai.errors == [] and rep_oai.warnings == [], rep_oai.render()

    # 2. Anthropic 3-turn cumulative log
    ant_turns = {
        "turns": [
            {
                "request": {"model": "claude-3-5-sonnet-20241022", "messages": [{"role": "user", "content": "Check a and b"}]},
                "response": {
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-3-5-sonnet-20241022",
                    "content": [{"type": "tool_use", "id": "tu_1", "name": "get_a", "input": {}}],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            },
            {
                "request": {
                    "model": "claude-3-5-sonnet-20241022",
                    "messages": [
                        {"role": "user", "content": "Check a and b"},
                        {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_1", "name": "get_a", "input": {}}]},
                        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "A=1"}]},
                    ],
                },
                "response": {
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-3-5-sonnet-20241022",
                    "content": [{"type": "tool_use", "id": "tu_2", "name": "get_b", "input": {}}],
                    "usage": {"input_tokens": 20, "output_tokens": 5},
                },
            },
            {
                "request": {
                    "model": "claude-3-5-sonnet-20241022",
                    "messages": [
                        {"role": "user", "content": "Check a and b"},
                        {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_1", "name": "get_a", "input": {}}]},
                        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "A=1"}]},
                        {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_2", "name": "get_b", "input": {}}]},
                        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_2", "content": "B=2"}]},
                    ],
                },
                "response": {
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-3-5-sonnet-20241022",
                    "content": [{"type": "text", "text": "A=1 and B=2."}],
                    "usage": {"input_tokens": 30, "output_tokens": 6},
                },
            },
        ]
    }
    run_ant, fmt_ant = import_data(ant_turns)
    assert fmt_ant == "anthropic"
    assert len(run_ant.llm_calls) == 3
    assert [tc.data["call_id"] for tc in run_ant.tool_calls] == ["tu_1", "tu_2"]
    assert [tr.data["ok"] for tr in run_ant.of_type("tool_result")] == [True, True]
    assert len(run_ant.llm_calls[-1].data["prompt"]) == 5
    rep_ant = validate_events((i, e.to_dict()) for i, e in enumerate(run_ant.events, start=1))
    assert rep_ant.ok and rep_ant.errors == [] and rep_ant.warnings == [], rep_ant.render()

    # 3. Gemini 3-turn cumulative log
    gem_turns = {
        "turns": [
            {
                "request": {"contents": [{"role": "user", "parts": [{"text": "FX and tax"}]}]},
                "response": {
                    "modelVersion": "gemini-2.0-flash",
                    "candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "fx", "args": {"pair": "USDEUR"}}}]}}],
                    "usageMetadata": {"promptTokenCount": 8, "candidatesTokenCount": 4},
                },
            },
            {
                "request": {
                    "contents": [
                        {"role": "user", "parts": [{"text": "FX and tax"}]},
                        {"role": "model", "parts": [{"functionCall": {"name": "fx", "args": {"pair": "USDEUR"}}}]},
                        {"role": "user", "parts": [{"functionResponse": {"name": "fx", "response": {"rate": 0.92}}}]},
                    ]
                },
                "response": {
                    "modelVersion": "gemini-2.0-flash",
                    "candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "tax", "args": {"country": "DE"}}}]}}],
                    "usageMetadata": {"promptTokenCount": 16, "candidatesTokenCount": 4},
                },
            },
            {
                "request": {
                    "contents": [
                        {"role": "user", "parts": [{"text": "FX and tax"}]},
                        {"role": "model", "parts": [{"functionCall": {"name": "fx", "args": {"pair": "USDEUR"}}}]},
                        {"role": "user", "parts": [{"functionResponse": {"name": "fx", "response": {"rate": 0.92}}}]},
                        {"role": "model", "parts": [{"functionCall": {"name": "tax", "args": {"country": "DE"}}}]},
                        {"role": "user", "parts": [{"functionResponse": {"name": "tax", "response": {"vat": 0.19}}}]},
                    ]
                },
                "response": {
                    "modelVersion": "gemini-2.0-flash",
                    "candidates": [{"content": {"role": "model", "parts": [{"text": "Rate 0.92, VAT 19%."}]}}],
                    "usageMetadata": {"promptTokenCount": 24, "candidatesTokenCount": 6},
                },
            },
        ]
    }
    run_gem, fmt_gem = import_data(gem_turns)
    assert fmt_gem == "gemini"
    assert len(run_gem.llm_calls) == 3
    assert [tc.data["tool"] for tc in run_gem.tool_calls] == ["fx", "tax"]
    assert [tr.data["ok"] for tr in run_gem.of_type("tool_result")] == [True, True]
    assert len(run_gem.llm_calls[-1].data["prompt"]) == 5
    rep_gem = validate_events((i, e.to_dict()) for i, e in enumerate(run_gem.events, start=1))
    assert rep_gem.ok and rep_gem.errors == [] and rep_gem.warnings == [], rep_gem.render()


def test_auto_detect_openai_with_claude_model_and_codex_failed_function_call_output() -> None:
    # OpenAI-compatible proxy serving a Claude model must detect as openai, not anthropic
    oai_claude = {
        "object": "chat.completion",
        "model": "claude-3-5-sonnet-20241022",
        "messages": [{"role": "user", "content": "hi"}],
        "choices": [{"message": {"role": "assistant", "content": "hello from proxy"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    }
    assert detect_format(oai_claude) == "openai"
    run_proxy, fmt_proxy = import_data(oai_claude)
    assert fmt_proxy == "openai" and run_proxy.outcome == "hello from proxy"
    rep_p = validate_events((i, e.to_dict()) for i, e in enumerate(run_proxy.events, start=1))
    assert rep_p.ok and rep_p.errors == [] and rep_p.warnings == []

    # Codex response_item function_call_output with error flags must emit ok=False, output=None
    codex_err = [
        {"type": "session_meta", "timestamp": "2026-01-15T09:00:00Z", "payload": {"id": "cx-err"}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "fc_err_1", "name": "run_sql", "arguments": '{"q":"DROP"}'}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "fc_err_1", "output": "permission denied", "is_error": True}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "fc_err_2", "name": "fetch", "arguments": "{}"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "fc_err_2", "output": "timeout", "status": "failed"}},
    ]
    run_cx, _ = import_data(codex_err, fmt="claude-code")
    trs = run_cx.of_type("tool_result")
    assert len(trs) == 2
    assert trs[0].data["ok"] is False and trs[0].data["output"] is None and "permission denied" in trs[0].data["error"]
    assert trs[1].data["ok"] is False and trs[1].data["output"] is None and "timeout" in trs[1].data["error"]
    rep_cx = validate_events((i, e.to_dict()) for i, e in enumerate(run_cx.events, start=1))
    assert rep_cx.ok and rep_cx.errors == [] and rep_cx.warnings == []
