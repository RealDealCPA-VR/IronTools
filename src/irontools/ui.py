"""Zero-dependency local Web Dashboard for IronTools (stdlib ThreadingHTTPServer)."""
from __future__ import annotations

import json
import os
import platform
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .registry import STAGES, TOOLS, check_tool_health, import_tool

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)

_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'"
)


def _resolve_workspace_path(workspace: Path, raw: str) -> Path:
    """Resolve ``raw`` strictly inside ``workspace``; raise PermissionError on escape."""
    ws_root = workspace.resolve()
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("path parameter must not be empty")
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = ws_root / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(ws_root):
        raise PermissionError(f"path escapes workspace boundary: {raw!r}")
    return resolved


def _safe_json_for_script(value: Any) -> str:
    """Serialize ``value`` to JSON safely embeddable inside an HTML ``<script>`` tag."""
    raw = json.dumps(value, ensure_ascii=False)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _discover_runs(workspace: Path, max_files: int = 200) -> list[dict[str, Any]]:
    """Scan workspace for IronTrace .jsonl runs strictly confined to ``workspace``."""
    fr = import_tool("flight-recorder")
    ws_root = workspace.resolve()
    runs: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(ws_root, followlinks=False):
        cur_dir = Path(dirpath)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SKIP_DIRS and not (cur_dir / d).is_symlink()
        )
        for fname in sorted(filenames):
            if not fname.endswith(".jsonl"):
                continue
            fpath = cur_dir / fname
            try:
                resolved = fpath.resolve()
                if not resolved.is_relative_to(ws_root) or not resolved.is_file():
                    continue
            except OSError:
                continue
            # Peek first non-empty line to filter out non-IronTrace JSONL files
            try:
                with resolved.open("r", encoding="utf-8", errors="replace") as fh:
                    first_line = ""
                    for line in fh:
                        if line.strip():
                            first_line = line.strip()
                            break
                if not first_line:
                    continue
                first_obj = json.loads(first_line)
                if not isinstance(first_obj, dict) or "type" not in first_obj or "run_id" not in first_obj:
                    continue
            except (OSError, ValueError):
                continue

            rel = resolved.relative_to(ws_root).as_posix()
            try:
                val = fr.validate_file(resolved)
                run = fr.load_run(resolved, tolerant=True)
                stats = fr.run_stats(run)
                runs.append(
                    {
                        "path": rel,
                        "name": fname,
                        "run_id": run.run_id,
                        "goal": run.goal,
                        "agent": run.agent,
                        "status": run.status,
                        "events": len(run.events),
                        "duration_ms": run.duration_ms,
                        "llm_calls": stats.get("llm_calls", len(run.llm_calls)),
                        "tool_calls": stats.get("tool_calls", len(run.tool_calls)),
                        "errors": stats.get("errors", 0),
                        "valid": val.ok,
                        "validation_errors": len(val.errors),
                        "validation_warnings": len(val.warnings),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                runs.append(
                    {
                        "path": rel,
                        "name": fname,
                        "run_id": None,
                        "goal": "",
                        "agent": "",
                        "status": "invalid",
                        "events": 0,
                        "duration_ms": None,
                        "llm_calls": 0,
                        "tool_calls": 0,
                        "errors": 1,
                        "valid": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            if len(runs) >= max_files:
                return runs
    return runs


def _build_dashboard_html(workspace: Path) -> str:
    """Return a single self-contained dark forge/iron HTML/CSS/JS dashboard (zero CDNs)."""
    ws_label = _safe_json_for_script(str(workspace.resolve()))
    ver_label = _safe_json_for_script(__version__)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>IronTools Forge Dashboard</title>
<style>
  :root {{
    --bg: #0b0f17;
    --surface: #121824;
    --surface-2: #192233;
    --border: #263248;
    --text: #e6edf7;
    --muted: #8ea0bc;
    --accent: #ff8c1a;
    --cyan: #4cc9f0;
    --violet: #b388ff;
    --emerald: #06d6a0;
    --crimson: #ef476f;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    line-height: 1.5;
  }}
  header {{
    background: linear-gradient(90deg, #111722 0%, #171f2e 100%);
    border-bottom: 1px solid var(--border);
    padding: 14px 24px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }}
  .brand {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .brand-mark {{
    width: 12px;
    height: 12px;
    border-radius: 3px;
    background: var(--accent);
    box-shadow: 0 0 12px rgba(255, 140, 26, 0.7);
  }}
  .brand h1 {{
    margin: 0;
    font-size: 18px;
    letter-spacing: 0.4px;
  }}
  .meta-bar {{
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
    font-family: var(--mono);
    font-size: 12px;
    color: var(--muted);
  }}
  .pill {{
    display: inline-block;
    padding: 2px 9px;
    border-radius: 999px;
    font-family: var(--mono);
    font-size: 11px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
  }}
  .pill.ok {{ border-color: rgba(6,214,160,0.45); color: var(--emerald); }}
  .pill.fail {{ border-color: rgba(239,71,111,0.5); color: var(--crimson); }}
  .pill.warn {{ border-color: rgba(255,140,26,0.5); color: var(--accent); }}
  .pill.observe {{ border-color: rgba(76,201,240,0.45); color: var(--cyan); }}
  .pill.prepare {{ border-color: rgba(179,136,255,0.45); color: var(--violet); }}
  .pill.test {{ border-color: rgba(6,214,160,0.45); color: var(--emerald); }}
  .pill.learn {{ border-color: rgba(255,140,26,0.45); color: var(--accent); }}

  nav {{
    display: flex;
    gap: 6px;
    padding: 12px 24px 0;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    flex-wrap: wrap;
  }}
  nav button {{
    background: transparent;
    color: var(--muted);
    border: none;
    border-bottom: 2px solid transparent;
    padding: 10px 14px;
    cursor: pointer;
    font-size: 14px;
    font-weight: 600;
  }}
  nav button.active {{
    color: var(--accent);
    border-bottom-color: var(--accent);
  }}
  main {{
    max-width: 1360px;
    margin: 0 auto;
    padding: 20px 24px 48px;
  }}
  .panel {{ display: none; }}
  .panel.active {{ display: block; }}
  .grid-2 {{
    display: grid;
    grid-template-columns: 360px 1fr;
    gap: 18px;
  }}
  @media (max-width: 900px) {{
    .grid-2 {{ grid-template-columns: 1fr; }}
  }}
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
  }}
  .card h2, .card h3 {{
    margin: 0 0 12px;
    font-size: 15px;
    color: var(--text);
  }}
  .kpi-row {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-bottom: 16px;
  }}
  .kpi {{
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
  }}
  .kpi .label {{ font-size: 11px; text-transform: uppercase; color: var(--muted); letter-spacing: 0.6px; }}
  .kpi .val {{ font-family: var(--mono); font-size: 20px; font-weight: 700; margin-top: 4px; }}
  input[type="text"], select {{
    background: var(--surface-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 10px;
    font-family: var(--mono);
    font-size: 13px;
    width: 100%;
  }}
  .btn {{
    background: var(--accent);
    color: #0b0f17;
    border: none;
    border-radius: 6px;
    padding: 8px 14px;
    font-weight: 700;
    cursor: pointer;
    font-size: 13px;
  }}
  .btn:hover {{ filter: brightness(1.08); }}
  .run-list {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-height: 68vh;
    overflow-y: auto;
    margin-top: 10px;
  }}
  .run-item {{
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    cursor: pointer;
    text-align: left;
    color: var(--text);
    width: 100%;
  }}
  .run-item:hover, .run-item.selected {{
    border-color: var(--accent);
  }}
  .run-item .title {{ font-family: var(--mono); font-size: 12px; font-weight: 600; word-break: break-all; }}
  .run-item .sub {{ font-size: 12px; color: var(--muted); margin-top: 4px; display: flex; gap: 6px; flex-wrap: wrap; }}
  pre {{
    background: #080c13;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    overflow-x: auto;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.45;
    margin: 8px 0 0;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }}
  th, td {{
    border-bottom: 1px solid var(--border);
    padding: 8px 10px;
    text-align: left;
    vertical-align: top;
  }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; text-transform: uppercase; }}
  .controls {{ display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin-bottom: 14px; }}
  .controls > * {{ flex: 1 1 200px; }}
  .controls .btn {{ flex: 0 0 auto; }}
  .muted {{ color: var(--muted); font-size: 13px; }}
</style>
</head>
<body>
<header>
  <div class="brand">
    <span class="brand-mark"></span>
    <h1>IronTools Forge Dashboard</h1>
    <span class="pill" id="version-pill"></span>
  </div>
  <div class="meta-bar">
    <span id="workspace-label"></span>
    <span class="pill ok" id="health-pill">loading...</span>
  </div>
</header>

<nav>
  <button class="active" data-tab="runs">Runs &amp; Timeline</button>
  <button data-tab="diff">Run Diff</button>
  <button data-tab="exceptions">Exceptions</button>
  <button data-tab="workflows">Workflow Savings</button>
  <button data-tab="catalog">Arsenal (15 Tools)</button>
</nav>

<main>
  <section id="tab-runs" class="panel active">
    <div class="grid-2">
      <div class="card">
        <h2>IronTrace Runs</h2>
        <input type="text" id="run-filter" placeholder="Filter by path, run_id, status...">
        <div class="run-list" id="run-list"><div class="muted">Scanning workspace...</div></div>
      </div>
      <div class="card" id="run-detail">
        <h2>Run Inspector</h2>
        <div class="muted">Select an IronTrace run on the left to inspect its timeline, validation, and events.</div>
      </div>
    </div>
  </section>

  <section id="tab-diff" class="panel">
    <div class="card">
      <h2>Compare Two IronTrace Runs</h2>
      <div class="controls">
        <select id="diff-a"></select>
        <select id="diff-b"></select>
        <button class="btn" id="btn-diff">Diff Runs</button>
      </div>
      <div id="diff-output"><div class="muted">Pick two runs and click Diff Runs.</div></div>
    </div>
  </section>

  <section id="tab-exceptions" class="panel">
    <div class="card">
      <h2>Exception Engine Analysis</h2>
      <div class="controls">
        <select id="exc-path"></select>
        <button class="btn" id="btn-exc">Analyze Failures</button>
      </div>
      <div id="exc-output"><div class="muted">Select a run to extract error clusters and remediation runbooks.</div></div>
    </div>
  </section>

  <section id="tab-workflows" class="panel">
    <div class="card">
      <h2>Workflow Distiller Savings</h2>
      <div class="controls">
        <input type="text" id="wf-dir" value="." placeholder="Relative directory inside workspace (e.g. .)">
        <button class="btn" id="btn-wf">Analyze ROI</button>
      </div>
      <div id="wf-output"><div class="muted">Enter a traces directory relative to the workspace and click Analyze ROI.</div></div>
    </div>
  </section>

  <section id="tab-catalog" class="panel">
    <div class="card">
      <h2>IronTools Arsenal</h2>
      <div id="catalog-output"><div class="muted">Loading catalog...</div></div>
    </div>
  </section>
</main>

<script>
const WORKSPACE = {ws_label};
const VERSION = {ver_label};
let ALL_RUNS = [];

function escapeHtml(value) {{
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}}

async function apiGet(url) {{
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) {{
    throw new Error(data.error || ("HTTP " + res.status));
  }}
  return data;
}}

function statusClass(status) {{
  const s = String(status || "").toLowerCase();
  if (s === "success" || s === "ok" || s === "pass") return "ok";
  if (s === "failure" || s === "error" || s === "invalid" || s === "fail") return "fail";
  return "warn";
}}

function setupTabs() {{
  document.querySelectorAll("nav button").forEach((btn) => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("nav button").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
    }});
  }});
}}

