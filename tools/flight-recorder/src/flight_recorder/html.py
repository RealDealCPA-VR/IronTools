"""Self-contained HTML timeline viewer (one file, inline CSS/JS, no external assets)."""
from __future__ import annotations

import html as _html
import json
from typing import Any

from .stats import run_stats
from .timeline import build_tree
from .trace import Run, to_jsonable


def _safe_json(value: Any) -> str:
    """JSON that is safe to embed in a <script> element."""
    text = json.dumps(to_jsonable(value), ensure_ascii=False, separators=(",", ":"))
    return (text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


CSS = r"""
:root{--bg:#0f1218;--panel:#171b24;--line:#262c3a;--fg:#d8dee9;--dim:#8a93a6;--accent:#6cb6ff;
--tool:#4fb39b;--llm:#b48ead;--span:#6cb6ff;--decision:#ebcb8b;--state:#88c0d0;--obs:#a3be8c;--err:#ef6b73;}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:13px/1.45 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
header{padding:14px 18px;border-bottom:1px solid var(--line);background:var(--panel)}
h1{font-size:15px;margin:0 0 6px}.meta{color:var(--dim)}.meta b{color:var(--fg);font-weight:600}
.pill{display:inline-block;padding:0 8px;border-radius:9px;font-size:11px;margin-left:6px}
.pill.success{background:#1f4d3a;color:#9fe3c1}.pill.failure,.pill.incomplete{background:#5a1f26;color:#ffb3b8}
.pill.aborted{background:#5a4a1f;color:#ffe3a3}
.cards{display:flex;gap:10px;margin-top:10px;flex-wrap:wrap}.card{background:var(--bg);border:1px solid var(--line);
border-radius:6px;padding:6px 10px}.card .k{color:var(--dim);font-size:11px}.card .v{font-size:14px}
.toolbar{display:flex;gap:10px;align-items:center;padding:8px 18px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.toolbar input[type=search]{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:4px;
padding:4px 8px;width:260px}.toolbar button{background:var(--panel);color:var(--fg);border:1px solid var(--line);
border-radius:4px;padding:3px 10px;cursor:pointer}.toolbar label{color:var(--dim);cursor:pointer}
main{padding:8px 0}.row{display:grid;grid-template-columns:minmax(380px,1fr) 34% 80px;align-items:center;
padding:2px 18px;cursor:pointer;border-left:3px solid transparent}.row:hover{background:#1c2130}
.row.sel{background:#1f2636;border-left-color:var(--accent)}.name{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.caret{display:inline-block;width:14px;color:var(--dim)}.kind{display:inline-block;min-width:62px;font-size:11px;
text-transform:uppercase;letter-spacing:.04em}.k-tool{color:var(--tool)}.k-llm{color:var(--llm)}.k-span{color:var(--span)}
.k-decision{color:var(--decision)}.k-state{color:var(--state)}.k-observation{color:var(--obs)}.k-error{color:var(--err)}
.k-end{color:var(--dim)}.bad{color:var(--err)}.track{position:relative;height:10px;background:#141823;border-radius:2px;overflow:hidden}
.bar{position:absolute;top:0;height:10px;border-radius:2px;min-width:2px;opacity:.85}
.b-tool{background:var(--tool)}.b-llm{background:var(--llm)}.b-span{background:var(--span)}.b-error{background:var(--err)}
.b-other{background:var(--dim);width:2px}.dur{text-align:right;color:var(--dim)}
.detail{margin:2px 18px 6px;padding:8px 10px;background:var(--panel);border:1px solid var(--line);border-radius:6px;
white-space:pre-wrap;word-break:break-word;max-height:420px;overflow:auto}
.hidden{display:none}footer{color:var(--dim);padding:10px 18px;border-top:1px solid var(--line)}
mark{background:#5c4b00;color:inherit}
"""

JS = r"""
(function(){
const DATA = JSON.parse(document.getElementById('fr-data').textContent);
const tree = DATA.tree, total = Math.max(DATA.duration_ms, 0.001);
const main = document.getElementById('tree');
const rows = [];
let selected = null;
function fmt(ms){ if(ms===null||ms===undefined) return ''; return ms>=1000 ? (ms/1000).toFixed(2)+'s' : ms.toFixed(1)+'ms'; }
function el(tag, cls, text){ const e=document.createElement(tag); if(cls) e.className=cls; if(text!==undefined) e.textContent=text; return e; }
function build(node, depth, parentRow){
  const row = el('div','row'); row.dataset.kind = node.kind;
  const name = el('div','name');
  name.style.paddingLeft = (depth*16)+'px';
  const caret = el('span','caret', node.children.length ? '\u25be' : '');
  name.appendChild(caret);
  name.appendChild(el('span','kind k-'+node.kind, node.kind));
  const label = el('span', node.ok===false ? 'bad' : '', ' '+node.label);
  name.appendChild(label);
  row.appendChild(name);
  const track = el('div','track');
  const bar = el('div','bar '+(['tool','llm','span','error'].includes(node.kind)?'b-'+node.kind:'b-other'));
  const left = Math.max(0, Math.min(100, node.offset_ms/total*100));
  bar.style.left = left+'%';
  if(node.duration_ms) bar.style.width = Math.min(100 - left, Math.max(0.3, node.duration_ms/total*100))+'%';
  track.appendChild(bar); row.appendChild(track);
  row.appendChild(el('div','dur', fmt(node.duration_ms)));
  const detail = el('div','detail hidden');
  const info = Object.assign({seq: node.seq, offset_ms: node.offset_ms, duration_ms: node.duration_ms, ok: node.ok}, node.detail);
  detail.textContent = JSON.stringify(info, null, 2);
  main.appendChild(row); main.appendChild(detail);
  const rec = {row, detail, node, kids: [], parent: parentRow, collapsed:false, caret, text:(node.kind+' '+node.label+' '+JSON.stringify(node.detail)).toLowerCase()};
  rows.push(rec);
  if(parentRow) parentRow.kids.push(rec);
  caret.addEventListener('click', ev => { ev.stopPropagation(); toggle(rec, !rec.collapsed); });
  row.addEventListener('click', () => {
    detail.classList.toggle('hidden');
    if(selected) selected.row.classList.remove('sel');
    selected = rec; row.classList.add('sel');
  });
  node.children.forEach(c => build(c, depth+1, rec));
  return rec;
}
function setVisible(rec, vis){ rec.row.classList.toggle('hidden', !vis); if(!vis) rec.detail.classList.add('hidden');
  rec.kids.forEach(k => setVisible(k, vis && !rec.collapsed)); }
function toggle(rec, collapsed){ rec.collapsed = collapsed; if(rec.node.children.length) rec.caret.textContent = collapsed ? '\u25b8' : '\u25be';
  rec.kids.forEach(k => setVisible(k, !collapsed)); applyFilter(); }
tree.children.forEach(c => build(c, 0, null));
const search = document.getElementById('search');
const boxes = Array.from(document.querySelectorAll('input[data-kind]'));
function hiddenByCollapse(rec){ let p = rec.parent; while(p){ if(p.collapsed) return true; p = p.parent; } return false; }
function applyFilter(){
  const q = search.value.trim().toLowerCase();
  const kinds = new Set(boxes.filter(b=>b.checked).map(b=>b.dataset.kind));
  let shown = 0;
  rows.forEach(r => {
    const kindOk = kinds.has(r.node.kind) || !boxes.some(b=>b.dataset.kind===r.node.kind);
    const textOk = !q || r.text.includes(q);
    const vis = kindOk && textOk && !hiddenByCollapse(r);
    r.row.classList.toggle('hidden', !vis);
    if(!vis) r.detail.classList.add('hidden');
    if(vis) shown++;
  });
  document.getElementById('shown').textContent = shown + ' / ' + rows.length + ' nodes';
}
search.addEventListener('input', applyFilter);
boxes.forEach(b => b.addEventListener('change', applyFilter));
document.getElementById('expand').addEventListener('click', () => { rows.forEach(r => { r.collapsed=false; if(r.node.children.length) r.caret.textContent='\u25be'; }); applyFilter(); });
document.getElementById('collapse').addEventListener('click', () => { rows.forEach(r => { if(r.node.children.length){ r.collapsed=true; r.caret.textContent='\u25b8'; } }); applyFilter(); });
applyFilter();
})();
"""

KINDS = ("span", "tool", "llm", "decision", "state", "observation", "error", "end")


def render_html(run: Run, *, title: str | None = None) -> str:
    """Return a complete, self-contained HTML document visualising ``run``."""
    tree = build_tree(run)
    stats = run_stats(run)
    payload = {"run_id": run.run_id, "duration_ms": run.duration_ms, "tree": tree.to_dict()}
    esc = _html.escape
    status = run.status
    title_text = title or f"Flight Recorder — {run.goal or run.run_id}"
    cards = [
        ("duration", f"{run.duration_ms:.1f} ms"),
        ("events", str(len(run.events))),
        ("tool calls", f"{stats['tool_calls']} ({stats['tool_errors']} failed)"),
        ("llm calls", str(sum(m['calls'] for m in stats['llm'].values()))),
        ("tokens", f"{stats['tokens']['in']} in / {stats['tokens']['out']} out"),
        ("errors", str(sum(stats["errors"].values()))),
    ]
    card_html = "".join(f'<div class="card"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div></div>'
                        for k, v in cards)
    boxes = "".join(f'<label><input type="checkbox" data-kind="{k}" checked> {k}</label>' for k in KINDS)
    outcome = json.dumps(to_jsonable(run.outcome), ensure_ascii=False)
    if len(outcome) > 300:
        outcome = outcome[:297] + "..."
    summary = run.end.data.get("summary") if run.end else None
    inputs = json.dumps(to_jsonable(run.inputs), ensure_ascii=False)
    if len(inputs) > 300:
        inputs = inputs[:297] + "..."
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title_text)}</title>
<style>{CSS}</style>
</head>
<body>
<header>
<h1>{esc(run.goal or run.run_id)} <span class="pill {esc(status)}">{esc(status)}</span></h1>
<div class="meta">run <b>{esc(run.run_id)}</b> · agent <b>{esc(run.agent)}</b> · inputs <b>{esc(inputs)}</b></div>
<div class="meta">outcome <b>{esc(outcome)}</b>{(' · ' + esc(str(summary))) if summary else ''}</div>
{'<div class="meta bad">trace is truncated (no run_end)</div>' if run.truncated else ''}
<div class="cards">{card_html}</div>
</header>
<div class="toolbar">
<input id="search" type="search" placeholder="filter: tool name, text, value..." aria-label="filter">
{boxes}
<button id="expand" type="button">expand all</button><button id="collapse" type="button">collapse all</button>
<span id="shown" class="meta"></span>
</div>
<main id="tree"></main>
<footer>Generated by IronTools Agent Flight Recorder · IronTrace v1 · click a row for details, the caret to fold a span</footer>
<script type="application/json" id="fr-data">{_safe_json(payload)}</script>
<script>{JS}</script>
</body>
</html>
"""
