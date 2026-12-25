"""Leaderboard, Markdown and self-contained HTML reports (inline SVG, no external assets)."""
from __future__ import annotations

import html
import math
import time
from typing import Any

from . import stats
from .selection import _fmt

PALETTE = ["#2563eb", "#ea580c", "#16a34a", "#9333ea", "#dc2626", "#0891b2", "#ca8a04", "#db2777"]


def _metric_value(summary: dict[str, Any], metric: str) -> float | None:
    m = summary.get("metrics", {}).get(metric)
    if not m or not m.get("per_case_median"):
        return None
    vals = list(m["per_case_median"].values())
    return max(vals) if metric == "peak_memory" else sum(vals)


def leaderboard(results: dict[str, Any]) -> list[dict[str, Any]]:
    """Ranked rows: status, correctness and the headline metrics of each candidate."""
    d = results["decision"]
    summaries = results["summaries"]
    eliminated = {}
    for entry in results.get("tournament") or []:
        for name in entry.get("eliminated", []):
            eliminated[name] = entry["round"]
    rows = []
    for rank, name in enumerate(d["ranking"], 1):
        s = summaries.get(name, {})
        gate = d["gate"].get(name)
        if name in eliminated:
            status = f"eliminated (round {eliminated[name] + 1})"
        elif d["status"] == "winner" and name == d["winner"]:
            status = "WINNER"
        elif d["status"] == "tie" and name in d["tied"]:
            status = "tied"
        elif gate and not gate["passed"]:
            status = "gated out"
        else:
            status = "eligible"
        norm = s.get("metrics", {}).get("wall_time", {}).get("normalized", {})
        rows.append({
            "rank": rank, "candidate": name, "status": status,
            "correctness": gate["rate"] if gate else (s.get("correct", 0) / s["trials"] if s.get("trials") else 0.0),
            "wall_time_total": _metric_value(s, "wall_time"), "relative_speed": norm.get("median"),
            "cpu_time_total": _metric_value(s, "cpu_time"), "peak_memory": _metric_value(s, "peak_memory"),
            "output_size": _metric_value(s, "output_size"), "trials": s.get("trials", 0),
            "errors": sum(s.get("errors", {}).values()),
        })
    return rows


def _fmt_opt(v: float | None, metric: str) -> str:
    return "—" if v is None else _fmt(v, metric)


