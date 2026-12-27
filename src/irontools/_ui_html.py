"""Self-contained dark forge/iron HTML/CSS/JS dashboard template for IronTools Web UI."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import __version__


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
  <button data-tab="verify">Verify</button>
  <button data-tab="exceptions">Exceptions</button>
  <button data-tab="workflows">Workflow Savings</button>
  <button data-tab="decisions">Decisions</button>
  <button data-tab="profiler">Profiler</button>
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

  <section id="tab-verify" class="panel">
    <div class="card">
      <h2>Objective Verifier</h2>
      <div class="controls">
        <select id="ver-trace"></select>
        <input type="text" id="ver-root" value="." placeholder="Workspace root dir (default: .)">
        <input type="text" id="ver-spec" placeholder="Optional spec JSON path">
        <button class="btn" id="btn-verify">Verify</button>
      </div>
      <div id="ver-output"><div class="muted">Select a trace and/or enter an objective spec path inside the workspace, then click Verify.</div></div>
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

  <section id="tab-decisions" class="panel">
    <div class="card">
      <h2>Decision Distiller Rules</h2>
      <div class="controls">
        <input type="text" id="dec-path" placeholder="Relative path to decision-distiller model JSON (e.g. model.json)">
        <button class="btn" id="btn-dec">Load Model</button>
      </div>
      <div id="dec-output"><div class="muted">Enter a saved decision-distiller model JSON path inside the workspace and click Load Model.</div></div>
    </div>
  </section>

  <section id="tab-profiler" class="panel">
    <div class="card">
      <h2>Model Profiler &amp; Pareto Frontier</h2>
      <div class="controls">
        <input type="text" id="prof-path" placeholder="Relative path to model-profiler run dir or JSON">
        <select id="prof-axis">
          <option value="auto">Auto X-Axis (Cost or Latency)</option>
          <option value="latency_p50_ms">Latency (p50 ms)</option>
          <option value="cost_per_item">Cost / Item ($)</option>
        </select>
        <button class="btn" id="btn-prof">Load Profile</button>
      </div>
      <div id="prof-output"><div class="muted">Enter a model-profiler run directory or JSON report path inside the workspace and click Load Profile.</div></div>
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
  if (s === "success" || s === "ok" || s === "pass" || s === "achieved" || s === "consistent") return "ok";
  if (
    s === "failure" || s === "error" || s === "invalid" || s === "fail" ||
    s === "not_achieved" || s === "claimed_success_but_failed" || s === "overclaimed_partial"
  ) return "fail";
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
  const verSel = document.getElementById("ver-trace");
  verSel.innerHTML = '<option value="">(no trace / spec only)</option>' + opts;
  if (ALL_RUNS.length >= 1) {{
    verSel.selectedIndex = 1;
  }}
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

async function runVerify() {{
  const trace = (document.getElementById("ver-trace").value || "").trim();
  const root = (document.getElementById("ver-root").value || ".").trim();
  const spec = (document.getElementById("ver-spec").value || "").trim();
  const out = document.getElementById("ver-output");
  if (!trace && !spec) {{
    out.innerHTML = '<div class="muted">Select a trace or provide a spec JSON path first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Verifying against workspace evidence...</div>';
  const qs = new URLSearchParams();
  if (trace) qs.set("trace", trace);
  if (root) qs.set("root", root);
  if (spec) qs.set("spec", spec);
  try {{
    const d = await apiGet("/api/verify?" + qs.toString());
    const checks = d.checks || [];
    const flags = d.flags || [];
    const claim = d.claim || null;
    const evs = d.evidence || [];
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Verdict</div><div class="val"><span class="pill ${{statusClass(d.verdict)}}">${{escapeHtml(d.verdict)}}</span></div></div>
        <div class="kpi"><div class="label">Status</div><div class="val">${{escapeHtml(d.status)}}</div></div>
        <div class="kpi"><div class="label">Discrepancy</div><div class="val"><span class="pill ${{d.discrepancy ? "fail" : "ok"}}">${{d.discrepancy ? "YES" : "NO"}}</span></div></div>
        <div class="kpi"><div class="label">Checks</div><div class="val">${{escapeHtml(checks.length)}}</div></div>
      </div>
      ${{claim ? `<div class="muted" style="margin-bottom:10px"><strong>Claim (${{escapeHtml(claim.status)}}):</strong> ${{escapeHtml(claim.text || "(none)")}}</div>` : ""}}
      ${{flags.length ? `<div style="margin-bottom:12px">${{flags.map((f) => `<div class="pill fail" style="margin:2px 4px 2px 0">${{escapeHtml(f)}}</div>`).join("")}}</div>` : ""}}
      <table>
        <thead><tr><th>Scope</th><th>Check</th><th>Type</th><th>Status</th><th>Message / Evidence</th></tr></thead>
        <tbody>
          ${{checks.map((c) => `
            <tr>
              <td><span class="pill">${{escapeHtml(c.scope)}}</span></td>
              <td><code>${{escapeHtml(c.id)}}</code></td>
              <td>${{escapeHtml(c.type)}}</td>
              <td><span class="pill ${{statusClass(c.status)}}">${{escapeHtml(c.status)}}</span></td>
              <td>${{escapeHtml(c.message || c.evidence || "-")}}</td>
            </tr>
          `).join("") || '<tr><td colspan="5" class="muted">No mechanical checks produced.</td></tr>'}}
        </tbody>
      </table>
      ${{evs.length ? `<h3 style="margin-top:14px">Evidence</h3><pre>${{escapeHtml(evs.map((e) => "[" + e.source + "] " + (e.detail || "")).join("\\n"))}}</pre>` : ""}}
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runDecisions() {{
  const p = (document.getElementById("dec-path").value || "").trim();
  const out = document.getElementById("dec-output");
  if (!p) {{
    out.innerHTML = '<div class="muted">Enter a model JSON path inside the workspace first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Loading decision model...</div>';
  try {{
    const d = await apiGet("/api/decisions?path=" + encodeURIComponent(p));
    const cs = d.confidence_summary || {{}};
    const cov = cs.coverage != null ? (Number(cs.coverage) * 100).toFixed(1) + "%" : "-";
    const cvAcc = cs.cv_accuracy != null ? (Number(cs.cv_accuracy) * 100).toFixed(1) + "%" : "-";
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Label</div><div class="val">${{escapeHtml(d.label)}}</div></div>
        <div class="kpi"><div class="label">Threshold</div><div class="val">${{escapeHtml(Number(d.threshold || 0).toFixed(3))}}</div></div>
        <div class="kpi"><div class="label">Coverage</div><div class="val">${{escapeHtml(cov)}}</div></div>
        <div class="kpi"><div class="label">CV Accuracy</div><div class="val">${{escapeHtml(cvAcc)}}</div></div>
        <div class="kpi"><div class="label">Rules (Auto / Esc)</div><div class="val">${{escapeHtml(cs.automated_rules || 0)}} / ${{escapeHtml(cs.escalated_rules || 0)}}</div></div>
      </div>
      <div class="muted" style="margin-bottom:10px">
        <strong>Classes:</strong> ${{(d.classes || []).map((c) => `<span class="pill">${{escapeHtml(c)}}</span>`).join(" ")}}
        &nbsp;|&nbsp;
        <strong>Features:</strong> ${{(d.features || []).map((f) => `<span class="pill">${{escapeHtml(f.name)}} (${{escapeHtml(f.kind)}})</span>`).join(" ")}}
      </div>
      <table>
        <thead><tr><th>Conditions</th><th>Decision</th><th>Confidence</th><th>n</th><th>Action</th></tr></thead>
        <tbody>
          ${{(d.rules || []).map((r) => `
            <tr>
              <td><code>${{escapeHtml((r.conditions || []).join(" AND ") || "ALWAYS")}}</code></td>
              <td><strong>${{escapeHtml(r.decision)}}</strong></td>
              <td>${{escapeHtml(Number(r.confidence || 0).toFixed(3))}}</td>
              <td>${{escapeHtml(r.n)}}</td>
              <td><span class="pill ${{r.escalate ? "warn" : "ok"}}">${{r.escalate ? "ESCALATE" : "AUTOMATE"}}</span></td>
            </tr>
          `).join("") || '<tr><td colspan="5" class="muted">No rules extracted.</td></tr>'}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

let LAST_PROFILER_DATA = null;

function renderParetoSvg(data, axisChoice) {{
  const models = data.models || [];
  if (!models.length) {{
    return '<div class="muted">No model points to chart.</div>';
  }}
  const xKey = axisChoice === "auto" ? (data.x_metric || "latency_p50_ms") : axisChoice;
  const xLabel = xKey === "cost_per_item" ? "Cost per Item ($)" : "Median Latency p50 (ms)";
  const paretoFlag = xKey === "cost_per_item" ? "pareto_cost" : "pareto_latency";
  const W = 760, H = 320, padL = 64, padR = 32, padT = 24, padB = 48;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const xs = models.map((m) => Number(m[xKey] || 0));
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const spanX = maxX > minX ? (maxX - minX) : (maxX > 0 ? maxX * 0.2 : 1.0);
  const xLo = Math.max(0, minX - spanX * 0.08);
  const xHi = maxX + spanX * 0.12;
  const sx = (v) => padL + ((v - xLo) / (xHi - xLo || 1)) * plotW;
  const sy = (acc) => padT + (1 - Math.max(0, Math.min(1, acc))) * plotH;

  const grid = [];
  for (let i = 0; i <= 4; i++) {{
    const frac = i / 4;
    const y = (padT + (1 - frac) * plotH).toFixed(1);
    grid.push(`<line x1="${{padL}}" y1="${{y}}" x2="${{W - padR}}" y2="${{y}}" stroke="#263248" stroke-width="1"/>`);
    grid.push(`<text x="${{padL - 8}}" y="${{(Number(y) + 4).toFixed(1)}}" fill="#8ea0bc" font-size="11" text-anchor="end">${{Math.round(frac * 100)}}%</text>`);
  }}
  for (let i = 0; i <= 4; i++) {{
    const frac = i / 4;
    const xv = xLo + frac * (xHi - xLo);
    const x = (padL + frac * plotW).toFixed(1);
    const lbl = xKey === "cost_per_item" ? ("$" + xv.toFixed(5)) : (xv.toFixed(0) + "ms");
    grid.push(`<line x1="${{x}}" y1="${{padT}}" x2="${{x}}" y2="${{padT + plotH}}" stroke="#1e293d" stroke-width="1"/>`);
    grid.push(`<text x="${{x}}" y="${{H - 22}}" fill="#8ea0bc" font-size="11" text-anchor="middle">${{escapeHtml(lbl)}}</text>`);
  }}

  const frontPts = models
    .filter((m) => m[paretoFlag])
    .slice()
    .sort((a, b) => Number(a[xKey] || 0) - Number(b[xKey] || 0));
  const poly = frontPts.length >= 2
    ? `<polyline fill="none" stroke="#ff8c1a" stroke-width="2" stroke-dasharray="5,4" points="${{frontPts.map((p) => sx(Number(p[xKey] || 0)).toFixed(1) + "," + sy(Number(p.accuracy || 0)).toFixed(1)).join(" ")}}"/>`
    : "";

  const dots = models.map((m) => {{
    const cx = sx(Number(m[xKey] || 0)).toFixed(1);
    const cy = sy(Number(m.accuracy || 0)).toFixed(1);
    const isP = Boolean(m[paretoFlag]);
    const fill = isP ? "#06d6a0" : "#4cc9f0";
    const stroke = isP ? "#ff8c1a" : "#0b0f17";
    const r = isP ? 6.5 : 5;
    const tip = `${{m.model}} | acc=${{(Number(m.accuracy || 0) * 100).toFixed(1)}}% | p50=${{Number(m.latency_p50_ms || 0).toFixed(1)}}ms | cost=$${{Number(m.cost_per_item || 0).toFixed(6)}}${{isP ? " [PARETO]" : ""}}`;
    return `<g><circle cx="${{cx}}" cy="${{cy}}" r="${{r}}" fill="${{fill}}" stroke="${{stroke}}" stroke-width="2"><title>${{escapeHtml(tip)}}</title></circle><text x="${{(Number(cx) + 9).toFixed(1)}}" y="${{(Number(cy) + 4).toFixed(1)}}" fill="#e6edf7" font-size="11">${{escapeHtml(m.model)}}</text></g>`;
  }}).join("");

  return `
    <svg viewBox="0 0 ${{W}} ${{H}}" width="100%" style="max-height:360px;background:#080c13;border:1px solid #263248;border-radius:8px;margin-bottom:14px" role="img" aria-label="Pareto frontier scatter chart">
      ${{grid.join("")}}
      ${{poly}}
      ${{dots}}
      <text x="${{padL + plotW / 2}}" y="${{H - 6}}" fill="#8ea0bc" font-size="12" text-anchor="middle">${{escapeHtml(xLabel)}} (lower is better)</text>
      <text x="16" y="${{padT + plotH / 2}}" fill="#8ea0bc" font-size="12" text-anchor="middle" transform="rotate(-90 16 ${{padT + plotH / 2}})">Accuracy (higher is better)</text>
    </svg>
  `;
}}

function renderProfilerView(d) {{
  const out = document.getElementById("prof-output");
  const axisChoice = document.getElementById("prof-axis").value || "auto";
  const xKey = axisChoice === "auto" ? (d.x_metric || "latency_p50_ms") : axisChoice;
  const paretoFlag = xKey === "cost_per_item" ? "pareto_cost" : "pareto_latency";
  const models = d.models || [];
  const topAcc = models.length ? Math.max(...models.map((m) => Number(m.accuracy || 0))) : 0;
  const frontCount = models.filter((m) => Boolean(m[paretoFlag])).length;
  out.innerHTML = `
    <div class="kpi-row">
      <div class="kpi"><div class="label">Models</div><div class="val">${{escapeHtml(models.length)}}</div></div>
      <div class="kpi"><div class="label">Categories</div><div class="val">${{escapeHtml((d.categories || []).length)}}</div></div>
      <div class="kpi"><div class="label">Pareto Frontier</div><div class="val">${{escapeHtml(frontCount)}}</div></div>
      <div class="kpi"><div class="label">Top Accuracy</div><div class="val">${{escapeHtml((topAcc * 100).toFixed(1))}}%</div></div>
    </div>
    ${{renderParetoSvg(d, axisChoice)}}
    <table>
      <thead><tr><th>Model</th><th>Accuracy</th><th>p50 Latency</th><th>p95 Latency</th><th>Cost / Item</th><th>Failure Rate</th><th>Pareto</th></tr></thead>
      <tbody>
        ${{models.map((m) => `
          <tr>
            <td><code>${{escapeHtml(m.model)}}</code></td>
            <td>${{escapeHtml((Number(m.accuracy || 0) * 100).toFixed(1))}}%</td>
            <td>${{escapeHtml(Number(m.latency_p50_ms || 0).toFixed(1))}} ms</td>
            <td>${{escapeHtml(Number(m.latency_p95_ms || 0).toFixed(1))}} ms</td>
            <td>$${{escapeHtml(Number(m.cost_per_item || 0).toFixed(6))}}</td>
            <td>${{escapeHtml((Number(m.failure_rate || 0) * 100).toFixed(1))}}%</td>
            <td><span class="pill ${{m[paretoFlag] ? "ok" : ""}}">${{m[paretoFlag] ? "PARETO" : "dominated"}}</span></td>
          </tr>
        `).join("")}}
      </tbody>
    </table>
  `;
}}

async function runProfiler() {{
  const p = (document.getElementById("prof-path").value || "").trim();
  const out = document.getElementById("prof-output");
  if (!p) {{
    out.innerHTML = '<div class="muted">Enter a model-profiler run directory or JSON file path first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Loading profiler metrics...</div>';
  try {{
    const d = await apiGet("/api/profiler?path=" + encodeURIComponent(p));
    LAST_PROFILER_DATA = d;
    renderProfilerView(d);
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
  document.getElementById("btn-verify").addEventListener("click", runVerify);
  document.getElementById("btn-exc").addEventListener("click", runExceptions);
  document.getElementById("btn-wf").addEventListener("click", runWorkflows);
  document.getElementById("btn-dec").addEventListener("click", runDecisions);
  document.getElementById("btn-prof").addEventListener("click", runProfiler);
  document.getElementById("prof-axis").addEventListener("change", () => {{
    if (LAST_PROFILER_DATA) renderProfilerView(LAST_PROFILER_DATA);
  }});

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