function renderRunList() {{
  const q = (document.getElementById("run-filter").value || "").toLowerCase();
  const list = document.getElementById("run-list");
  const filtered = ALL_RUNS.filter((r) =>
    (r.path || "").toLowerCase().includes(q) ||
    (r.run_id || "").toLowerCase().includes(q) ||
    (r.status || "").toLowerCase().includes(q) ||
    (r.goal || "").toLowerCase().includes(q)
  );
  if (!filtered.length) {{
    list.innerHTML = '<div class="muted">No IronTrace .jsonl runs found in workspace.</div>';
    return;
  }}
  list.innerHTML = filtered.map((r) => `
    <button class="run-item" data-path="${{escapeHtml(r.path)}}">
      <div class="title">${{escapeHtml(r.path)}}</div>
      <div class="sub">
        <span class="pill ${{statusClass(r.status)}}">${{escapeHtml(r.status)}}</span>
        <span>${{escapeHtml(r.events)}} events</span>
        <span>${{escapeHtml(r.llm_calls)}} llm</span>
        <span>${{escapeHtml(r.tool_calls)}} tools</span>
      </div>
    </button>
  `).join("");
  list.querySelectorAll(".run-item").forEach((el) => {{
    el.addEventListener("click", () => {{
      list.querySelectorAll(".run-item").forEach((x) => x.classList.remove("selected"));
      el.classList.add("selected");
      loadRun(el.dataset.path);
    }});
  }});
}}

