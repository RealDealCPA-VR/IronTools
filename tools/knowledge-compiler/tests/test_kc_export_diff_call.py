from __future__ import annotations

import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from knowledge_compiler import (
    build_cli_argv,
    build_http_request,
    call_cli_tool,
    call_http_tool,
    compile_paths,
    compile_text,
    diff_bundles,
    diff_lock,
    lock_data,
    to_mcp,
    to_openai,
    to_python,
)
from knowledge_compiler.toolcall import ToolCallError

EX = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture(scope="module")
def bundle():
    return compile_paths([EX])


# ----------------------------------------------------------------------------- exports

def test_mcp_export(bundle):
    data = to_mcp(bundle)
    names = [t["name"] for t in data["tools"]]
    assert len(names) == len(set(names)) == len(bundle.tools)
    li = next(t for t in data["tools"] if t["name"] == "list_items")
    assert li["inputSchema"]["type"] == "object"
    assert li["inputSchema"]["properties"]["limit"] == {
        "type": "integer", "description": "Maximum number of items to return (default: 20)", "default": 20}
    assert li["annotations"]["readOnlyHint"] is True
    purge = next(t for t in data["tools"] if t["name"] == "purge_old_log_files")
    assert purge["annotations"]["destructiveHint"] is True
    json.dumps(data)


def test_openai_export(bundle):
    fns = to_openai(bundle)
    assert all(f["type"] == "function" for f in fns)
    hc = next(f["function"] for f in fns if f["function"]["name"] == "health_check_service")
    assert hc["parameters"]["required"] == ["service_name"]
    assert hc["parameters"]["properties"]["port"]["default"] == 8080
    assert hc["parameters"]["additionalProperties"] is False


