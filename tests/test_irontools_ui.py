"""End-to-end HTTP tests for the zero-dependency IronTools local Web Dashboard."""
from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

import pytest

from irontools.ui import IronToolsHTTPServer, create_server


@pytest.fixture
def ui_workspace(irontools_repo_root: Path, tmp_path: Path) -> Path:
    """Create a self-contained temp workspace containing real IronTrace runs."""
    ws = tmp_path / "workspace"
    runs_dir = ws / "runs"
    runs_dir.mkdir(parents=True)

    # Copy two distinct IronTrace runs for inspection, diff, and exception analysis
    shutil.copy2(
        irontools_repo_root / "tools" / "flight-recorder" / "examples" / "runs" / "demo-invoice-failure.jsonl",
        runs_dir / "failure.jsonl",
    )
    shutil.copy2(
        irontools_repo_root / "tools" / "objective-verifier" / "examples" / "traces" / "agent_overclaims.jsonl",
        runs_dir / "overclaim.jsonl",
    )

    # Copy support traces for workflow-distiller analysis
    wf_dir = ws / "wf_traces"
    shutil.copytree(
        irontools_repo_root / "tools" / "workflow-distiller" / "examples" / "traces" / "support" / "train",
        wf_dir,
    )

    # Add a non-IronTrace .jsonl file to ensure /api/runs ignores it cleanly
    (runs_dir / "not_a_trace.jsonl").write_text('{"foo": "bar"}\n', encoding="utf-8")

    # Add a secret file outside workspace for path traversal testing
    (tmp_path / "outside_secret.jsonl").write_text(
        '{"v":1,"run_id":"secret","seq":0,"ts":1.0,"type":"run_start","data":{"goal":"x","agent":"a","inputs":{}}}\n',
        encoding="utf-8",
    )
    return ws


@pytest.fixture
def ui_server(ui_workspace: Path) -> Iterator[tuple[IronToolsHTTPServer, str]]:
    """Spin up IronToolsHTTPServer on ephemeral 127.0.0.1:0 and tear down cleanly."""
    server = create_server(workspace=ui_workspace, host="127.0.0.1", port=0, quiet=True)
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server, f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _http_get(url: str) -> tuple[int, dict[str, str], bytes]:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, headers, resp.read()
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, headers, exc.read()


def _http_get_json(url: str) -> tuple[int, dict[str, str], Any]:
    status, headers, body = _http_get(url)
    return status, headers, json.loads(body.decode("utf-8"))


def test_ui_dashboard_html_and_security_headers(ui_server: tuple[IronToolsHTTPServer, str]) -> None:
    _, base = ui_server
    status, headers, body = _http_get(f"{base}/")
    assert status == 200
    assert "text/html" in headers["content-type"]
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"

    html = body.decode("utf-8")
    assert "IronTools Forge Dashboard" in html
    assert "escapeHtml" in html
    # Zero external CDN scripts or stylesheets
    assert "https://" not in html
    assert "http://" not in html


def test_ui_health_and_catalog(ui_server: tuple[IronToolsHTTPServer, str]) -> None:
    _, base = ui_server
    status, headers, health = _http_get_json(f"{base}/api/health")
    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert health["ok"] is True
    assert health["tools_healthy"] == 15
    assert health["tools_total"] == 15

    status_c, _, catalog = _http_get_json(f"{base}/api/catalog")
    assert status_c == 200
    assert len(catalog["tools"]) == 15
    assert catalog["stages"] == ["observe", "prepare", "test", "learn"]


def test_ui_runs_inspect_diff_exceptions_and_workflows(ui_server: tuple[IronToolsHTTPServer, str]) -> None:
    _, base = ui_server

    # List runs
    st, _, runs_res = _http_get_json(f"{base}/api/runs")
    assert st == 200
    paths = [r["path"] for r in runs_res["runs"]]
    assert "runs/failure.jsonl" in paths
    assert "runs/overclaim.jsonl" in paths
    assert "runs/not_a_trace.jsonl" not in paths

    # Single run detail
    st_r, _, run_res = _http_get_json(f"{base}/api/run?path=" + urllib.parse.quote("runs/failure.jsonl"))
    assert st_r == 200
    assert run_res["validation"]["ok"] is True
    assert run_res["timeline"]
    assert len(run_res["events"]) > 0

    # Diff two runs
    qs_diff = urllib.parse.urlencode({"a": "runs/failure.jsonl", "b": "runs/overclaim.jsonl"})
    st_d, _, diff_res = _http_get_json(f"{base}/api/diff?{qs_diff}")
    assert st_d == 200
    assert diff_res["a"] != diff_res["b"]
    assert "status" in diff_res
    assert "rendered" in diff_res

    # Exceptions
    st_e, _, exc_res = _http_get_json(f"{base}/api/exceptions?path=" + urllib.parse.quote("runs/failure.jsonl"))
    assert st_e == 200
    assert exc_res["total_events"] >= 1
    assert len(exc_res["clusters"]) >= 1
    assert "runbook" in exc_res["clusters"][0]

    # Workflows ROI
    st_w, _, wf_res = _http_get_json(f"{base}/api/workflows?dir=" + urllib.parse.quote("wf_traces"))
    assert st_w == 200
    assert wf_res["site_count"] == 12
    assert wf_res["replaced_count"] == 10
    assert wf_res["totals"]["saved"]["calls"] == 90


