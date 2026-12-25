from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

from exception_engine.models import Cluster, ErrorEvent, ExceptionInfo, Frame
from exception_engine.normalize import annotate
from exception_engine.remediation import (
    ACTIONS,
    KNOWLEDGE_BASE,
    RetryPolicy,
    Runbook,
    Step,
    build_runbook,
    classify,
    execute_runbook,
    extract_variables,
)


def ev(t: str, m: str, **ctx) -> ErrorEvent:
    return annotate(ErrorEvent(ExceptionInfo(t, m), context=ctx))


@pytest.mark.parametrize(
    "exc_type, message, ctx, expected",
    [
        ("FileNotFoundError", "[Errno 2] No such file or directory: 'in.csv'", {}, "file_not_found"),
        ("PermissionError", "[Errno 13] Permission denied: '/etc/x'", {}, "permission_denied"),
        ("TimeoutError", "timed out", {}, "timeout"),
        ("ReadTimeout", "Read timed out. (read timeout=10)", {}, "timeout"),
        ("ConnectionRefusedError", "[Errno 111] Connection refused", {}, "connection_error"),
        ("URLError", "<urlopen error [Errno -2] Name or service not known>", {}, "connection_error"),
        ("HTTPError", "429 Client Error: Too Many Requests", {}, "http_429"),
        ("HTTPError", "oops", {"status_code": 503}, "http_5xx"),
        ("HTTPError", "502 Server Error: Bad Gateway for url: http://x", {}, "http_5xx"),
        ("JSONDecodeError", "Expecting value: line 1 column 1 (char 0)", {}, "json_decode"),
        ("KeyError", "'customer_id'", {}, "schema_drift"),
        ("UnicodeDecodeError", "'utf-8' codec can't decode byte 0xff in position 0", {}, "unicode_decode"),
        ("MemoryError", "", {}, "memory_error"),
        ("OSError", "[Errno 28] No space left on device", {}, "disk_full"),
        ("ModuleNotFoundError", "No module named 'yaml'", {}, "import_error"),
        ("AuthenticationError", "401 Unauthorized: token expired", {}, "auth_expired"),
        ("LogError", "disk full writing /x", {}, "disk_full"),
        ("ValueError", "bad", {}, None),
    ],
)
def test_classify(exc_type: str, message: str, ctx: dict, expected: str | None) -> None:
    fc = classify(ev(exc_type, message, **ctx))
    assert (fc.id if fc else None) == expected


def test_classify_uses_chain() -> None:
    e = annotate(ErrorEvent(ExceptionInfo("AppError", "load failed"),
                            chain=[ExceptionInfo("UnicodeDecodeError", "'utf-8' codec can't decode byte")]))
    assert classify(e).id == "unicode_decode"


def test_extract_variables() -> None:
    assert extract_variables(ev("FileNotFoundError", "[Errno 2] No such file or directory: '/data/x.csv'"))["path"] == "/data/x.csv"
    v = extract_variables(ev("ModuleNotFoundError", "No module named 'yaml.loader'"))
    assert v["module"] == "yaml.loader" and v["package"] == "yaml"
    v = extract_variables(ev("ImportError", "cannot import name 'foo' from 'bar.baz' (/x/bar/baz.py)"))
    assert v["name"] == "foo" and v["module"] == "bar.baz"
    assert extract_variables(ev("KeyError", "'customer_id'"))["key"] == "customer_id"
    v = extract_variables(ev("HTTPError", "429 Client Error: Too Many Requests for url: https://api.x.com:8443/v1 Retry-After: 30"))
    assert v["host"] == "api.x.com" and v["port"] == 8443 and v["status"] == 429 and v["retry_after"] == 30
    v = extract_variables(ev("ConnectionRefusedError", "Connection refused (host='10.0.0.5', port=5432)"))
    assert v["host"] == "10.0.0.5" and v["port"] == 5432
    v = extract_variables(ev("JSONDecodeError", "Expecting value: line 3 column 7 (char 40)"))
    assert (v["line"], v["column"], v["char"]) == (3, 7, 40)
    v = extract_variables(ev("UnicodeDecodeError", "'utf-8' codec can't decode byte 0xe9 in position 1832: x"))
    assert v["encoding"] == "utf-8" and v["position"] == 1832
    v = extract_variables(ev("TimeoutError", "timed out after 1500ms"))
    assert v["timeout_s"] == 1.5
    v = extract_variables(ev("ToolError", "failed", tool="read_file", args={"path": "./in.csv"}))
    assert v["tool"] == "read_file" and v["path"] == "./in.csv"


