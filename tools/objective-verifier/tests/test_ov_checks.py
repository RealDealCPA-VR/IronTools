from __future__ import annotations

import hashlib
import json
import socket
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from objective_verifier.checks import REGISTRY, Context, explain_check, run_check, validate_check
from objective_verifier.nl import StubJudge
from objective_verifier.spec import Check, Objective, SpecError


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "report.csv").write_text(
        "id,customer,amount\n1,Acme,10.5\n2,Globex,20\n3,,30.25\n", encoding="utf-8")
    (tmp_path / "out" / "semi.csv").write_text("a;b\n1;2\n3;4\n", encoding="utf-8")
    (tmp_path / "out" / "data.json").write_text(json.dumps(
        {"status": "ok", "total": 60.75, "items": [{"p": 1}, {"p": 2}], "debug": False}), encoding="utf-8")
    (tmp_path / "out" / "run.log").write_text("start\nWARNING slow\ndone\n", encoding="utf-8")
    (tmp_path / "out" / "bad.json").write_text("{nope", encoding="utf-8")
    for n in ("a.png", "b.png", "c.txt"):
        (tmp_path / "out" / n).write_bytes(b"\x00" + n.encode())
    conn = sqlite3.connect(tmp_path / "app.db")
    with conn:
        conn.execute("CREATE TABLE t (id INTEGER, name TEXT)")
        conn.executemany("INSERT INTO t VALUES (?, ?)", [(1, "a"), (2, "b"), (3, "c")])
    conn.close()
    trace = [
        {"v": 1, "run_id": "r", "seq": 0, "ts": 1, "type": "run_start", "data": {"goal": "g", "agent": "a", "inputs": {}}},
        {"v": 1, "run_id": "r", "seq": 1, "ts": 2, "type": "tool_call", "data": {"tool": "write_file", "args": {"path": "out/x"}, "call_id": "c1"}},
        {"v": 1, "run_id": "r", "seq": 2, "ts": 3, "type": "tool_result", "data": {"call_id": "c1", "ok": True, "output": "", "latency_ms": 1}},
        {"v": 1, "run_id": "r", "seq": 3, "ts": 4, "type": "tool_call", "data": {"tool": "write_file", "args": {"path": "out/y"}, "call_id": "c2"}},
        {"v": 1, "run_id": "r", "seq": 4, "ts": 5, "type": "tool_result", "data": {"call_id": "c2", "ok": False, "error": "disk full", "latency_ms": 1}},
        {"v": 1, "run_id": "r", "seq": 5, "ts": 6, "type": "run_end", "data": {"status": "success", "outcome": None}},
    ]
    (tmp_path / "run.jsonl").write_text("\n".join(json.dumps(e) for e in trace) + "\n", encoding="utf-8")
    return tmp_path


def ctx_for(root: Path, **kw: Any) -> Context:
    return Context(objective=Objective("t", Check("file_exists", {"path": "."}), root=root, vars={"out": "out"}), **kw)


def run(root: Path, ctype: str, ctx_kw: dict[str, Any] | None = None, **params: Any):
    return run_check(Check(ctype, params, id=f"{ctype}-t"), ctx_for(root, **(ctx_kw or {})))


def test_file_exists(ws: Path) -> None:
    assert run(ws, "file_exists", path="${out}/report.csv").status == "pass"
    assert run(ws, "file_exists", path="out/missing.csv").status == "fail"
    assert run(ws, "file_exists", path="out/missing.csv", exists=False).status == "pass"
    assert run(ws, "file_absent", path="out/missing.csv").status == "pass"
    assert run(ws, "file_exists", path="out", kind="file").status == "fail"
    assert run(ws, "file_exists", path="out", kind="dir").status == "pass"
    r = run(ws, "file_exists", path="out/report.csv", min_size=10_000)
    assert r.status == "fail" and "size" in r.message
    assert run(ws, "file_exists", path="out/report.csv", non_empty=True, max_size=10_000).status == "pass"


def test_file_contains(ws: Path) -> None:
    r = run(ws, "file_contains", path="out/run.log", text="WARNING")
    assert r.status == "pass" and "L2" in r.evidence
    assert run(ws, "file_contains", path="out/run.log", text="warning", flags="i").status == "pass"
    assert run(ws, "file_contains", path="out/run.log", regex=r"^done$", flags="m").status == "pass"
    assert run(ws, "file_contains", path="out/run.log", regex="Traceback", negate=True).status == "pass"
    assert run(ws, "file_contains", path="out/run.log", text="WARNING", negate=True).status == "fail"
    assert run(ws, "file_contains", path="out/run.log", text="o", min_count=10).status == "fail"
    assert run(ws, "file_contains", path="out/nope.log", text="x").status == "error"