function populateRunSelects() {{
  const opts = ALL_RUNS.map((r) => `<option value="${{escapeHtml(r.path)}}">${{escapeHtml(r.path)}} (${{escapeHtml(r.status)}})</option>`).join("");
  ["diff-a", "diff-b", "exc-path"].forEach((id) => {{
    const el = document.getElementById(id);
    el.innerHTML = opts || '<option value="">(no runs found)</option>';
  }});
  if (ALL_RUNS.length >= 2) {{
    document.getElementById("diff-b").selectedIndex = 1;
  }}
}}

async function loadRun(path) {{
  const box = document.getElementById("run-detail");
  box.innerHTML = '<div class="muted">Loading run...</div>';
  try {{
    const d = await apiGet("/api/run?path=" + encodeURIComponent(path));
    const val = d.validation || {{}};
    box.innerHTML = `
      <h2>${{escapeHtml(d.path)}}</h2>
      <div class="kpi-row">
        <div class="kpi"><div class="label">Status</div><div class="val">${{escapeHtml(d.status)}}</div></div>
        <div class="kpi"><div class="label">Events</div><div class="val">${{escapeHtml((d.events || []).length)}}</div></div>
        <div class="kpi"><div class="label">IronTrace</div><div class="val">${{val.ok ? "VALID" : "INVALID"}}</div></div>
        <div class="kpi"><div class="label">Errors</div><div class="val">${{escapeHtml((d.stats || {{}}).errors || 0)}}</div></div>
      </div>
      <div class="muted"><strong>Goal:</strong> ${{escapeHtml(d.goal || "-")}} &nbsp;|&nbsp; <strong>Run ID:</strong> ${{escapeHtml(d.run_id || "-")}}</div>
      <h3 style="margin-top:16px">Timeline</h3>
      <pre>${{escapeHtml(d.timeline || "")}}</pre>
    `;
  }} catch (err) {{
    box.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runDiff() {{
  const a = document.getElementById("diff-a").value;
  const b = document.getElementById("diff-b").value;
  const out = document.getElementById("diff-output");
  if (!a || !b) {{
    out.innerHTML = '<div class="muted">Select both runs first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Computing diff...</div>';
  try {{
    const d = await apiGet("/api/diff?a=" + encodeURIComponent(a) + "&b=" + encodeURIComponent(b));
    const st = d.status || {{}};
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Run A</div><div class="val">${{escapeHtml(st.a || "-")}}</div></div>
        <div class="kpi"><div class="label">Run B</div><div class="val">${{escapeHtml(st.b || "-")}}</div></div>
        <div class="kpi"><div class="label">Diff Entries</div><div class="val">${{escapeHtml((d.entries || []).length)}}</div></div>
      </div>
      <pre>${{escapeHtml(d.rendered || "")}}</pre>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runExceptions() {{
  const p = document.getElementById("exc-path").value;
  const out = document.getElementById("exc-output");
  if (!p) {{
    out.innerHTML = '<div class="muted">Select a run first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Analyzing exceptions...</div>';
  try {{
    const d = await apiGet("/api/exceptions?path=" + encodeURIComponent(p));
    if (!d.clusters || !d.clusters.length) {{
      out.innerHTML = '<div class="pill ok">No exceptions detected in this trace.</div>';
      return;
    }}
    out.innerHTML = `
      <div class="muted" style="margin-bottom:10px">${{escapeHtml(d.total_events)}} error event(s) grouped into ${{escapeHtml(d.clusters.length)}} cluster(s).</div>
      <table>
        <thead><tr><th>Type</th><th>Count</th><th>Template</th><th>Runbook</th></tr></thead>
        <tbody>
          ${{d.clusters.map((c) => `
            <tr>
              <td><code>${{escapeHtml(c.exc_type)}}</code></td>
              <td>${{escapeHtml(c.count)}}</td>
              <td>${{escapeHtml(c.template)}}</td>
              <td><strong>${{escapeHtml((c.runbook || {{}}).title || "-")}}</strong><br><span class="muted">${{escapeHtml((c.runbook || {{}}).summary || "")}}</span></td>
            </tr>
          `).join("")}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runWorkflows() {{
  const dir = document.getElementById("wf-dir").value || ".";
  const out = document.getElementById("wf-output");
  out.innerHTML = '<div class="muted">Analyzing LLM call sites...</div>';
  try {{
    const d = await apiGet("/api/workflows?dir=" + encodeURIComponent(dir));
    const sav = (d.totals || {{}}).saved || {{}};
    const bef = (d.totals || {{}}).before || {{}};
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Replaceable Sites</div><div class="val">${{escapeHtml(d.replaced_count)}} / ${{escapeHtml(d.site_count)}}</div></div>
        <div class="kpi"><div class="label">Calls Saved</div><div class="val">${{escapeHtml(sav.calls || 0)}} / ${{escapeHtml(bef.calls || 0)}}</div></div>
        <div class="kpi"><div class="label">Tokens Saved</div><div class="val">${{escapeHtml((sav.tokens_in || 0) + (sav.tokens_out || 0))}}</div></div>
        <div class="kpi"><div class="label">Cost Saved</div><div class="val">$${{escapeHtml(Number(sav.cost_usd || 0).toFixed(5))}}</div></div>
      </div>
      <table>
        <thead><tr><th>Site</th><th>Model</th><th>Examples</th><th>Decision</th><th>Reason</th></tr></thead>
        <tbody>
          ${{(d.sites || []).map((s) => `
            <tr>
              <td><code>${{escapeHtml(s.name)}}</code></td>
              <td>${{escapeHtml(s.model)}}</td>
              <td>${{escapeHtml(s.n_examples)}}</td>
              <td><span class="pill ${{s.decision === "replace" ? "ok" : "warn"}}">${{escapeHtml(s.decision)}}</span></td>
              <td>${{escapeHtml(s.reason)}}</td>
            </tr>
          `).join("") || '<tr><td colspan="5" class="muted">No LLM call sites found in directory.</td></tr>'}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function init() {{
  document.getElementById("version-pill").textContent = "v" + VERSION;
  document.getElementById("workspace-label").textContent = WORKSPACE;
  setupTabs();
  document.getElementById("run-filter").addEventListener("input", renderRunList);
  document.getElementById("btn-diff").addEventListener("click", runDiff);
  document.getElementById("btn-exc").addEventListener("click", runExceptions);
  document.getElementById("btn-wf").addEventListener("click", runWorkflows);

  try {{
    const health = await apiGet("/api/health");
    const hp = document.getElementById("health-pill");
    hp.textContent = health.tools_healthy + "/" + health.tools_total + " tools ready";
  }} catch (err) {{
    document.getElementById("health-pill").textContent = "health error";
  }}

  try {{
    const runsRes = await apiGet("/api/runs");
    ALL_RUNS = runsRes.runs || [];
    renderRunList();
    populateRunSelects();
    if (ALL_RUNS.length) {{
      loadRun(ALL_RUNS[0].path);
    }}
  }} catch (err) {{
    document.getElementById("run-list").innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}

  try {{
    const cat = await apiGet("/api/catalog");
    document.getElementById("catalog-output").innerHTML = `
      <table>
        <thead><tr><th>Stage</th><th>Tool</th><th>CLI</th><th>Status</th><th>Description</th></tr></thead>
        <tbody>
          ${{(cat.tools || []).map((t) => `
            <tr>
              <td><span class="pill ${{escapeHtml(t.stage)}}">${{escapeHtml(t.stage)}}</span></td>
              <td><strong>${{escapeHtml(t.title)}}</strong><br><span class="muted">${{escapeHtml(t.name)}}</span></td>
              <td><code>${{escapeHtml(t.cli_name)}}</code></td>
              <td><span class="pill ${{statusClass((t.health || {{}}).status)}}">${{escapeHtml((t.health || {{}}).status || "unknown")}}</span></td>
              <td>${{escapeHtml(t.description)}}</td>
            </tr>
          `).join("")}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    document.getElementById("catalog-output").innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

init();
</script>
</body>
</html>
"""


class IronToolsHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding workspace configuration for clean lifecycle & testing."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        workspace: Path,
        *,
        quiet: bool = False,
    ) -> None:
        self.workspace = workspace.resolve()
        self.quiet = quiet
        super().__init__(server_address, IronToolsUIHandler)


class IronToolsUIHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the dashboard HTML and read-only IronTools JSON APIs."""

    server: IronToolsHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if not self.server.quiet:
            super().log_message(format, *args)

    def _send_security_headers(self, *, is_api: bool) -> None:
        self.send_header("Content-Security-Policy", _CSP_HEADER)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if is_api:
            self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: Any) -> None:
        body = (json.dumps(payload, default=str, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers(is_api=True)
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers(is_api=False)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)

        if route in ("/", "/index.html"):
            self._send_html(_build_dashboard_html(self.server.workspace))
            return

        try:
            if route == "/api/health":
                self._handle_health()
            elif route == "/api/catalog":
                self._handle_catalog()
            elif route == "/api/runs":
                self._handle_runs()
            elif route == "/api/run":
                self._handle_run(qs)
            elif route == "/api/diff":
                self._handle_diff(qs)
            elif route == "/api/exceptions":
                self._handle_exceptions(qs)
            elif route == "/api/workflows":
                self._handle_workflows(qs)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"not found: {route}"})
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})

    def _param(self, qs: dict[str, list[str]], name: str, *, required: bool = True) -> str:
        vals = qs.get(name)
        if not vals or not vals[0].strip():
            if required:
                raise ValueError(f"missing required query parameter {name!r}")
            return ""
        return vals[0]

    def _handle_health(self) -> None:
        health = [check_tool_health(t) for t in TOOLS]
        healthy = sum(1 for h in health if h["status"] == "ok")
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "version": __version__,
                "workspace": str(self.server.workspace),
                "python": platform.python_version(),
                "tools_healthy": healthy,
                "tools_total": len(TOOLS),
            },
        )

    def _handle_catalog(self) -> None:
        self._send_json(
            HTTPStatus.OK,
            {
                "version": __version__,
                "stages": list(STAGES),
                "tools": [{**t.to_dict(), "health": check_tool_health(t)} for t in TOOLS],
            },
        )

    def _handle_runs(self) -> None:
        runs = _discover_runs(self.server.workspace)
        self._send_json(HTTPStatus.OK, {"workspace": str(self.server.workspace), "count": len(runs), "runs": runs})

    def _handle_run(self, qs: dict[str, list[str]]) -> None:
        raw_path = self._param(qs, "path", required=True)
        fpath = _resolve_workspace_path(self.server.workspace, raw_path)
        if not fpath.is_file():
            raise FileNotFoundError(f"run file not found: {raw_path}")
        fr = import_tool("flight-recorder")
        val = fr.validate_file(fpath)
        run = fr.load_run(fpath, tolerant=True)
        stats = fr.run_stats(run)
        timeline = fr.render_timeline(run, charset="ascii", color=False)
        self._send_json(
            HTTPStatus.OK,
            {
                "path": fpath.relative_to(self.server.workspace).as_posix(),
                "run_id": run.run_id,
                "goal": run.goal,
                "agent": run.agent,
                "status": run.status,
                "stats": stats,
                "validation": val.to_dict(),
                "timeline": timeline,
                "events": [e.to_dict() for e in run.events],
            },
        )

    def _handle_diff(self, qs: dict[str, list[str]]) -> None:
        raw_a = self._param(qs, "a", required=True)
        raw_b = self._param(qs, "b", required=True)
        path_a = _resolve_workspace_path(self.server.workspace, raw_a)
        path_b = _resolve_workspace_path(self.server.workspace, raw_b)
        if not path_a.is_file():
            raise FileNotFoundError(f"run file not found: {raw_a}")
        if not path_b.is_file():
            raise FileNotFoundError(f"run file not found: {raw_b}")
        fr = import_tool("flight-recorder")
        diff = fr.diff_runs(fr.load_run(path_a, tolerant=True), fr.load_run(path_b, tolerant=True))
        out = diff.to_dict()
        out["rendered"] = diff.render()
        self._send_json(HTTPStatus.OK, out)

    def _handle_exceptions(self, qs: dict[str, list[str]]) -> None:
        raw_path = self._param(qs, "path", required=True)
        fpath = _resolve_workspace_path(self.server.workspace, raw_path)
        if not fpath.is_file():
            raise FileNotFoundError(f"file not found: {raw_path}")
        ee = import_tool("exception-engine")
        events = ee.parse_file(fpath, fmt="auto")
        store = ee.Store(":memory:")
        try:
            store.add(events)
            clusters: list[dict[str, Any]] = []
            for c in store.clusters():
                cd = c.to_dict()
                cd["runbook"] = ee.build_runbook(c).to_dict()
                clusters.append(cd)
        finally:
            store.close()
        self._send_json(
            HTTPStatus.OK,
            {
                "path": fpath.relative_to(self.server.workspace).as_posix(),
                "total_events": len(events),
                "clusters": clusters,
            },
        )

    def _handle_workflows(self, qs: dict[str, list[str]]) -> None:
        raw_dir = self._param(qs, "dir", required=False) or "."
        ws_root = self.server.workspace.resolve()
        target = _resolve_workspace_path(ws_root, raw_dir)
        if not target.exists():
            raise FileNotFoundError(f"path not found: {raw_dir}")

        # Collect only workspace-confined .jsonl files (never follow symlinks escaping ws_root)
        confined_files: list[Path] = []
        if target.is_file():
            confined_files.append(target)
        else:
            for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                cur_dir = Path(dirpath)
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d not in _SKIP_DIRS and not (cur_dir / d).is_symlink()
                )
                for fname in sorted(filenames):
                    if not fname.endswith(".jsonl"):
                        continue
                    cand = cur_dir / fname
                    try:
                        resolved = cand.resolve()
                    except OSError:
                        continue
                    if resolved.is_relative_to(ws_root) and resolved.is_file():
                        confined_files.append(resolved)

        wd = import_tool("workflow-distiller")
        if confined_files:
            plan = wd.analyze(confined_files)
            totals = plan.totals().to_dict()
            sites_out = [
                {
                    "id": s.id,
                    "name": s.name,
                    "model": s.model,
                    "n_examples": s.n_examples,
                    "decision": s.decision,
                    "reason": s.reason,
                }
                for s in plan.sites
            ]
            traces_out = plan.traces
            site_count = len(plan.sites)
            replaced_count = len(plan.replaced)
            kept_count = len(plan.kept)
        else:
            totals = {
                "before": {"calls": 0, "tokens_in": 0, "tokens_out": 0, "latency_ms": 0.0, "cost_usd": 0.0},
                "after": {"calls": 0, "tokens_in": 0, "tokens_out": 0, "latency_ms": 0.0, "cost_usd": 0.0},
                "saved": {"calls": 0, "tokens_in": 0, "tokens_out": 0, "latency_ms": 0.0, "cost_usd": 0.0},
                "saved_per_1k_calls_usd": 0.0,
            }
            sites_out = []
            traces_out = []
            site_count = 0
            replaced_count = 0
            kept_count = 0

        self._send_json(
            HTTPStatus.OK,
            {
                "dir": target.relative_to(ws_root).as_posix() or ".",
                "traces": traces_out,
                "site_count": site_count,
                "replaced_count": replaced_count,
                "kept_count": kept_count,
                "totals": totals,
                "sites": sites_out,
            },
        )


def create_server(
    workspace: str | Path = ".",
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    quiet: bool = False,
) -> IronToolsHTTPServer:
    """Create (without starting serve_forever) an ``IronToolsHTTPServer`` instance."""
    ws = Path(workspace).expanduser().resolve()
    if not ws.exists() or not ws.is_dir():
        raise ValueError(f"workspace directory does not exist: {workspace}")
    return IronToolsHTTPServer((host, port), ws, quiet=quiet)


def serve_ui(
    workspace: str | Path = ".",
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    """Run the local IronTools dashboard until interrupted."""
    server = create_server(workspace=workspace, host=host, port=port, quiet=False)
    bound_host, bound_port = server.server_address[:2]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"IronTools Dashboard serving {server.workspace} at {url}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