def _import_generated(src: str, path: Path):
    path.write_text(src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("kc_generated_tools", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_python_module_export(bundle, tmp_path):
    src = to_python(bundle)
    compile(src, "generated.py", "exec")
    mod = _import_generated(src, tmp_path / "generated.py")
    assert set(mod.TOOLS) == {t.name for t in bundle.tools}
    cmds = mod.health_check_service("inventory")
    assert cmds[1] == "python -c \"print('http://localhost:8080/health/inventory')\""
    log = mod.health_check_service("inventory", port=9090, execute=True)
    assert log["status"] == "passed"
    req = mod.list_items(limit=5)
    assert req["url"].endswith("/items?limit=5")
    assert mod.invctl_export("out.csv", format="json") == ["invctl", "export", "--format", "json", "out.csv"]
    import inspect
    sig = inspect.signature(mod.health_check_service)
    assert list(sig.parameters)[:2] == ["service_name", "port"]
    assert sig.parameters["port"].default == 8080


# ----------------------------------------------------------------------------- HTTP tools

class _Handler(BaseHTTPRequestHandler):
    calls: list = []

    def _reply(self, code: int, body: dict | None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def do_GET(self):  # noqa: N802
        _Handler.calls.append(("GET", self.path, self.headers.get("Authorization"), None))
        if self.path.startswith("/api/v1/items/"):
            item = self.path.rsplit("/", 1)[-1]
            if item == "missing":
                return self._reply(404, {"error": "not found"})
            return self._reply(200, {"id": item})
        return self._reply(200, {"items": [], "path": self.path})

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        _Handler.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
        return self._reply(201, {"id": "it-9", **body})

    def log_message(self, *a):
        pass


@pytest.fixture()
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    _Handler.calls = []
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
    srv.shutdown()
    srv.server_close()


def test_build_http_request(bundle):
    req = build_http_request(bundle.tool("get_item"), {"item_id": "a/b c", "api_token": "t0k"})
    assert req.url == "http://localhost:8080/api/v1/items/a%2Fb%20c"
    assert req.headers["Authorization"] == "Bearer t0k"
    assert req.to_dict()["headers"]["Authorization"] == "Bearer ***"
    with pytest.raises(ToolCallError):
        build_http_request(bundle.tool("get_item"), {})


def test_call_http_tools(bundle, server):
    res = call_http_tool(bundle.tool("list_items"), {"limit": "3", "in_stock": "true"}, base_url=server)
    assert res["ok"] and res["status"] == 200
    assert res["body"]["path"] == "/api/v1/items?limit=3&in_stock=true"
    res = call_http_tool(bundle.tool("create_item"), {"name": "Bolt", "category": "parts", "quantity": "4",
                                                       "api_token": "abc"}, base_url=server)
    assert res["status"] == 201 and res["body"]["quantity"] == 4
    method, path, auth, body = _Handler.calls[-1]
    assert (method, path, auth) == ("POST", "/api/v1/items", "Bearer abc")
    assert body == {"name": "Bolt", "category": "parts", "quantity": 4}
    res = call_http_tool(bundle.tool("get_item"), {"item_id": "missing"}, base_url=server)
    assert res["status"] == 404 and not res["ok"]


# ----------------------------------------------------------------------------- CLI tools

def test_build_cli_argv(bundle):
    t = bundle.tool("invctl_import")
    assert build_cli_argv(t, {"file": "items.csv", "force": "yes", "batch_size": 10}) == [
        "invctl", "import", "--force", "--batch-size", "10", "items.csv"]
    with pytest.raises(ToolCallError):
        build_cli_argv(t, {})


def test_call_cli_tool_runs_python_program():
    doc = """# pyver CLI

## python version

```text
usage: python [-V] [-c CMD]
```

| Option | Description |
|---|---|
| `-c CMD` | program passed in as string |
| `-V` | print the version |
"""
    b = compile_text(doc)
    tool = b.tool("python")
    res = call_cli_tool(tool, {"c": "print(6*7)"})
    assert res.returncode == 0 and res.stdout.strip() == "42"
    missing = compile_text("# x\n\n```text\nusage: definitely-not-a-real-program-kc <arg>\n```\n").tools[0]
    assert call_cli_tool(missing, {"arg": "1"}).returncode == 127


# ----------------------------------------------------------------------------- diff

RUNBOOK_V1 = """# Ops

## Restart

1. Run `python -c "print('restart')"`. It should print `restart`.

## Status

1. Run `python -c "print('ok')"`.

## Old

1. Run `echo old`
"""

RUNBOOK_V2 = """# Ops

Intro text that does not change any procedure.

## Restart

1. Run `python -c "print('restart now')"`. It should print `restart now`.
2. Run `echo second`

## Status

1. Run `python -c "print('ok')"`.

## Older

1. Run `echo old`

## New

1. Run `echo new`
"""


def test_diff_bundles_detects_changes():
    a, b = compile_text(RUNBOOK_V1), compile_text(RUNBOOK_V2)
    d = diff_bundles(a, b)
    by = {c.name: c for c in d.changes}
    assert by["restart"].status == "changed" and "steps" in by["restart"].fields
    assert any("step 1 changed: commands, expectations, text" in s for s in by["restart"].steps)
    assert any("step 2 added" in s for s in by["restart"].steps)
    assert by["new"].status == "added"
    assert by["older"].status == "renamed" and by["older"].renamed_from == "old"
    assert "status" in d.unchanged
    assert d.summary_counts() == {"added": 1, "removed": 0, "changed": 1, "renamed": 1, "unchanged": 1}
    assert set(d.affected_tools()) == {"restart", "new", "older"}
    assert "~ restart [procedure] changed" in d.format_text()


def test_diff_lock():
    a, b = compile_text(RUNBOOK_V1), compile_text(RUNBOOK_V2)
    lock = lock_data(a)
    d = diff_lock(lock, b)
    st = {c.name: c.status for c in d.changes}
    assert st == {"restart": "changed", "old": "removed", "older": "added", "new": "added"}
    assert diff_lock(lock_data(b), b).changed is False


def test_diff_identical_is_empty(bundle):
    d = diff_bundles(bundle, compile_paths([EX]))
    assert not d.changed and len(d.unchanged) == len(bundle.tools)


def test_http_query_array_and_scheme_validation():
    from knowledge_compiler.model import Parameter, ToolSpec

    tool = ToolSpec(
        name="search",
        description="Search items",
        kind="http",
        parameters=[Parameter(name="tags", type="array", required=False, location="query")],
        http={"method": "GET", "path": "/items", "base_url": "http://localhost:8080"},
    )
    req = build_http_request(tool, {"tags": ["a", "b"]})
    assert req.url == "http://localhost:8080/items?tags=a&tags=b"
    with pytest.raises(ToolCallError):
        build_http_request(tool, {}, base_url="file:///etc/passwd")


def test_python_export_escapes_backslashes_and_deduplicates_params(tmp_path):
    from knowledge_compiler.model import Bundle, Parameter, ToolSpec

    t = ToolSpec(
        name="copy_win",
        description='Copy from C:\\data\\new\\ using regex \\d+ and """quotes"""',
        kind="cli",
        parameters=[
            Parameter(name="from", type="string", description="Path like C:\\src\\"),
            Parameter(name="from_", type="string", description="Secondary path"),
        ],
        cli={"program": "echo", "subcommand": [], "positionals": ["from", "from_"], "options": {}},
    )
    b = Bundle(sources=[{"path": r"C:\docs\guide.md"}], tools=[t])
    src = to_python(b)
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        compile(src, "gen_escape.py", "exec")
    assert not [w for w in caught if issubclass(w.category, SyntaxWarning)]
    mod = _import_generated(src, tmp_path / "gen_escape.py")
    assert mod.copy_win("a", "b") == ["echo", "a", "b"]


def test_python_export_does_not_shadow_module_helpers(tmp_path):
    from knowledge_compiler.model import Bundle, ToolSpec

    tools = [
        ToolSpec(name="_invoke", description="Reserved helper name", kind="cli",
                 cli={"program": "echo", "subcommand": ["one"], "positionals": [], "options": {}}),
        ToolSpec(name="TOOLS", description="Reserved export dict name", kind="cli",
                 cli={"program": "echo", "subcommand": ["two"], "positionals": [], "options": {}}),
        ToolSpec(name="normal_tool", description="Regular tool", kind="cli",
                 cli={"program": "echo", "subcommand": ["three"], "positionals": [], "options": {}}),
    ]
    src = to_python(Bundle(tools=tools))
    mod = _import_generated(src, tmp_path / "gen_reserved.py")
    assert mod.TOOLS["_invoke"]() == ["echo", "one"]
    assert mod.TOOLS["TOOLS"]() == ["echo", "two"]
    assert mod.normal_tool() == ["echo", "three"]