def test_file_hash_and_lines(ws: Path) -> None:
    digest = hashlib.sha256((ws / "out" / "a.png").read_bytes()).hexdigest()
    assert run(ws, "file_hash", path="out/a.png", sha256=digest).status == "pass"
    assert run(ws, "file_hash", path="out/a.png", sha256="0" * 64).status == "fail"
    md5 = hashlib.md5((ws / "out" / "a.png").read_bytes()).hexdigest()
    assert run(ws, "file_hash", path="out/a.png", algorithm="md5", digest=md5.upper()).status == "pass"
    assert run(ws, "file_hash", path="out/a.png").status == "error"
    assert run(ws, "file_lines", path="out/run.log", op="eq", value=3).status == "pass"


def test_json_path(ws: Path) -> None:
    assert run(ws, "json_path", path="out/data.json", json_path="$.status", value="ok").status == "pass"
    assert run(ws, "json_path_equals", path="out/data.json", json_path="$.debug", value=False).status == "pass"
    assert run(ws, "json_path", path="out/data.json", json_path="$.total", op="approx", value=60.7, abs_tol=0.1).status == "pass"
    assert run(ws, "json_path", path="out/data.json", json_path="$.items[*].p", op="gte", value=1, match="all").status == "pass"
    assert run(ws, "json_path", path="out/data.json", json_path="$.items[*].p", op="gte", value=2, match="all").status == "fail"
    assert run(ws, "json_path", path="out/data.json", json_path="$.items[*].p", op="eq", value=2, match="any").status == "pass"
    assert run(ws, "json_path", path="out/data.json", json_path="$.items[*]", match="count", value=2).status == "pass"
    assert run(ws, "json_path", path="out/data.json", json_path="$.nope").status == "fail"  # default op exists
    assert run(ws, "json_path", path="out/data.json", json_path="$.nope", op="not_exists").status == "pass"
    assert run(ws, "json_path", json={"a": 1}, json_path="$.a", value=1).status == "pass"
    r = run(ws, "json_path", path="out/bad.json", json_path="$.a")
    assert r.status == "error" and "not valid JSON" in r.message


def test_csv_checks(ws: Path) -> None:
    assert run(ws, "csv_row_count", path="out/report.csv", value=3).status == "pass"
    assert run(ws, "csv_row_count", path="out/report.csv", op="gte", value=4).status == "fail"
    assert run(ws, "csv_row_count", path="out/semi.csv", value=2).status == "pass"  # sniffed delimiter
    assert run(ws, "csv_row_count", path="out/report.csv", header=False, value=4).status == "pass"
    assert run(ws, "csv_columns", path="out/report.csv", required=["ID", "amount"]).status == "pass"
    r = run(ws, "csv_columns", path="out/report.csv", required=["id", "vat"])
    assert r.status == "fail" and "vat" in r.message
    assert run(ws, "csv_columns", path="out/report.csv", required=["id"], exact=True).status == "fail"
    assert run(ws, "csv_columns", path="out/report.csv", forbidden=["customer"]).status == "fail"
    assert run(ws, "csv_column", path="out/report.csv", column="amount", aggregate="sum", op="approx", value=60.75).status == "pass"
    assert run(ws, "csv_column", path="out/report.csv", column="amount", aggregate="max", value=30.25).status == "pass"
    assert run(ws, "csv_column", path="out/report.csv", column="amount", aggregate="mean", op="approx", value=20.25).status == "pass"
    assert run(ws, "csv_column", path="out/report.csv", column="customer", aggregate="not_empty").status == "fail"
    assert run(ws, "csv_column", path="out/report.csv", column="customer", aggregate="empty", value=1).status == "pass"
    assert run(ws, "csv_column", path="out/report.csv", column="id", aggregate="unique").status == "pass"
    assert run(ws, "csv_column", path="out/report.csv", column="id", aggregate="distinct", value=3).status == "pass"
    assert run(ws, "csv_column", path="out/report.csv", column="amount", op="gt", value=5).status == "pass"  # each
    r = run(ws, "csv_column", path="out/report.csv", column="amount", op="lt", value=25)
    assert r.status == "fail" and "line 4" in r.evidence
    assert run(ws, "csv_column", path="out/report.csv", column="nope", aggregate="sum", value=1).status == "error"


