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

from irontools.registry import ToolUnavailableError, import_tool
from irontools.ui import IronToolsHTTPServer, create_server


@pytest.fixture
def ui_workspace(irontools_repo_root: Path, tmp_path: Path) -> Path:
    """Create a self-contained temp workspace containing real IronTrace runs and tool artifacts."""
    ws = tmp_path / "workspace"
    runs_dir = ws / "runs"
    runs_dir.mkdir(parents=True)

    # Copy two distinct IronTrace runs for inspection, diff, verify, and exception analysis
    shutil.copy2(
        irontools_repo_root / "tools" / "flight-recorder" / "examples" / "runs" / "demo-invoice-failure.jsonl",
        runs_dir / "failure.jsonl",
    )
    shutil.copy2(
        irontools_repo_root / "tools" / "objective-verifier" / "examples" / "traces" / "agent_overclaims.jsonl",
        runs_dir / "overclaim.jsonl",
    )

    # Copy objective-verifier example workspace + declarative specs
    verify_ws = ws / "verify_ws"
    shutil.copytree(
        irontools_repo_root / "tools" / "objective-verifier" / "examples" / "workspace",
        verify_ws,
    )
    specs_dir = ws / "specs"
    specs_dir.mkdir()
    (specs_dir / "ok_spec.json").write_text(
        json.dumps(
            {
                "objective": "Verify summary and report exist",
                "checks": {
                    "all": [
                        {"id": "csv-exists", "type": "file_exists", "path": "out/report.csv", "non_empty": True},
                        {"id": "summary-ok", "type": "json_path", "path": "out/summary.json", "json_path": "$.status", "value": "ok"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (specs_dir / "escape_spec.json").write_text(
        json.dumps(
            {
                "objective": "Attempt outside read",
                "checks": {
                    "all": [
                        {"id": "escape-read", "type": "file_exists", "path": "../../outside_secret.jsonl"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (specs_dir / "cmd_spec.json").write_text(
        json.dumps(
            {
                "objective": "Disallowed command check",
                "checks": {
                    "all": [
                        {"id": "run-cmd", "type": "command", "argv": ["echo", "hi"]},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (specs_dir / "escape_root_spec.json").write_text(
        json.dumps(
            {
                "objective": "Escaping root in spec",
                "root": "../..",
                "checks": {
                    "all": [
                        {"id": "exists", "type": "file_exists", "path": "outside_secret.jsonl"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (specs_dir / "numeric_rce_spec.json").write_text(
        json.dumps(
            {
                "objective": "Disallowed numeric argv RCE",
                "checks": {
                    "all": [
                        {"id": "num-rce", "type": "numeric", "argv": ["python", "-c", "print(42)"], "value": 42},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (specs_dir / "port_open_spec.json").write_text(
        json.dumps(
            {
                "objective": "Disallowed port_open alias probe",
                "checks": {
                    "all": [
                        {"id": "probe-port", "type": "port_open", "port": 80},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (specs_dir / "process_probe_spec.json").write_text(
        json.dumps(
            {
                "objective": "Disallowed process_running probe",
                "checks": {
                    "all": [
                        {"id": "probe-proc", "type": "process_running", "name": "python"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (specs_dir / "subdir_root_spec.json").write_text(
        json.dumps(
            {
                "objective": "Legitimate spec with workspace-internal root",
                "root": "../verify_ws",
                "checks": {
                    "all": [
                        {"id": "csv-exists", "type": "file_exists", "path": "out/report.csv", "non_empty": True},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    nested_spec_dir = ws / "a" / "b"
    nested_spec_dir.mkdir(parents=True)
    (nested_spec_dir / "root_bypass_spec.json").write_text(
        json.dumps(
            {
                "objective": "Attempt root overwrite bypass",
                "root": ".",
                "checks": {
                    "all": [
                        {"id": "bypass-read", "type": "file_contains", "path": "../../outside_secret.jsonl", "text": "secret"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (nested_spec_dir / "root_escape3_spec.json").write_text(
        json.dumps(
            {
                "objective": "Escape 3 levels up from a/b",
                "root": ".",
                "checks": {
                    "all": [
                        {"id": "escape-read", "type": "file_contains", "path": "../../../outside_secret.jsonl", "text": "secret"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    # Train a compact decision-distiller model inside workspace
    dd = import_tool("decision-distiller")
    csv_file = tmp_path / "decisions_train.csv"
    csv_lines = ["amount,tier,decision"]
    for i in range(12):
        csv_lines.append(f"{40 + i * 5},std,approve")
        csv_lines.append(f"{4000 + i * 100},vip,reject")
    csv_file.write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
    ds = dd.load_dataset(csv_file, label="decision")
    models_dir = ws / "models"
    models_dir.mkdir()
    dd.DecisionModel.train(ds, seed=0, target_accuracy=0.9).save(models_dir / "expense_model.json")
    (models_dir / "corrupt_model.json").write_text(
        json.dumps({"tree": {}, "schema": {}, "classes": []}),
        encoding="utf-8",
    )

    # Build a real model-profiler run directory and JSON report with cost metrics
    mp = import_tool("model-profiler")
    prof_dir = ws / "profiler_run"
    mp.run_benchmark(
        ["mock:swift-3b", "mock:atlas-8b", "mock:sage-14b"],
        suites=["math"],
        limit=3,
        warmup=0,
        seed=0,
        out=str(prof_dir),
    )
    bad_meta_prof = ws / "bad_meta_profiler_run"
    shutil.copytree(prof_dir, bad_meta_prof)
    (bad_meta_prof / "run.json").write_text("[]\n", encoding="utf-8")
    (ws / "profiler_cost_report.json").write_text(
        json.dumps(
            {
                "meta": {"run_id": "cost-demo"},
                "metrics": [
                    {
                        "model": "fast-cheap",
                        "category": "_all",
                        "n": 20,
                        "accuracy": 0.70,
                        "latency_p50_ms": 120.0,
                        "latency_p95_ms": 200.0,
                        "cost_per_item": 0.0002,
                        "failure_rate": 0.0,
                    },
                    {
                        "model": "dominated-mid",
                        "category": "_all",
                        "n": 20,
                        "accuracy": 0.65,
                        "latency_p50_ms": 400.0,
                        "latency_p95_ms": 500.0,
                        "cost_per_item": 0.0010,
                        "failure_rate": 0.05,
                    },
                    {
                        "model": "accurate-pricy",
                        "category": "_all",
                        "n": 20,
                        "accuracy": 0.95,
                        "latency_p50_ms": 800.0,
                        "latency_p95_ms": 1100.0,
                        "cost_per_item": 0.0040,
                        "failure_rate": 0.0,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    # Copy support traces for workflow-distiller analysis
    wf_dir = ws / "wf_traces"
    shutil.copytree(
        irontools_repo_root / "tools" / "workflow-distiller" / "examples" / "traces" / "support" / "train",
        wf_dir,
    )

    # Add a non-IronTrace .jsonl file to ensure /api/runs ignores it cleanly
    (runs_dir / "not_a_trace.jsonl").write_text('{"foo": "bar"}\n', encoding="utf-8")

    # Add secret files outside workspace for path traversal & symlink escape testing
    (tmp_path / "outside_secret.jsonl").write_text(
        '{"v":1,"run_id":"secret","seq":0,"ts":1.0,"type":"run_start","data":{"goal":"x","agent":"a","inputs":{}}}\n',
        encoding="utf-8",
    )
    (tmp_path / "outside_model.json").write_text(
        (models_dir / "expense_model.json").read_text(encoding="utf-8"),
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
    assert 'data-tab="verify"' in html
    assert 'data-tab="decisions"' in html
    assert 'data-tab="profiler"' in html
    assert "renderParetoSvg" in html
    assert "<svg viewBox=" in html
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
        "/api/verify?trace=../outside_secret.jsonl",
        "/api/verify?trace=runs/overclaim.jsonl&root=..",
        "/api/verify?spec=../outside_model.json",
        "/api/verify?spec=specs/escape_spec.json&root=verify_ws",
        "/api/verify?spec=specs/escape_root_spec.json",
        "/api/verify?spec=specs/cmd_spec.json&root=verify_ws",
        "/api/verify?spec=specs/numeric_rce_spec.json&root=verify_ws",
        "/api/verify?spec=specs/port_open_spec.json&root=verify_ws",
        "/api/verify?spec=specs/process_probe_spec.json&root=verify_ws",
        "/api/verify?spec=a/b/root_escape3_spec.json",
        "/api/verify?claim=" + urllib.parse.quote("I created ../outside_secret.jsonl"),
        "/api/decisions?path=../outside_model.json",
        "/api/profiler?path=..",
        "/api/profiler?path=../outside_model.json",
    ):
        st, _, err = _http_get_json(f"{base}{endpoint}")
        assert st == 403, f"expected 403 for {endpoint}, got {st}: {err}"
        assert "error" in err

    # Missing required params -> 400
    for endpoint in ("/api/run", "/api/diff?a=runs/failure.jsonl", "/api/exceptions", "/api/verify", "/api/decisions", "/api/profiler"):
        st, _, err = _http_get_json(f"{base}{endpoint}")
        assert st == 400
        assert "error" in err

    # Missing file -> 404
    for endpoint in (
        "/api/run?path=runs/does_not_exist.jsonl",
        "/api/verify?trace=runs/does_not_exist.jsonl",
        "/api/decisions?path=models/does_not_exist.json",
        "/api/profiler?path=does_not_exist_dir",
    ):
        st_nf, _, err_nf = _http_get_json(f"{base}{endpoint}")
        assert st_nf == 404
        assert "error" in err_nf

    # Unknown API route -> 404
    st_uk, _, err_uk = _http_get_json(f"{base}/api/unknown")
    assert st_uk == 404
    assert "error" in err_uk


def test_ui_verify_decisions_and_profiler_endpoints(ui_server: tuple[IronToolsHTTPServer, str]) -> None:
    _, base = ui_server

    # 1. /api/verify: cross-check overclaiming trace
    qs_v1 = urllib.parse.urlencode({"trace": "runs/overclaim.jsonl", "root": "verify_ws"})
    st_v1, headers_v1, v1 = _http_get_json(f"{base}/api/verify?{qs_v1}")
    assert st_v1 == 200
    assert headers_v1["cache-control"] == "no-store"
    assert v1["mode"] == "crosscheck"
    assert v1["discrepancy"] is True
    assert v1["passed"] is False
    assert len(v1["claims"]) == 1
    assert len(v1["checks"]) >= 1
    assert len(v1["evidence"]) >= 1

    # 2. /api/verify: spec-only verification passing
    qs_v2 = urllib.parse.urlencode({"spec": "specs/ok_spec.json", "root": "verify_ws"})
    st_v2, _, v2 = _http_get_json(f"{base}/api/verify?{qs_v2}")
    assert st_v2 == 200
    assert v2["mode"] == "verify"
    assert v2["verdict"] == "ACHIEVED"
    assert v2["passed"] is True
    assert len(v2["checks"]) == 2
    assert all(c["status"] == "pass" for c in v2["checks"])

    # 2b. /api/verify: spec with internal root="../verify_ws" (no &root= param) respects spec root
    st_v2b, _, v2b = _http_get_json(f"{base}/api/verify?spec=specs/subdir_root_spec.json")
    assert st_v2b == 200
    assert v2b["verdict"] == "ACHIEVED"
    assert v2b["passed"] is True
    assert v2b["root"] == "verify_ws"

    # 2c. /api/verify: nested spec at a/b with root="." cannot escape via ../../ to ws.parent
    st_v2c, _, v2c = _http_get_json(f"{base}/api/verify?spec=a/b/root_bypass_spec.json")
    assert st_v2c == 200
    assert v2c["verdict"] != "ACHIEVED"
    assert v2c["passed"] is False
    assert v2c["root"] == "a/b"

    # 3. /api/decisions: load decision-distiller JSON model
    st_d, _, dec = _http_get_json(f"{base}/api/decisions?path=" + urllib.parse.quote("models/expense_model.json"))
    assert st_d == 200
    assert dec["label"] == "decision"
    assert set(dec["classes"]) == {"approve", "reject"}
    assert len(dec["features"]) >= 1
    assert len(dec["rules"]) >= 2
    assert "IF " in dec["rules_text"]
    assert dec["confidence_summary"]["total_rules"] == len(dec["rules"])
    assert dec["confidence_summary"]["cv_accuracy"] >= 0.8

    # Invalid/corrupt decision model JSON returns 400 (never 500)
    for bad_model_path in ("specs/ok_spec.json", "models/corrupt_model.json"):
        st_bad_d, _, err_bad_d = _http_get_json(
            f"{base}/api/decisions?path=" + urllib.parse.quote(bad_model_path)
        )
        assert st_bad_d == 400, f"expected 400 for {bad_model_path}, got {st_bad_d}: {err_bad_d}"
        assert "error" in err_bad_d

    # 4. /api/profiler: real model-profiler run directory
    st_p1, _, prof1 = _http_get_json(f"{base}/api/profiler?path=profiler_run")
    assert st_p1 == 200
    assert prof1["source_kind"] == "directory"
    assert len(prof1["models"]) == 3
    assert len(prof1["pareto_frontier"]) >= 1
    assert prof1["routing"] is not None

    # Non-dict run.json in profiler directory returns 400 (never 500)
    st_pbad, _, err_pbad = _http_get_json(f"{base}/api/profiler?path=bad_meta_profiler_run")
    assert st_pbad == 400
    assert "run.json" in err_pbad["error"]

    # 5. /api/profiler: JSON report with cost metrics + exact Pareto frontier check
    st_p2, _, prof2 = _http_get_json(f"{base}/api/profiler?path=profiler_cost_report.json")
    assert st_p2 == 200
    assert prof2["x_metric"] == "cost_per_item"
    front_names = {p["model"] for p in prof2["pareto_frontier"]}
    assert front_names == {"fast-cheap", "accurate-pricy"}
    assert "dominated-mid" not in front_names


def test_ui_tool_unavailable_returns_503(
    ui_server: tuple[IronToolsHTTPServer, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import irontools.ui as ui_mod

    _, base = ui_server

    def _missing(name: str) -> Any:
        raise ToolUnavailableError(f"missing {name}")

    monkeypatch.setattr(ui_mod, "import_tool", _missing)
    for endpoint in (
        "/api/runs",
        "/api/verify?spec=specs/ok_spec.json&root=verify_ws",
        "/api/decisions?path=models/expense_model.json",
        "/api/profiler?path=profiler_cost_report.json",
    ):
        st, _, err = _http_get_json(f"{base}{endpoint}")
        assert st == 503, f"expected 503 for {endpoint}, got {st}: {err}"
        assert "missing" in err["error"]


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
    # Verify all 3 new render functions escape dynamic HTML/SVG strings via escapeHtml
    for fn_name in ("runVerify", "runDecisions", "renderParetoSvg", "renderProfilerView"):
        assert fn_name in html
    assert "escapeHtml(m.model)" in html
    assert "escapeHtml(tip)" in html
    assert "escapeHtml(d.verdict)" in html
    assert "escapeHtml(r.decision)" in html
    assert "m[paretoFlag]" in html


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

        # /api/verify, /api/decisions, /api/profiler on symlink escape must return 403 Forbidden
        for endpoint in (
            "/api/verify?trace=runs/escaped_link.jsonl",
            "/api/decisions?path=runs/escaped_link.jsonl",
            "/api/profiler?path=runs/escaped_link.jsonl",
        ):
            st_ep, _, err_ep = _http_get_json(f"{base}{endpoint}")
            assert st_ep == 403, f"expected 403 for symlink escape on {endpoint}, got {st_ep}: {err_ep}"
            assert "error" in err_ep

        # Profiler directory containing an escaping results.jsonl symlink must return 403 Forbidden
        bad_prof = ui_workspace / "bad_profiler_dir"
        bad_prof.mkdir(exist_ok=True)
        bad_res = bad_prof / "results.jsonl"
        if real_symlink:
            bad_res.symlink_to(outside)
        else:
            bad_res.write_text("{}\n", encoding="utf-8")
            orig_resolve2 = Path.resolve

            def _fake_resolve_prof(self: Path, strict: bool = False) -> Path:
                if self.parent.name == "bad_profiler_dir" and self.name == "results.jsonl":
                    return orig_resolve2(outside, strict=strict)
                return orig_resolve2(self, strict=strict)

            monkeypatch.setattr(Path, "resolve", _fake_resolve_prof)
        st_bp, _, err_bp = _http_get_json(f"{base}/api/profiler?path=bad_profiler_dir")
        assert st_bp == 403, f"expected 403 for escaping symlink inside profiler dir, got {st_bp}: {err_bp}"
        assert "error" in err_bp

        # /api/workflows on runs dir must exclude escaped_link.jsonl
        st_w, _, wf_res = _http_get_json(f"{base}/api/workflows?dir=runs")
        assert st_w == 200
        assert all("outside_secret" not in str(t) for t in wf_res.get("traces", []))
    finally:
        if real_symlink and escape_link.is_symlink():
            escape_link.unlink()