def test_every_kb_entry_produces_well_formed_runbook() -> None:
    assert len(KNOWLEDGE_BASE) == 13
    for cid, factory in KNOWLEDGE_BASE.items():
        rb = factory({})
        assert rb.id == cid
        kinds = [s.kind for s in rb.steps]
        assert set(kinds) <= {"diagnose", "fix", "verify"}
        assert "diagnose" in kinds and "fix" in kinds and "verify" in kinds
        assert kinds.index("diagnose") < kinds.index("fix") < len(kinds) - 1 - kinds[::-1].index("verify") + 1
        for s in rb.steps:
            if s.action:
                assert s.action in ACTIONS
            if s.safe:
                assert s.automatable
        md = rb.to_markdown()
        assert md.startswith("# Runbook:")
        json.loads(rb.to_json())
        if cid in ("timeout", "connection_error", "http_429", "http_5xx"):
            assert rb.retry_policy is not None
            assert any(s.retry for s in rb.steps)


def test_build_runbook_substitutes_variables() -> None:
    e = ev("FileNotFoundError", "[Errno 2] No such file or directory: 'data/in.csv'")
    rb = build_runbook(e)
    assert rb.id == "file_not_found"
    assert rb.variables["path"] == "data/in.csv"
    assert rb.steps[0].params == {"path": "data/in.csv"}
    assert 'ls -la "data/in.csv"' in rb.steps[0].command
    fix = next(s for s in rb.steps if s.code and "ROOT" in s.code)
    assert "data/in.csv" in fix.code and "{path}" in fix.code  # f-string braces preserved
    compile(fix.code, "<fix>", "exec")


def test_build_runbook_for_cluster_and_generic() -> None:
    e = ev("ValueError", "weird")
    c = Cluster(e.fingerprint, e.exc_type, e.template, e.stack_signature, 1, examples=[e])
    rb = build_runbook(c)
    assert rb.id == "generic"
    assert e.fingerprint in rb.steps[2].command
    with pytest.raises(ValueError):
        build_runbook(Cluster("x", "T", "", "", 0))
    forced = build_runbook(e, class_id="timeout")
    assert forced.id == "timeout"


def test_retry_policy_schedule() -> None:
    rp = RetryPolicy(max_attempts=5, initial_delay=1, multiplier=2, max_delay=5)
    assert rp.delays() == [1, 2, 4, 5]
    assert rp.to_dict()["schedule"] == [1, 2, 4, 5]
    assert RetryPolicy(max_attempts=1).delays() == []


def test_retry_snippets_compile() -> None:
    for cid in ("timeout", "connection_error", "http_429", "http_5xx"):
        rb = build_runbook(ev("X", "y"), class_id=cid)
        for s in rb.steps:
            if s.code:
                compile(s.code, cid, "exec")


def test_executor_dry_run_default(tmp_path: Path) -> None:
    rb = build_runbook(ev("FileNotFoundError", f"[Errno 2] No such file or directory: '{tmp_path / 'missing.csv'}'"))
    results = execute_runbook(rb)
    statuses = [r.status for r in results]
    assert "ok" not in statuses
    assert statuses.count("planned") == 3
    assert all(r.status == "skipped" for r in results if r.status != "planned")


def test_executor_runs_safe_steps(tmp_path: Path) -> None:
    (tmp_path / "invoices.csv").write_text("x", encoding="utf-8")
    missing = tmp_path / "invoice.csv"
    rb = build_runbook(ev("FileNotFoundError", f"[Errno 2] No such file or directory: '{missing}'"))
    results = execute_runbook(rb, dry_run=False)
    ok = [r for r in results if r.status == "ok"]
    assert len(ok) == 3
    assert ok[0].output["exists"] is False
    assert ok[1].output["nearest_existing"] == str(tmp_path)
    assert "invoices.csv" in ok[1].output["similar"]
    assert ok[2].output["executable"] == sys.executable


def test_executor_skips_unsafe_unknown_and_missing_variables() -> None:
    rb = Runbook("x", "x", "x", [
        Step("diagnose", "manual"),
        Step("fix", "unsafe", action="path_exists", params={"path": "."}, automatable=True, safe=False),
        Step("fix", "unknown", action="rm_rf", params={}, automatable=True, safe=True),
        Step("diagnose", "needs var", action="path_exists", params={"path": "{path}"}, automatable=True, safe=True),
        Step("diagnose", "cmd", action="command", params={"argv": [sys.executable, "-c", "print(42)"]},
             automatable=True, safe=True),
        Step("diagnose", "net", action="tcp_probe", params={"host": "127.0.0.1", "port": 1}, automatable=True, safe=True),
    ])
    res = execute_runbook(rb, dry_run=False)
    assert [r.status for r in res] == ["skipped"] * 6
    assert "missing variables: path" in res[3].reason
    res = execute_runbook(rb, dry_run=False, allow_commands=True)
    assert res[4].status == "ok" and res[4].output["stdout"].strip() == "42"