def test_dir_listing(ws: Path) -> None:
    assert run(ws, "dir_listing", path="out", include="*.png", count=2).status == "pass"
    assert run(ws, "dir_listing", path="out", contains=["*.csv", "run.log"]).status == "pass"
    r = run(ws, "dir_listing", path="out", contains=["*.pdf"], not_contains=["*.txt"])
    assert r.status == "fail" and "*.pdf" in r.message and "c.txt" in r.message
    assert run(ws, "dir_listing", path="out", op="gte", count=8).status == "pass"
    assert run(ws, "dir_listing", path="nope").status == "error"


def test_command(ws: Path) -> None:
    py = sys.executable
    assert run(ws, "command", argv=[py, "-c", "print('hi')"], stdout_contains="hi").status == "pass"
    r = run(ws, "command", argv=[py, "-c", "import sys; sys.exit(3)"])
    assert r.status == "fail" and r.observed["exit_code"] == 3
    assert run(ws, "command", argv=[py, "-c", "import sys; sys.exit(3)"], exit_code=3).status == "pass"
    assert run(ws, "command", argv=[py, "-c", "import sys; sys.exit(1)"], exit_code=0, exit_code_op="ne").status == "pass"
    assert run(ws, "command", argv=["${python}", "-c", "import sys; print('v' + sys.version[:1])"], stdout_regex=r"^v3").status == "pass"
    assert run(ws, "command", argv=[py, "-c", "import sys; sys.stderr.write('boom')"], stderr_contains="boom").status == "pass"
    assert run(ws, "command", argv=[py, "-c", "print('x')"], stdout_not_contains="x").status == "fail"
    assert run(ws, "command", argv=[py, "-c", "import os; print(os.getcwd())"], cwd="out", stdout_contains="out").status == "pass"
    assert run(ws, "command", argv=[py, "-c", "import os; print(os.environ['OV_X'])"], env={"OV_X": "42"}, stdout_contains="42").status == "pass"
    r = run(ws, "command", argv=[py, "-c", "import time; time.sleep(5)"], timeout=0.5)
    assert r.status == "fail" and "timed out" in r.message
    r = run(ws, "command", argv=["definitely-not-a-real-binary-xyz"])
    assert r.status == "fail" and "not found" in r.message
    assert run(ws, "command", argv=f'"{py}" -c "print(1)"').status == "pass"  # string argv is shlex-split


