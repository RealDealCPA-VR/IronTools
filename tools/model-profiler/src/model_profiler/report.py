"""Markdown and self-contained HTML reports (inline SVG charts, no external assets)."""
from __future__ import annotations

import html
import json
import time
from collections import defaultdict
from typing import Any

from .metrics import ALL, CategoryMetrics, categories_of, models_of
from .routing import RoutingTable
from .store import ItemResult

PALETTE = ["#2563eb", "#ea580c", "#16a34a", "#9333ea", "#dc2626", "#0891b2", "#ca8a04", "#db2777"]


def _md(text: Any) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _fmt_ms(v: float) -> str:
    return f"{v / 1000:.2f} s" if v >= 1000 else f"{v:.0f} ms"


def _acc_cell(m: CategoryMetrics | None) -> str:
    if m is None:
        return "—"
    return f"{m.accuracy:.0%} [{m.acc_low:.0%}–{m.acc_high:.0%}]"


def _failures(results: list[ItemResult], per_model: int = 5) -> dict[str, list[ItemResult]]:
    out: dict[str, list[ItemResult]] = defaultdict(list)
    for r in sorted(results, key=lambda r: (r.model, r.category, r.item_id)):
        if not r.passed and len(out[r.model]) < per_model:
            out[r.model].append(r)
    return out


def build_context(metrics: dict[tuple[str, str], CategoryMetrics], meta: dict[str, Any]) -> dict[str, Any]:
    models = models_of(metrics)
    cats = categories_of(metrics)
    best: dict[str, str] = {}
    for c in cats:
        ms = [metrics[(m, c)] for m in models if (m, c) in metrics]
        if ms:
            best[c] = max(ms, key=lambda x: (x.accuracy, -x.latency_p50_ms)).model
    return {"models": models, "categories": cats, "best": best, "meta": meta}