def test_executor_tcp_probe_localhost() -> None:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        rb = Runbook("x", "x", "x", [Step("diagnose", "probe", action="tcp_probe",
                                          params={"host": "127.0.0.1", "port": port, "timeout": 2},
                                          automatable=True, safe=True)])
        res = execute_runbook(rb, dry_run=False, allow_network=True)
        assert res[0].status == "ok" and res[0].output["reachable"] is True
    finally:
        srv.close()


def test_other_actions(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"a": 1,', encoding="utf-8")
    out = ACTIONS["json_validate"]({"path": str(bad)})
    assert out["valid"] is False and out["line"] == 1
    good = tmp_path / "good.json"
    good.write_text('{"a": 1}', encoding="utf-8")
    assert ACTIONS["json_validate"]({"path": str(good)})["valid"] is True
    latin = tmp_path / "latin.txt"
    latin.write_bytes("café".encode("cp1252"))
    enc = ACTIONS["detect_encoding"]({"path": str(latin)})
    assert "utf-8" not in enc["decodes_as"] and "cp1252" in enc["decodes_as"]
    assert ACTIONS["check_import"]({"module": "json"})["importable"] is True
    assert ACTIONS["check_import"]({"module": "surely_not_a_module_xyz"})["importable"] is False
    assert ACTIONS["disk_usage"]({"path": str(tmp_path / "nope" / "x")})["free_gb"] >= 0
    assert ACTIONS["check_access"]({"path": str(good)})["readable"] is True
    assert "present" in ACTIONS["env_present"]({"names": ["PATH"]})
    assert "source" in ACTIONS["memory_info"]({})


def test_classify_case_insensitive_and_http_status_bool() -> None:
    from exception_engine.remediation import http_status

    assert classify(ev("OSError", "no space left on device")).id == "disk_full"
    assert classify(ev("OSError", "connection refused")).id == "connection_error"
    assert classify(ev("OSError", "permission denied")).id == "permission_denied"
    assert classify(ev("Error", "unauthorized request")).id == "auth_expired"
    assert classify(ev("Error", "service unavailable")).id == "http_5xx"
    assert http_status(ev("Error", "ok", status=True)) is None


def test_extract_variables_from_chain_and_tool_url() -> None:
    chained = annotate(ErrorEvent(
        ExceptionInfo("InvalidInvoice", "partner invoice /data/a.json is not valid JSON"),
        chain=[ExceptionInfo("JSONDecodeError", "Expecting value: line 4 column 9 (char 52)")],
    ))
    v = extract_variables(chained)
    assert v["path"] == "/data/a.json" and (v["line"], v["column"], v["char"]) == (4, 9, 52)

    tool_ev = ev("TimeoutError", "Read timed out", tool="http_get", args={"url": "https://api.example.com:8443/v1"})
    vt = extract_variables(tool_ev)
    assert vt["url"] == "https://api.example.com:8443/v1" and vt["host"] == "api.example.com" and vt["port"] == 8443


def test_build_runbook_windows_path_quotes_and_unknown_class() -> None:
    win_ev = ev("FileNotFoundError", r"[Errno 2] No such file or directory: 'C:\Users\bob\in.txt'")
    rb = build_runbook(win_ev)
    fix = next(s for s in rb.steps if s.code and "ROOT" in s.code)
    compile(fix.code, "<win-fix>", "exec")

    key_ev = ev("KeyError", "it's")
    rb_k = build_runbook(key_ev)
    for s in rb_k.steps:
        if s.code:
            compile(s.code, "<key-fix>", "exec")

    with pytest.raises(ValueError, match="unknown remediation class"):
        build_runbook(ev("ValueError", "x"), class_id="diskfull_typo")
    assert build_runbook(ev("ValueError", "x"), class_id="generic").id == "generic"

    # Pipe and newline in variable values must not break markdown table
    rb.variables["weird"] = "a|b\nc"
    md = rb.to_markdown()
    assert r"| `weird` | `a\|b c` |" in md


def test_actions_utf32_bom_and_utf8_command(tmp_path: Path) -> None:
    u32 = tmp_path / "u32.txt"
    u32.write_bytes(b"\xff\xfe\x00\x00a\x00\x00\x00")
    assert ACTIONS["detect_encoding"]({"path": str(u32)})["bom"] == "utf-32-le"

    out = ACTIONS["command"]({"argv": [sys.executable, "-c", "import sys; sys.stdout.buffer.write('ok — ✓\\n'.encode('utf-8'))"]})
    assert out["exit_code"] == 0 and "ok" in out["stdout"]