def test_sqlite(ws: Path) -> None:
    assert run(ws, "sqlite_query", db="app.db", query="SELECT COUNT(*) FROM t", value=3).status == "pass"
    assert run(ws, "sqlite_query", db="app.db", query="SELECT COUNT(*) FROM t", op="gt", value=3).status == "fail"
    assert run(ws, "sqlite_query", db="app.db", query="SELECT id, name FROM t ORDER BY id", rows=[[1, "a"], [2, "b"], [3, "c"]]).status == "pass"
    assert run(ws, "sqlite_query", db="app.db", query="SELECT id FROM t WHERE id > ?", params=[1], row_count=2).status == "pass"
    assert run(ws, "sqlite_query", db="app.db", query="SELECT name FROM t WHERE id = 99").status == "fail"
    assert run(ws, "sqlite_query", db="app.db", query="SELECT * FROM missing").status == "error"
    assert run(ws, "sqlite_query", db="nope.db", query="SELECT 1").status == "error"
    # read-only: writes are refused
    assert run(ws, "sqlite_query", db="app.db", query="DELETE FROM t").status == "error"
    assert run(ws, "sqlite_query", db="app.db", query="SELECT COUNT(*) FROM t", value=3).status == "pass"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            body = json.dumps({"status": "ok", "version": 2}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            body = b"not here"
            self.send_response(404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture()
def server() -> Iterator[int]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_get_and_port(ws: Path, server: int) -> None:
    base = f"http://127.0.0.1:{server}"
    assert run(ws, "http_get", url=f"{base}/health").status == "pass"
    assert run(ws, "http_get", url=f"{base}/health", body_contains='"ok"', json_path="$.version", op="gte", value=2).status == "pass"
    r = run(ws, "http_get", url=f"{base}/health", json_path="$.version", value=3)
    assert r.status == "fail" and "$.version" in r.message
    assert run(ws, "http_get", url=f"{base}/missing").status == "fail"
    assert run(ws, "http_get", url=f"{base}/missing", status=404, body_regex="not").status == "pass"
    assert run(ws, "http_get", url="ftp://x").status == "error"
    assert run(ws, "port_listening", port=server).status == "pass"
    assert run(ws, "port_listening", port=server, listening=False).status == "fail"
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    free = s.getsockname()[1]
    s.close()
    assert run(ws, "port_listening", port=free, timeout=0.5).status == "fail"
    assert run(ws, "port_open", port=free, listening=False, timeout=0.5).status == "pass"
    r = run(ws, "http_get", url=f"http://127.0.0.1:{free}/", timeout=1)
    assert r.status == "fail" and "unreachable" in r.message


def test_process_running(ws: Path) -> None:
    exe = Path(sys.executable).name.split(".")[0]  # e.g. "python"
    assert run(ws, "process_running", name=exe).status == "pass"
    assert run(ws, "process_running", name="no-such-process-xyz-123", running=False).status == "pass"


def test_numeric(ws: Path) -> None:
    assert run(ws, "numeric", actual="3.14159", value=3.1416, abs_tol=0.001).status == "pass"
    assert run(ws, "numeric", path="out/data.json", json_path="$.total", value=60.75).status == "pass"
    assert run(ws, "numeric", path="out/run.log", regex=r"(\d+)", value=1).status == "error"
    assert run(ws, "numeric", argv=[sys.executable, "-c", "print('took 1.25s')"], regex=r"took ([\d.]+)s", op="lt", value=2).status == "pass"
    assert run(ws, "numeric", actual="abc", value=1).status == "error"


def test_trace_checks(ws: Path) -> None:
    assert run(ws, "trace_status", trace="run.jsonl").status == "pass"
    assert run(ws, "trace_status", trace="run.jsonl", status="failure").status == "fail"
    assert run(ws, "trace_tool_called", trace="run.jsonl", tool="write_file", min_count=2).status == "pass"
    assert run(ws, "trace_tool_called", trace="run.jsonl", tool="write_file", min_count=2, ok=True).status == "fail"
    assert run(ws, "trace_tool_called", trace="run.jsonl", tool="write_*", args_contains={"path": "out/y"}).status == "pass"
    assert run(ws, "trace_tool_called", trace="run.jsonl", tool="read_file").status == "fail"
    r = run(ws, "trace_no_errors", trace="run.jsonl")
    assert r.status == "fail" and "disk full" in r.evidence
    assert run(ws, "trace_no_errors", trace="run.jsonl", include_failed_tools=False).status == "pass"
    assert run(ws, "trace_status", trace="missing.jsonl").status == "error"


def test_python_predicate_is_opt_in(ws: Path) -> None:
    r = run(ws, "python", expr="load_json('out/data.json')['total'] > 60")
    assert r.status == "skipped" and "allow-python" in r.message
    assert run(ws, "python", {"allow_python": True}, expr="load_json('out/data.json')['total'] > 60").status == "pass"
    assert run(ws, "python", {"allow_python": True}, code="x = 2\nresult = x * 2 == 5").status == "fail"
    assert run(ws, "python", {"allow_python": True}, expr="1/0").status == "error"


def test_judge_checks(ws: Path) -> None:
    assert run(ws, "judge", clause="looks professional").status == "skipped"
    judge = StubJudge({"professional": (True, 0.8), "funny": (None, 0.0)})
    r = run(ws, "judge", {"judge": judge}, clause="the report looks professional")
    assert r.status == "pass" and r.confidence == pytest.approx(0.8) and r.reliability == 0.6
    assert run(ws, "judge", {"judge": judge}, clause="the report is funny").status == "skipped"
    assert judge.calls == ["the report looks professional", "the report is funny"]


def test_validation_and_explain() -> None:
    with pytest.raises(SpecError):
        validate_check(Check("nope", {}, id="x"))
    with pytest.raises(SpecError):
        validate_check(Check("file_exists", {}, id="x"))
    with pytest.raises(SpecError):
        validate_check(Check("csv_row_count", {"path": "a", "op": "roughly"}, id="x"))
    validate_check(Check("file_contains", {"path": "a", "regex": "x"}, id="x"))
    assert len(REGISTRY) >= 19
    assert explain_check(Check("csv_row_count", {"path": "a.csv", "op": "gte", "value": 3})) == "CSV `a.csv` has row count >= 3"
    for name in REGISTRY:  # every check type can explain itself with minimal params
        params = {k.split("|")[0]: "x" if k not in ("port",) else 1 for k in REGISTRY[name].required}
        params.setdefault("value", 1)
        assert isinstance(explain_check(Check(name, params)), str)


def test_undefined_variable_is_error(ws: Path) -> None:
    r = run(ws, "file_exists", path="${nope}/x")
    assert r.status == "error" and "undefined variable" in r.message