def render_markdown(metrics: dict[tuple[str, str], CategoryMetrics], results: list[ItemResult], *,
                    meta: dict[str, Any] | None = None, routing: RoutingTable | None = None) -> str:
    meta = meta or {}
    ctx = build_context(metrics, meta)
    models, cats, best = ctx["models"], ctx["categories"], ctx["best"]
    lines = [f"# Model Capability Profile — {meta.get('run_id', 'run')}", ""]
    started = meta.get("started")
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(started)) if started else "n/a"
    env = meta.get("environment", {})
    lines += [f"- **Models:** {', '.join(f'`{m}`' for m in models)}",
              f"- **Categories:** {', '.join(cats)}",
              f"- **Results:** {len(results)} item evaluations; status `{meta.get('status', 'unknown')}`",
              f"- **Started:** {when}; Python {env.get('python', '?')} on {env.get('platform', '?')}", ""]
    lines += ["## Accuracy by category", "", "Accuracy with 95% bootstrap confidence interval; **bold** = best in category.", ""]
    lines.append("| Category | " + " | ".join(f"`{m}`" for m in models) + " |")
    lines.append("|---|" + "---|" * len(models))
    for c in cats + [ALL]:
        row = []
        for m in models:
            cell = _acc_cell(metrics.get((m, c)))
            if c != ALL and best.get(c) == m:
                cell = f"**{cell}**"
            row.append(cell)
        lines.append(f"| {'**overall**' if c == ALL else c} | " + " | ".join(row) + " |")
    lines += ["", "## Speed, reliability and cost", "",
              "| Model | p50 latency | p95 latency | tokens/s | failure rate | mean score | cost / item | cost / correct |",
              "|---|---|---|---|---|---|---|---|"]
    for m in models:
        x = metrics.get((m, ALL))
        if not x:
            continue
        cpc = f"{x.cost_per_correct:.6f}" if x.cost_per_correct is not None else "—"
        lines.append(f"| `{m}` | {_fmt_ms(x.latency_p50_ms)} | {_fmt_ms(x.latency_p95_ms)} | {x.tokens_per_sec:.1f} | "
                     f"{x.failure_rate:.1%} | {x.mean_score:.3f} | {x.cost_per_item:.6f} | {cpc} |")
    if routing is not None:
        w = routing.weights
        lines += ["", "## Routing table", "",
                  f"Weights: quality={w.quality:g}, latency={w.latency:g}, cost={w.cost:g}; "
                  f"min accuracy {routing.min_accuracy:g}. Default model: `{routing.default}`.", "",
                  "| Category | Model | Accuracy | p50 latency | Pareto front | Significant vs runner-up | Why |",
                  "|---|---|---|---|---|---|---|"]
        for c, r in sorted(routing.routes.items()):
            sig = "—" if r.significant is None else ("yes" if r.significant else f"no (p={r.p_value})")
            lines.append(f"| {_md(c)} | `{_md(r.model)}` | {r.accuracy:.0%} | {_fmt_ms(r.latency_p50_ms)} | "
                         f"{_md(', '.join(r.pareto))} | {sig} | {_md(r.reason)} |")
    fails = _failures(results)
    if fails:
        lines += ["", "## Sample failures", ""]
        for m, rs in fails.items():
            lines.append(f"### `{m}`")
            lines.append("")
            for r in rs:
                what = r.error or r.detail or "incorrect"
                lines.append(f"- `{r.item_id}` ({r.category}): {what}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------------------------- SVG charts


def svg_grouped_bars(cats: list[str], models: list[str], metrics: dict[tuple[str, str], CategoryMetrics],
                     width: int = 820, height: int = 320) -> str:
    left, right, top, bottom = 44, 12, 16, 70
    plot_w, plot_h = width - left - right, height - top - bottom
    group_w = plot_w / max(1, len(cats))
    bar_w = max(4.0, (group_w * 0.8) / max(1, len(models)))
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" '
             f'role="img" aria-label="Accuracy by category">']
    for i in range(5):
        v = i / 4
        y = top + plot_h * (1 - v)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" font-size="11" text-anchor="end" fill="#6b7280">{v:.0%}</text>')
    for gi, c in enumerate(cats):
        gx = left + gi * group_w + group_w * 0.1
        for mi, m in enumerate(models):
            x = metrics.get((m, c))
            if x is None:
                continue
            bx = gx + mi * bar_w
            h = plot_h * x.accuracy
            color = PALETTE[mi % len(PALETTE)]
            parts.append(f'<rect x="{bx:.1f}" y="{top + plot_h - h:.1f}" width="{bar_w - 2:.1f}" height="{h:.1f}" '
                         f'fill="{color}"><title>{html.escape(m)} · {html.escape(c)}: {x.accuracy:.0%} '
                         f'(95% CI {x.acc_low:.0%}–{x.acc_high:.0%}, n={x.n})</title></rect>')
            cx = bx + (bar_w - 2) / 2
            y1, y2 = top + plot_h * (1 - x.acc_low), top + plot_h * (1 - x.acc_high)
            parts.append(f'<line x1="{cx:.1f}" y1="{y1:.1f}" x2="{cx:.1f}" y2="{y2:.1f}" stroke="#111827" stroke-width="1"/>')
        lx = left + gi * group_w + group_w / 2
        parts.append(f'<text x="{lx:.1f}" y="{top + plot_h + 16}" font-size="11" text-anchor="middle" '
                     f'fill="#374151">{html.escape(c)}</text>')
    ly = height - 22
    for mi, m in enumerate(models):
        lx = left + mi * 180
        parts.append(f'<rect x="{lx}" y="{ly}" width="12" height="12" fill="{PALETTE[mi % len(PALETTE)]}"/>')
        parts.append(f'<text x="{lx + 16}" y="{ly + 10}" font-size="11" fill="#374151">{html.escape(m)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_hbars(labels: list[str], values: list[float], *, unit: str = "ms", width: int = 820,
              title: str = "") -> str:
    row_h = 26
    left, right, top = 190, 80, 8
    height = top * 2 + row_h * max(1, len(labels))
    vmax = max(values, default=0.0) or 1.0
    plot_w = width - left - right
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="{html.escape(title)}">']
    for i, (lab, v) in enumerate(zip(labels, values)):
        y = top + i * row_h
        w = plot_w * max(0.0, v) / vmax
        parts.append(f'<text x="{left - 8}" y="{y + 16}" font-size="12" text-anchor="end" fill="#374151">{html.escape(lab)}</text>')
        parts.append(f'<rect x="{left}" y="{y + 4}" width="{w:.1f}" height="{row_h - 8}" fill="{PALETTE[i % len(PALETTE)]}" rx="2"/>')
        val = _fmt_ms(v) if unit == "ms" else f"{v:.1f} {unit}"
        parts.append(f'<text x="{left + w + 6:.1f}" y="{y + 16}" font-size="12" fill="#111827">{val}</text>')
    parts.append("</svg>")
    return "".join(parts)


_CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f9fafb;color:#111827}
main{max-width:960px;margin:0 auto;padding:24px}
h1{font-size:24px;margin:0 0 4px} h2{font-size:18px;margin:28px 0 8px}
.meta{color:#6b7280;font-size:13px} .card{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:16px;margin:12px 0}
table{border-collapse:collapse;width:100%;font-size:13px} th,td{border-bottom:1px solid #e5e7eb;padding:6px 8px;text-align:left}
th{background:#f3f4f6} td.best{font-weight:700;background:#ecfdf5} code{font-family:ui-monospace,Consolas,monospace;font-size:12px}
.muted{color:#6b7280}
"""


def render_html(metrics: dict[tuple[str, str], CategoryMetrics], results: list[ItemResult], *,
                meta: dict[str, Any] | None = None, routing: RoutingTable | None = None) -> str:
    meta = meta or {}
    ctx = build_context(metrics, meta)
    models, cats, best = ctx["models"], ctx["categories"], ctx["best"]
    e = html.escape
    out = ["<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">",
           f"<title>Model Capability Profile — {e(str(meta.get('run_id', 'run')))}</title>",
           f"<style>{_CSS}</style></head><body><main>",
           f"<h1>Model Capability Profile</h1><div class=\"meta\">Run <code>{e(str(meta.get('run_id', 'run')))}</code> · "
           f"{len(models)} models · {len(cats)} categories · {len(results)} evaluations · status "
           f"{e(str(meta.get('status', 'unknown')))}</div>"]
    out.append("<h2>Accuracy by category</h2><div class=\"card\">")
    out.append(svg_grouped_bars(cats, models, metrics))
    out.append("<p class=\"muted\">Bars show accuracy; whiskers show the 95% bootstrap confidence interval.</p></div>")
    out.append("<div class=\"card\"><table><tr><th>Category</th>" + "".join(f"<th><code>{e(m)}</code></th>" for m in models) + "</tr>")
    for c in cats + [ALL]:
        out.append(f"<tr><td>{'<b>overall</b>' if c == ALL else e(c)}</td>")
        for m in models:
            cls = ' class="best"' if c != ALL and best.get(c) == m else ""
            out.append(f"<td{cls}>{e(_acc_cell(metrics.get((m, c))))}</td>")
        out.append("</tr>")
    out.append("</table></div>")
    overall = [metrics[(m, ALL)] for m in models if (m, ALL) in metrics]
    out.append("<h2>Latency (p50)</h2><div class=\"card\">")
    out.append(svg_hbars([x.model for x in overall], [x.latency_p50_ms for x in overall], title="p50 latency"))
    out.append("</div><div class=\"card\"><table><tr><th>Model</th><th>p50</th><th>p95</th><th>tokens/s</th>"
               "<th>failure rate</th><th>mean score</th><th>cost / item</th></tr>")
    for x in overall:
        out.append(f"<tr><td><code>{e(x.model)}</code></td><td>{_fmt_ms(x.latency_p50_ms)}</td><td>{_fmt_ms(x.latency_p95_ms)}</td>"
                   f"<td>{x.tokens_per_sec:.1f}</td><td>{x.failure_rate:.1%}</td><td>{x.mean_score:.3f}</td>"
                   f"<td>{x.cost_per_item:.6f}</td></tr>")
    out.append("</table></div>")
    if routing is not None:
        w = routing.weights
        out.append(f"<h2>Routing table</h2><div class=\"card\"><p class=\"muted\">Weights quality={w.quality:g}, "
                   f"latency={w.latency:g}, cost={w.cost:g}; min accuracy {routing.min_accuracy:g}; default "
                   f"<code>{e(str(routing.default))}</code></p><table><tr><th>Category</th><th>Model</th><th>Accuracy</th>"
                   "<th>p50</th><th>Pareto front</th><th>Why</th></tr>")
        for c, r in sorted(routing.routes.items()):
            out.append(f"<tr><td>{e(c)}</td><td><code>{e(r.model)}</code></td><td>{r.accuracy:.0%}</td>"
                       f"<td>{_fmt_ms(r.latency_p50_ms)}</td><td>{e(', '.join(r.pareto))}</td><td>{e(r.reason)}</td></tr>")
        out.append("</table></div>")
    fails = _failures(results)
    if fails:
        out.append("<h2>Sample failures</h2><div class=\"card\"><table><tr><th>Model</th><th>Item</th><th>Category</th><th>Detail</th></tr>")
        for m, rs in fails.items():
            for r in rs:
                out.append(f"<tr><td><code>{e(m)}</code></td><td><code>{e(r.item_id)}</code></td><td>{e(r.category)}</td>"
                           f"<td>{e(r.error or r.detail or 'incorrect')}</td></tr>")
        out.append("</table></div>")
    out.append("<p class=\"muted\">Generated by irontools-model-profiler.</p></main></body></html>")
    return "".join(out)


def render_json(metrics: dict[tuple[str, str], CategoryMetrics], *, meta: dict[str, Any] | None = None,
                routing: RoutingTable | None = None) -> str:
    data: dict[str, Any] = {"meta": meta or {}, "metrics": [m.to_dict() for m in metrics.values()]}
    if routing is not None:
        data["routing"] = routing.to_dict()
    return json.dumps(data, indent=2)