def render_markdown(results: dict[str, Any]) -> str:
    exp = results["experiment"]
    d = results["decision"]
    fp = results.get("fingerprint", {})
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(results.get("started", 0)))
    head = {"winner": f"**Winner: `{d['winner']}`**", "tie": f"**Statistical tie:** {', '.join(f'`{t}`' for t in d['tied'])}",
            "no_eligible": "**No eligible candidate** (all failed the correctness gate)"}[d["status"]]
    lines = [f"# Experiment: {exp['name']}", ""]
    if exp.get("description"):
        lines += [exp["description"], ""]
    lines += [head, "", "## Why", ""]
    for ln in d["justification"].splitlines():
        if ln.startswith("  "):
            lines.append("- " + ln.strip())
        else:
            if lines[-1] != "":
                lines.append("")
            lines += [ln, ""]
    lines.append("")
    lines += ["## Leaderboard", "",
              "| # | Candidate | Status | Correct | Wall time (Σ case medians) | Relative speed | CPU time | Peak memory | Output | Errors |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in leaderboard(results):
        rel = f"{r['relative_speed']:.2f}x" if r["relative_speed"] is not None else "—"
        lines.append(f"| {r['rank']} | `{r['candidate']}` | {r['status']} | {r['correctness']:.1%} | "
                     f"{_fmt_opt(r['wall_time_total'], 'wall_time')} | {rel} | {_fmt_opt(r['cpu_time_total'], 'cpu_time')} | "
                     f"{_fmt_opt(r['peak_memory'], 'peak_memory')} | {_fmt_opt(r['output_size'], 'output_size')} | {r['errors']} |")
    lines += ["", "Relative speed is the median per-trial wall time divided by the per-case median of the field "
              "(1.00x = typical, lower is faster).", ""]
    sel = exp["selection"]
    objs = ", ".join(f"{o['metric']} ({o['goal']}{', w=' + format(o['weight'], 'g') if sel['mode'] == 'weighted' else ''})"
                     for o in sel["objectives"])
    lines += ["## Selection rules", "",
              f"- Correctness gate: ≥ {sel['correctness_threshold']:.0%} of trials correct",
              f"- Mode: {sel['mode']}; objectives: {objs}",
              f"- Significance: Mann-Whitney U at α = {sel['alpha']:g} and |Cliff's δ| ≥ {sel['min_effect']:g}",
              f"- Pareto front: {', '.join(d['pareto']) or '—'}", ""]
    if results.get("tournament"):
        lines += ["## Tournament (successive halving)", ""]
        for e in results["tournament"]:
            if e.get("summary"):
                lines.append(f"- Ran {e['trials_run']} trials instead of {e['trials_full_grid']} "
                             f"({e['saved_fraction']:.0%} saved)")
            else:
                dropped = f"; eliminated {', '.join(e['eliminated'])}" if e["eliminated"] else ""
                lines.append(f"- Round {e['round'] + 1}: {len(e['candidates'])} candidates x {e['trials']} trials{dropped}")
        lines.append("")
    failures = [r for r in results["records"] if not (r["ok"] and r["correct"])]
    if failures:
        lines += ["## Failures", "", "| Candidate | Case | Trial | Kind | Detail |", "|---|---|---|---|---|"]
        seen: set[tuple[str, str]] = set()
        for r in failures:
            key = (r["candidate"], r["case_id"])
            if key in seen:
                continue
            seen.add(key)
            what = (r["error"] or r["detail"] or "").replace("\n", " ").replace("|", "\\|")[:160]
            lines.append(f"| `{r['candidate']}` | `{r['case_id']}` | {r['trial']} | {r['error_kind'] or 'incorrect'} | {what} |")
            if len(seen) >= 25:
                lines.append("| … | | | | |")
                break
        lines.append("")
    lines += ["## Reproducibility", "",
              f"- Run: {when}, {results.get('elapsed_s', 0):.1f}s, seed {results.get('seed')}, "
              f"{len(results.get('cases', []))} cases, {exp['trials']} trials, warmup {exp['warmup']}",
              f"- Executor: {results['executor']['mode']} x {results['executor']['workers']} workers "
              f"(restarts {results['executor']['restarts']}, crashes {results['executor']['crashes']})",
              f"- Environment: Python {fp.get('python')} ({fp.get('implementation')}) on {fp.get('platform')}, "
              f"{fp.get('cpu_count')} CPUs, host {fp.get('host_id')}",
              f"- Input integrity: {'all candidates received identical inputs' if results.get('input_integrity') else 'MISMATCH DETECTED'}",
              ""]
    lines += ["| Case | Input SHA-256 (16) |", "|---|---|"]
    for c in results.get("cases", [])[:50]:
        lines.append(f"| `{c['id']}` | `{c['input_hash']}` |")
    return "\n".join(lines).rstrip() + "\n"


# --------------------------------------------------------------------------- SVG


def svg_boxplot(groups: list[tuple[str, list[float]]], *, title: str, width: int = 820) -> str:
    """Horizontal box plots (Tukey whiskers) for each named sample; log x-axis if the range is wide."""
    groups = [(n, [v for v in xs if v is not None and math.isfinite(v)]) for n, xs in groups]
    groups = [(n, xs) for n, xs in groups if xs]
    row_h, left, right, top, bottom = 30, 200, 30, 10, 34
    height = top + bottom + row_h * max(1, len(groups))
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="{html.escape(title)}">']
    if not groups:
        parts.append('<text x="10" y="20" font-size="12">no data</text></svg>')
        return "".join(parts)
    lo = min(min(xs) for _, xs in groups)
    hi = max(max(xs) for _, xs in groups)
    if hi <= lo:
        hi = lo * 1.1 + 1e-9 if lo > 0 else lo + 1.0
    use_log = lo > 0 and hi / lo > 20
    plot_w = width - left - right

    def x(v: float) -> float:
        if use_log:
            return left + plot_w * (math.log(v) - math.log(lo)) / (math.log(hi) - math.log(lo))
        return left + plot_w * (v - lo) / (hi - lo)

    ticks = []
    if use_log:
        e = math.floor(math.log10(lo))
        while 10 ** e <= hi * 1.0001:
            if 10 ** e >= lo:
                ticks.append(10 ** e)
            e += 1
    else:
        ticks = [lo + (hi - lo) * i / 4 for i in range(5)]
    base_y = top + row_h * len(groups)
    for t in ticks:
        tx = x(t)
        parts.append(f'<line x1="{tx:.1f}" y1="{top}" x2="{tx:.1f}" y2="{base_y}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{tx:.1f}" y="{base_y + 14}" font-size="10" text-anchor="middle" fill="#6b7280">{t:.3g}</text>')
    if lo <= 1 <= hi:
        parts.append(f'<line x1="{x(1):.1f}" y1="{top}" x2="{x(1):.1f}" y2="{base_y}" stroke="#9ca3af" stroke-dasharray="4 3"/>')
    parts.append(f'<text x="{left + plot_w / 2:.0f}" y="{height - 4}" font-size="11" text-anchor="middle" fill="#374151">'
                 f'{html.escape(title)}{" (log scale)" if use_log else ""}</text>')
    for i, (name, xs) in enumerate(groups):
        y = top + i * row_h
        cy = y + row_h / 2
        q1, med, q3 = stats.quantile(xs, 0.25), stats.median(xs), stats.quantile(xs, 0.75)
        fence_lo, fence_hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        inside = [v for v in xs if fence_lo <= v <= fence_hi] or xs
        wlo, whi = min(inside), max(inside)
        color = PALETTE[i % len(PALETTE)]
        parts.append(f'<text x="{left - 8}" y="{cy + 4:.1f}" font-size="12" text-anchor="end" fill="#111827">{html.escape(name)}</text>')
        parts.append(f'<line x1="{x(wlo):.1f}" y1="{cy:.1f}" x2="{x(whi):.1f}" y2="{cy:.1f}" stroke="{color}"/>')
        for wv in (wlo, whi):
            parts.append(f'<line x1="{x(wv):.1f}" y1="{cy - 6:.1f}" x2="{x(wv):.1f}" y2="{cy + 6:.1f}" stroke="{color}"/>')
        bx, bw = x(q1), max(1.0, x(q3) - x(q1))
        parts.append(f'<rect x="{bx:.1f}" y="{y + 6}" width="{bw:.1f}" height="{row_h - 12}" fill="{color}" fill-opacity="0.25" '
                     f'stroke="{color}"><title>{html.escape(name)}: median {med:.3g}, IQR {q1:.3g}–{q3:.3g}, n={len(xs)}</title></rect>')
        parts.append(f'<line x1="{x(med):.1f}" y1="{y + 5}" x2="{x(med):.1f}" y2="{y + row_h - 5}" stroke="{color}" stroke-width="2.5"/>')
        for v in xs:
            if v < fence_lo or v > fence_hi:
                parts.append(f'<circle cx="{x(v):.1f}" cy="{cy:.1f}" r="2.5" fill="none" stroke="{color}"/>')
    parts.append("</svg>")
    return "".join(parts)


def svg_bars(rows: list[tuple[str, float]], *, title: str, width: int = 820, pct: bool = True) -> str:
    row_h, left, right, top = 26, 200, 70, 8
    height = top * 2 + row_h * max(1, len(rows))
    vmax = max([v for _, v in rows] + [1.0 if pct else 0.0]) or 1.0
    plot_w = width - left - right
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" role="img" '
             f'aria-label="{html.escape(title)}">']
    for i, (name, v) in enumerate(rows):
        y = top + i * row_h
        w = plot_w * max(0.0, v) / vmax
        color = "#16a34a" if (not pct or v >= 0.999) else ("#ca8a04" if v >= 0.5 else "#dc2626")
        parts.append(f'<text x="{left - 8}" y="{y + 16}" font-size="12" text-anchor="end" fill="#111827">{html.escape(name)}</text>')
        parts.append(f'<rect x="{left}" y="{y + 4}" width="{w:.1f}" height="{row_h - 8}" fill="{color}" rx="2"/>')
        parts.append(f'<text x="{left + w + 6:.1f}" y="{y + 16}" font-size="12">{(f"{v:.1%}" if pct else f"{v:.3g}")}</text>')
    parts.append("</svg>")
    return "".join(parts)


_CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f9fafb;color:#111827}
main{max-width:980px;margin:0 auto;padding:24px} h1{font-size:24px;margin:0 0 6px} h2{font-size:18px;margin:26px 0 8px}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:16px;margin:12px 0}
.verdict{font-size:18px;font-weight:600;padding:12px 16px;border-radius:8px;margin:12px 0}
.winner{background:#ecfdf5;border:1px solid #86efac}.tie{background:#fffbeb;border:1px solid #fcd34d}
.no_eligible{background:#fef2f2;border:1px solid #fca5a5}
table{border-collapse:collapse;width:100%;font-size:13px} th,td{border-bottom:1px solid #e5e7eb;padding:6px 8px;text-align:left}
th{background:#f3f4f6} code{font-family:ui-monospace,Consolas,monospace;font-size:12px}
pre{white-space:pre-wrap;font-family:inherit;font-size:14px;line-height:1.5;margin:0} .muted{color:#6b7280;font-size:13px}
"""


def render_html(results: dict[str, Any]) -> str:
    e = html.escape
    exp = results["experiment"]
    d = results["decision"]
    fp = results.get("fingerprint", {})
    verdict = {"winner": f"Winner: {d['winner']}", "tie": f"Statistical tie: {', '.join(d['tied'])}",
               "no_eligible": "No eligible candidate"}[d["status"]]
    out = ["<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">",
           f"<title>Experiment {e(exp['name'])}</title><style>{_CSS}</style></head><body><main>",
           f"<h1>Experiment: {e(exp['name'])}</h1>",
           f"<div class=\"muted\">{e(exp.get('description', ''))}</div>",
           f"<div class=\"verdict {e(d['status'])}\">{e(verdict)}</div>",
           f"<div class=\"card\"><pre>{e(d['justification'])}</pre></div>",
           "<h2>Leaderboard</h2><div class=\"card\"><table><tr><th>#</th><th>Candidate</th><th>Status</th><th>Correct</th>"
           "<th>Wall time Σ</th><th>Relative</th><th>CPU Σ</th><th>Peak memory</th><th>Errors</th></tr>"]
    for r in leaderboard(results):
        rel = f"{r['relative_speed']:.2f}x" if r["relative_speed"] is not None else "—"
        out.append(f"<tr><td>{r['rank']}</td><td><code>{e(r['candidate'])}</code></td><td>{e(r['status'])}</td>"
                   f"<td>{r['correctness']:.1%}</td><td>{_fmt_opt(r['wall_time_total'], 'wall_time')}</td><td>{rel}</td>"
                   f"<td>{_fmt_opt(r['cpu_time_total'], 'cpu_time')}</td><td>{_fmt_opt(r['peak_memory'], 'peak_memory')}</td>"
                   f"<td>{r['errors']}</td></tr>")
    out.append("</table></div>")
    names = d["ranking"]
    out.append("<h2>Correctness</h2><div class=\"card\">")
    out.append(svg_bars([(n, d["gate"][n]["rate"]) for n in names if n in d["gate"]], title="correct trials"))
    out.append("</div>")
    objective_metrics = [o["metric"] for o in exp["selection"]["objectives"] if o["metric"] != "correctness"]
    for m in dict.fromkeys(objective_metrics + ["wall_time"]):
        groups = [(n, results["summaries"].get(n, {}).get("metrics", {}).get(m, {}).get("normalized_samples", []))
                  for n in names]
        if not any(xs for _, xs in groups):
            continue
        out.append(f"<h2>{e(m)} (relative to per-case median)</h2><div class=\"card\">")
        out.append(svg_boxplot(groups, title=f"{m} / per-case median of the field"))
        out.append("<p class=\"muted\">Box = interquartile range, thick line = median, whiskers = 1.5 IQR, "
                   "circles = outliers; dashed line = 1.0 (typical).</p></div>")
    out.append("<h2>Reproducibility</h2><div class=\"card\"><table>")
    rows = [("seed", results.get("seed")), ("cases", len(results.get("cases", []))), ("trials", exp["trials"]),
            ("warmup", exp["warmup"]), ("executor", f"{results['executor']['mode']} x {results['executor']['workers']}"),
            ("python", f"{fp.get('python')} {fp.get('implementation')}"), ("platform", fp.get("platform")),
            ("cpus", fp.get("cpu_count")), ("input integrity", "identical inputs verified" if results.get("input_integrity") else "MISMATCH"),
            ("elapsed", f"{results.get('elapsed_s', 0):.1f}s")]
    for k, v in rows:
        out.append(f"<tr><th>{e(str(k))}</th><td>{e(str(v))}</td></tr>")
    out.append("</table></div><p class=\"muted\">Generated by irontools-experiment-engine.</p></main></body></html>")
    return "".join(out)