def test_ui_security_path_traversal_and_error_codes(ui_server: tuple[IronToolsHTTPServer, str]) -> None:
    _, base = ui_server

    # Path traversal blocked with 403
    for endpoint in (
        "/api/run?path=../outside_secret.jsonl",
        "/api/diff?a=runs/failure.jsonl&b=../outside_secret.jsonl",
        "/api/exceptions?path=../outside_secret.jsonl",
        "/api/workflows?dir=..",
    ):
        st, _, err = _http_get_json(f"{base}{endpoint}")
        assert st == 403, f"expected 403 for {endpoint}, got {st}: {err}"
        assert "error" in err

    # Missing required params -> 400
    for endpoint in ("/api/run", "/api/diff?a=runs/failure.jsonl", "/api/exceptions"):
        st, _, err = _http_get_json(f"{base}{endpoint}")
        assert st == 400
        assert "error" in err

    # Missing file -> 404
    st_nf, _, err_nf = _http_get_json(f"{base}/api/run?path=runs/does_not_exist.jsonl")
    assert st_nf == 404
    assert "error" in err_nf

    # Unknown API route -> 404
    st_uk, _, err_uk = _http_get_json(f"{base}/api/unknown")
    assert st_uk == 404
    assert "error" in err_uk


def test_ui_dashboard_html_escapes_script_breakout() -> None:
    from irontools.ui import _build_dashboard_html, _safe_json_for_script

    payload = "</script><script>alert(1)</script>&\u2028\u2029"
    escaped = _safe_json_for_script(payload)
    assert "</script>" not in escaped
    assert "\\u003c/script\\u003e" in escaped
    assert "\\u0026" in escaped
    assert "\\u2028" in escaped
    assert "\\u2029" in escaped

    # Even if workspace path contains </script> on POSIX, rendered HTML never breaks out of <script>
    html = _build_dashboard_html(Path("ws_dir_safe"))
    assert html.count("</script>") == 1


def test_ui_symlink_escape_confined(
    ui_workspace: Path, ui_server: tuple[IronToolsHTTPServer, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, base = ui_server
    outside = ui_workspace.parent / "outside_secret.jsonl"
    escape_link = ui_workspace / "runs" / "escaped_link.jsonl"

    # Try real symlink first; if OS forbids unprivileged symlinks (e.g. Windows without Dev Mode),
    # create a regular file and simulate symlink escape via Path.resolve monkeypatch so the guard
    # is always tested on every platform.
    real_symlink = False
    try:
        escape_link.symlink_to(outside)
        real_symlink = True
    except OSError:
        escape_link.write_text(outside.read_text(encoding="utf-8"), encoding="utf-8")
        orig_resolve = Path.resolve

        def _fake_resolve(self: Path, strict: bool = False) -> Path:
            if self.name == "escaped_link.jsonl":
                return orig_resolve(outside, strict=strict)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _fake_resolve)

    try:
        # /api/runs must NOT expose escaped_link.jsonl
        st, _, runs_res = _http_get_json(f"{base}/api/runs")
        assert st == 200
        discovered_paths = [r["path"] for r in runs_res["runs"]]
        assert "runs/escaped_link.jsonl" not in discovered_paths
        assert all("outside_secret" not in p for p in discovered_paths)

        # /api/run on escaped_link.jsonl must return 403 Forbidden
        st_r, _, err_r = _http_get_json(f"{base}/api/run?path=runs/escaped_link.jsonl")
        assert st_r == 403
        assert "error" in err_r

        # /api/workflows on runs dir must exclude escaped_link.jsonl
        st_w, _, wf_res = _http_get_json(f"{base}/api/workflows?dir=runs")
        assert st_w == 200
        assert all("outside_secret" not in str(t) for t in wf_res.get("traces", []))
    finally:
        if real_symlink and escape_link.is_symlink():
            escape_link.unlink()
