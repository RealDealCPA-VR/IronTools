from __future__ import annotations

import json
from pathlib import Path

import pytest

from exception_engine.parsers import (
    detect_format,
    parse_file,
    parse_irontrace,
    parse_string,
    parse_text,
    parse_timestamp,
    parse_traceback_text,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

SIMPLE_TB = """Traceback (most recent call last):
  File "/srv/app/main.py", line 10, in <module>
    run()
  File "/srv/app/main.py", line 6, in run
    return int(value)
           ^^^^^^^^^^
ValueError: invalid literal for int() with base 10: 'abc'
"""

CHAINED_TB = """Traceback (most recent call last):
  File "/srv/app/db.py", line 3, in connect
    sock.connect(addr)
ConnectionRefusedError: [Errno 111] Connection refused

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/srv/app/main.py", line 9, in main
    connect()
  File "/srv/app/db.py", line 5, in connect
    raise DatabaseDown("db unavailable") from None
app.errors.DatabaseDown: db unavailable
"""


def test_simple_traceback_frames_and_carets() -> None:
    chain = parse_traceback_text(SIMPLE_TB)
    assert chain is not None and len(chain) == 1
    exc = chain[0]
    assert exc.exc_type == "ValueError"
    assert exc.message == "invalid literal for int() with base 10: 'abc'"
    assert [f.function for f in exc.frames] == ["<module>", "run"]
    assert exc.frames[1].lineno == 6
    assert exc.frames[1].line == "return int(value)"  # caret line skipped


def test_chained_traceback_context() -> None:
    events = parse_string(CHAINED_TB)
    assert len(events) == 1
    ev = events[0]
    assert ev.exc_type == "app.errors.DatabaseDown"
    assert ev.exception.short_type == "DatabaseDown"
    assert len(ev.chain) == 1
    assert ev.chain[0].exc_type == "ConnectionRefusedError"
    assert ev.chain[0].relation == "context"
    assert ev.root_cause is ev.chain[0]
    assert len(ev.all_frames()) == 3


def test_direct_cause_relation_in_example_log() -> None:
    events = parse_file(EXAMPLES / "app.log")
    invalid = [e for e in events if e.exception.short_type == "InvalidInvoice"]
    assert len(invalid) == 1
    assert invalid[0].chain[0].exc_type == "json.decoder.JSONDecodeError"
    assert invalid[0].chain[0].relation == "cause"
    assert invalid[0].context["logger"] == "billing.ingest"


def test_log_file_attaches_log_line_to_traceback() -> None:
    events = parse_file(EXAMPLES / "app.log")
    assert len(events) == 15
    first = events[0]
    assert first.exc_type == "ValueError"
    assert first.context["log_message"] == "invoice batch failed"
    assert first.context["level"] == "ERROR"
    assert first.ts == parse_timestamp("2026-12-01T08:00:02.114Z")
    types = {e.exception.short_type for e in events}
    assert {"KeyError", "FileNotFoundError", "HTTPError", "OSError", "ModuleNotFoundError", "TimeoutError",
            "UnicodeDecodeError", "ConnectionRefusedError", "LogError"} <= types


def test_plain_error_log_lines_and_inline_exception_types() -> None:
    text = (
        "2026-01-01 10:00:00 INFO svc: ok\n"
        "2026-01-01 10:00:01 ERROR svc.db: query failed: OperationalError: database is locked\n"
        "2026-01-01 10:00:02 WARNING svc: slow\n"
        "ERROR:root:something bad happened\n"
        "[FATAL] cannot continue\n"
        'ts=2026-01-01T10:00:05Z level=error msg="queue full" queue=jobs\n'
        "2026-01-01 10:00:06 CRITICAL svc: out of memory\n"
    )
    events = parse_text(text, source="svc.log")
    assert [e.exc_type for e in events] == ["OperationalError", "LogError", "LogError", "LogError", "LogError"]
    assert events[0].message == "database is locked"
    assert events[0].context["logger"] == "svc.db"
    assert events[1].context["logger"] == "root"
    assert events[3].message == "queue full"
    assert events[3].context["fields"]["queue"] == "jobs"
    assert events[2].ts == parse_timestamp("2026-01-01 10:00:02")  # falls back to last seen timestamp
    assert all(e.source == "svc.log" for e in events)


def test_warning_lines_are_not_errors() -> None:
    assert parse_text("2026-01-01 10:00:00 WARNING x: careful\n2026-01-01 10:00:00 INFO x: hi\n") == []


def test_multiline_exception_message() -> None:
    tb = (
        "Traceback (most recent call last):\n"
        '  File "/a/b.py", line 1, in f\n'
        "    validate(x)\n"
        "pydantic.ValidationError: 2 validation errors for Invoice\n"
        "total\n"
        "  field required\n"
        "\n"
    )
    ev = parse_string(tb)[0]
    assert ev.message.startswith("2 validation errors")
    assert "field required" in ev.message


def test_json_reports_flexible_keys(tmp_path: Path) -> None:
    reports = [
        {"timestamp": 1764000000000, "service": "api", "exception": {"type": "KeyError", "value": "'sku'"}},
        {"time": "2026-01-01T00:00:00Z", "level": "error", "error": "TimeoutError: upstream took too long",
         "status_code": 504},
        {"level": "info", "message": "fine"},
        {"type": "ValueError", "message": "bad", "traceback": SIMPLE_TB},
        {"errorType": "Boom", "errorMessage": "x", "stack": [{"file": "/a/x.py", "line": 3, "func": "go"}]},
    ]
    p = tmp_path / "errors.json"
    p.write_text(json.dumps(reports), encoding="utf-8")
    events = parse_file(p)
    assert [e.exc_type for e in events] == ["KeyError", "TimeoutError", "ValueError", "Boom"]
    assert events[0].ts == pytest.approx(1764000000.0)
    assert events[0].source == "api"
    assert events[1].context["status_code"] == 504
    assert events[1].message == "TimeoutError: upstream took too long"
    assert events[2].frames[-1].function == "run"
    assert events[3].frames[0].function == "go" and events[3].frames[0].lineno == 3


def test_jsonl_reports_and_repro_block(tmp_path: Path) -> None:
    p = tmp_path / "errors.jsonl"
    p.write_text(
        json.dumps({"type": "ValueError", "message": "m", "function": "mod:f", "args": [1]}) + "\n"
        + json.dumps({"type": "KeyError", "message": "'k'", "repro": {"callable": "a:b", "args": [], "kwargs": {"x": 1}}}) + "\n",
        encoding="utf-8",
    )
    events = parse_file(p)
    assert events[0].context["repro"] == {"callable": "mod:f", "args": [1], "kwargs": {}}
    assert events[1].context["repro"]["kwargs"] == {"x": 1}


def test_irontrace_failed_tool_results_and_error_merge() -> None:
    events = parse_file(EXAMPLES / "agent_run.jsonl")
    assert len(events) == 3  # the error event for c2 merges into its failed tool_result
    by_tool = {e.context["tool"]: e for e in events}
    fnf = by_tool["read_file"]
    assert fnf.exc_type == "FileNotFoundError"
    assert fnf.context["args"] == {"path": "./inbox/invoices-2026-12.csv"}
    assert fnf.context["goal"] == "Reconcile December invoices"
    parse = by_tool["parse_amount"]
    assert parse.exc_type == "ValueError"
    assert parse.frames and parse.frames[-1].function == "parse_amount"  # traceback merged from error event
    assert parse.context["kind"] == "ToolError"
    assert by_tool["http_get"].exc_type == "ReadTimeout"
    assert all(e.source == "irontrace" for e in events)


def test_irontrace_run_failure_without_errors() -> None:
    evs = [
        {"v": 1, "run_id": "r", "seq": 0, "ts": 1.0, "type": "run_start", "data": {"goal": "g", "agent": "a", "inputs": {}}},
        {"v": 1, "run_id": "r", "seq": 1, "ts": 2.0, "type": "run_end", "data": {"status": "failure", "summary": "gave up"}},
    ]
    out = parse_irontrace(evs)
    assert len(out) == 1 and out[0].exc_type == "RunFailure" and out[0].message == "gave up"
    evs[1]["data"]["status"] = "success"
    assert parse_irontrace(evs) == []


def test_irontrace_standalone_error_event() -> None:
    evs = [
        {"v": 1, "run_id": "r", "seq": 0, "ts": 1.0, "type": "error",
         "data": {"kind": "PlannerError", "message": "no plan after 3 attempts"}},
        {"v": 1, "run_id": "r", "seq": 1, "ts": 2.0, "type": "unknown_future_type", "data": {}},
    ]
    out = parse_irontrace(evs)
    assert [(e.exc_type, e.message) for e in out] == [("PlannerError", "no plan after 3 attempts")]


def test_detect_format() -> None:
    assert detect_format(SIMPLE_TB) == "text"
    assert detect_format('{"type": "X", "message": "y"}') == "json"
    assert detect_format('[{"type": "X"}]') == "json"
    assert detect_format((EXAMPLES / "agent_run.jsonl").read_text(encoding="utf-8")) == "irontrace"


def test_bad_format_rejected() -> None:
    with pytest.raises(ValueError):
        parse_string("x", fmt="xml")


def test_parse_timestamp_variants() -> None:
    assert parse_timestamp("2026-01-01T00:00:00Z") == parse_timestamp("2026-01-01 00:00:00")
    assert parse_timestamp("2026-01-01T01:00:00+01:00") == parse_timestamp("2026-01-01T00:00:00Z")
    assert parse_timestamp("2026-01-01 00:00:00,500") == pytest.approx(parse_timestamp("2026-01-01T00:00:00Z") + 0.5)
    assert parse_timestamp(1_700_000_000_000) == 1_700_000_000.0
    assert parse_timestamp("not a time") is None
    assert parse_timestamp(None) is None


def test_truncated_traceback_does_not_crash() -> None:
    ev = parse_string('Traceback (most recent call last):\n  File "/a.py", line 1, in f\n')[0]
    assert ev.exc_type == "UnknownError"


def test_parse_timestamp_edge_cases() -> None:
    assert parse_timestamp("nan") is None
    assert parse_timestamp(float("nan")) is None
    assert parse_timestamp(float("inf")) is None
    assert parse_timestamp(float("-inf")) is None
    assert parse_timestamp(True) is None
    # Python 3.10 compat: 1-digit and 9-digit fractional seconds, lowercase z, +HHMM
    base = parse_timestamp("2026-01-01T00:00:00Z")
    assert parse_timestamp("2026-01-01T00:00:00.5z") == pytest.approx(base + 0.5)
    assert parse_timestamp("2026-01-01T00:00:00.123456789Z") == pytest.approx(base + 0.123456)
    assert parse_timestamp("2026-01-01T01:00:00+0100") == base
    assert parse_timestamp(1_700_000_000_000_000) == pytest.approx(1_700_000_000.0)
    assert parse_timestamp(1_700_000_000_000_000_000) == pytest.approx(1_700_000_000.0)


def test_bom_single_irontrace_and_crash_truncated_jsonl(tmp_path: Path) -> None:
    single = '{"v":1,"run_id":"r1","seq":0,"ts":1.0,"type":"error","data":{"kind":"Boom","message":"x"}}'
    assert detect_format(single) == "irontrace"
    assert detect_format("\ufeff" + single) == "irontrace"
    evs = parse_string("\ufeff" + single)
    assert len(evs) == 1 and evs[0].exc_type == "Boom"

    bom_json = tmp_path / "bom.json"
    bom_json.write_bytes(b'\xef\xbb\xbf{"type": "KeyError", "message": "\'k\'"}')
    assert [e.exc_type for e in parse_file(bom_json)] == ["KeyError"]

    # Crash-truncated IronTrace file: broken trailing line must not drop earlier valid events
    truncated = (
        '{"v":1,"run_id":"r1","seq":0,"ts":1.0,"type":"run_start","data":{"goal":"g","agent":"a","inputs":{}}}\n'
        '{"v":1,"run_id":"r1","seq":1,"ts":1.5,"type":"tool_call","data":{"tool":"fetch","args":{"u":"x"},"call_id":"c1"}}\n'
        '{"v":1,"run_id":"r1","seq":2,"ts":2.0,"type":"tool_result","data":{"call_id":"c1","ok":false,"output":null,"error":"TimeoutError: slow","latency_ms":500}}\n'
        '{"v":1,"run_id":"r1","seq":3,"ts":2.1,"type":"error","data":{"kind":"Par'
    )
    assert detect_format(truncated) == "irontrace"
    out = parse_string(truncated)
    assert len(out) == 1 and out[0].exc_type == "TimeoutError" and out[0].context["tool"] == "fetch"

    # Plain text starting with '{' must not be misdetected as JSON
    assert detect_format("{not valid json\nERROR: boom") == "text"
    assert parse_string("", fmt="json") == []
    assert parse_string("   \n", fmt="irontrace") == []


def test_log_bracketed_logger_inline_exc_and_logfmt_after_traceback() -> None:
    # Bracketed logger without trailing punctuation
    evs = parse_text("\ufeff2026-12-01 10:00:00,123 ERROR [billing.worker] invoice failed")
    assert len(evs) == 1 and evs[0].context["logger"] == "billing.worker" and evs[0].message == "invoice failed"

    # Log line with exception type directly after level (no logger)
    evs = parse_text("2026-12-01 10:00:00 ERROR ValueError: bad number")
    assert len(evs) == 1 and evs[0].exc_type == "ValueError" and evs[0].message == "bad number"
    assert "logger" not in evs[0].context

    # Traceback immediately followed by logfmt error line must emit both events
    tb_then_logfmt = (
        "Traceback (most recent call last):\n"
        '  File "/a.py", line 1, in f\n'
        "    foo(a) + bar(b)\n"
        "    ~~~~~~   ^^^^^^\n"
        "ValueError: bad\n"
        'ts=2026-01-01T10:00:05Z level=error msg="second"\n'
    )
    evs = parse_text(tb_then_logfmt)
    assert [(e.exc_type, e.message) for e in evs] == [("ValueError", "bad"), ("LogError", "second")]
    assert evs[0].frames[0].line == "foo(a) + bar(b)"

    # Truncated traceback immediately followed by log line must not swallow the log line
    trunc_then_log = (
        "Traceback (most recent call last):\n"
        '  File "/a.py", line 1, in f\n'
        "    x()\n"
        "2026-12-01 10:00:00 ERROR svc: next error\n"
    )
    evs = parse_text(trunc_then_log)
    assert [(e.exc_type, e.message) for e in evs] == [("UnknownError", "truncated traceback"), ("LogError", "next error")]

    # Non-level 'level=42' inside prose is not a logfmt line
    assert parse_text("2026-01-01 10:00:00 INFO svc: level=42 ok\n") == []


def test_irontrace_multirun_and_malformed_data() -> None:
    evs = [
        {"v": 1, "run_id": "r1", "seq": 0, "ts": 1.0, "type": "tool_call",
         "data": {"tool": "tool_a", "args": {"x": 1}, "call_id": "c1"}},
        {"v": 1, "run_id": "r2", "seq": 0, "ts": 2.0, "type": "tool_call",
         "data": {"tool": "tool_b", "args": {"x": 2}, "call_id": "c1"}},
        {"v": 1, "run_id": "r1", "seq": 1, "ts": 3.0, "type": "tool_result",
         "data": {"call_id": "c1", "ok": False, "output": None, "error": "ValueError: bad"}},
        {"v": 1, "run_id": "r3", "seq": 0, "ts": 4.0, "type": "error", "data": "malformed-not-dict"},
    ]
    out = parse_irontrace(evs)
    assert out[0].context["tool"] == "tool_a" and out[0].context["args"] == {"x": 1}
    assert len(out) == 2

    # Ensure example agent_run.jsonl conforms to IronTrace v1 tool_result schema (explicit output)
    for line in (EXAMPLES / "agent_run.jsonl").read_text(encoding="utf-8").splitlines():
        obj = json.loads(line)
        if obj["type"] == "tool_result":
            assert "output" in obj["data"]


def test_json_report_list_traceback_and_models_defensive() -> None:
    from exception_engine.models import ErrorEvent, ExceptionInfo, Frame

    rep = {
        "type": "Error",
        "traceback": [
            "Traceback (most recent call last):\n",
            '  File "/a/b.py", line 4, in f\n',
            "    1 / 0\n",
            "ZeroDivisionError: division by zero\n",
        ],
    }
    evs = parse_string(json.dumps(rep), fmt="json")
    assert len(evs) == 1 and evs[0].exc_type == "ZeroDivisionError" and evs[0].frames[0].function == "f"

    f = Frame.from_dict({"filename": None, "line": True, "function": None})
    assert f.filename == "<unknown>" and f.lineno is None and f.function == "<module>"

    ei = ExceptionInfo.from_dict({"exc_type": None, "message": None, "frames": None})
    assert ei.exc_type == "Exception" and ei.message == "" and ei.frames == []

    ev = ErrorEvent.from_dict({"exc_type": None, "message": None, "ts": True, "frames": None, "chain": None, "context": "bad"})
    assert ev.exc_type == "Exception" and ev.ts is None and ev.frames == [] and ev.context == {}
    ev_nan = ErrorEvent.from_dict({"exc_type": "ValueError", "message": "x", "ts": float("nan")})
    assert ev_nan.ts is None
