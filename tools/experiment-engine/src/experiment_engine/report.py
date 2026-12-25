"""Leaderboard, text, JSON, Markdown, HTML, SARIF 2.1.0, JUnit XML, and GitHub Job Summary reports."""
from __future__ import annotations

import html
import json
import math
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from . import __version__, stats
from .engine import clean_json
from .selection import _fmt

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
INFO_URI = "https://github.com/RealDealCPA-VR/IronTools"
FORMATS = ("text", "json", "md", "sarif", "junit", "github-summary")
_XML_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")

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


# --------------------------------------------------------------------------- CI formats (text, JSON, SARIF, JUnit, GitHub Summary)


def _xml_safe(text: str) -> str:
    return _XML_BAD_CHARS.sub("", text)


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in text)[:60] or "experiment"


def _sarif_uri(raw: str | None, fallback: str = "experiment.json") -> str:
    if not raw:
        return fallback
    candidate = raw.strip().replace("\\", "/")
    candidate = re.sub(r"^[A-Za-z]:/+", "", candidate)
    while candidate.startswith("./"):
        candidate = candidate[2:]
    candidate = candidate.lstrip("/")
    if not candidate or candidate in (".", ".."):
        return fallback
    return urllib.parse.quote(candidate, safe="/-._~") or fallback


def _sarif_doc(rules: list[dict[str, Any]], results: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "irontools-experiment-engine",
                        "version": __version__,
                        "informationUri": INFO_URI,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


def _status_icon(status: str) -> str:
    if status == "WINNER":
        return "✅"
    if status == "tied":
        return "🟡"
    if status == "gated out":
        return "❌"
    if status.startswith("eliminated"):
        return "⏭️"
    return "✔️"


def render_text(results: dict[str, Any]) -> str:
    rows = leaderboard(results)
    width = max([len(r["candidate"]) for r in rows] + [9])
    lines = [
        f"{'#':>2}  {'candidate':<{width}}  {'status':<22}{'correct':>8}  {'wall Σ':>10}  {'relative':>8}  {'peak mem':>10}"
    ]
    for r in rows:
        rel = f"{r['relative_speed']:.2f}x" if r["relative_speed"] is not None else "—"
        wall = _fmt(r["wall_time_total"], "wall_time") if r["wall_time_total"] is not None else "—"
        mem = _fmt(r["peak_memory"], "peak_memory") if r["peak_memory"] is not None else "—"
        lines.append(
            f"{r['rank']:>2}  {r['candidate']:<{width}}  {r['status']:<22}{r['correctness']:>8.1%}  "
            f"{wall:>10}  {rel:>8}  {mem:>10}"
        )
    lines.append("")
    lines.append(results["decision"]["justification"])
    return "\n".join(lines).rstrip() + "\n"


def render_json(results: dict[str, Any]) -> str:
    return json.dumps(clean_json(results), indent=2, default=repr) + "\n"


def render_sarif(results: dict[str, Any], *, artifact_uri: str | None = None) -> str:
    exp = results.get("experiment", {})
    exp_name = str(exp.get("name", "experiment"))
    d = results.get("decision", {})
    uri = _sarif_uri(artifact_uri, fallback=f"experiments/{_slug(exp_name)}.json")
    rules_by_id: dict[str, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []

    def ensure_rule(rule_id: str, short_desc: str, default_level: str) -> None:
        if rule_id not in rules_by_id:
            rules_by_id[rule_id] = {
                "id": rule_id,
                "shortDescription": {"text": short_desc},
                "defaultConfiguration": {"level": default_level},
            }

    location = [{"physicalLocation": {"artifactLocation": {"uri": uri}}}]

    if not results.get("input_integrity", True):
        ensure_rule("experiment.input_integrity", "Input integrity mismatch across experiment candidates", "error")
        findings.append({
            "ruleId": "experiment.input_integrity",
            "level": "error",
            "message": {"text": f"Experiment '{exp_name}': input integrity mismatch detected across candidates"},
            "locations": location,
            "properties": {"experiment": exp_name},
        })

    if d.get("status") == "no_eligible":
        ensure_rule("experiment.no_eligible", "No candidate passed the experiment correctness gate", "error")
        findings.append({
            "ruleId": "experiment.no_eligible",
            "level": "error",
            "message": {"text": f"Experiment '{exp_name}': no eligible candidate passed the correctness gate"},
            "locations": location,
            "properties": {"experiment": exp_name, "status": "no_eligible"},
        })

    threshold = exp.get("selection", {}).get("correctness_threshold", 1.0)
    gate_map = d.get("gate", {})
    for name in d.get("ranking", []):
        g = gate_map.get(name)
        if g and not g.get("passed", True):
            ensure_rule("experiment.gate_failed", "Candidate failed experiment correctness gate", "error")
            rate = float(g.get("rate", 0.0))
            findings.append({
                "ruleId": "experiment.gate_failed",
                "level": "error",
                "message": {
                    "text": (
                        f"Candidate '{name}' failed correctness gate: {rate:.1%} < {float(threshold):.1%} "
                        f"({g.get('correct', 0)}/{g.get('trials', 0)} trials correct)"
                    )
                },
                "locations": location,
                "properties": {"experiment": exp_name, "candidate": name, "correctness": round(rate, 4)},
            })

    seen_fail: set[tuple[str, str, str]] = set()
    for rec in results.get("records", []):
        ok = bool(rec.get("ok", True))
        correct = bool(rec.get("correct", True))
        if ok and correct:
            continue
        cand = str(rec.get("candidate", "?"))
        case_id = str(rec.get("case_id", "?"))
        kind = str(rec.get("error_kind") or ("error" if not ok else "incorrect"))
        key = (cand, case_id, kind)
        if key in seen_fail:
            continue
        seen_fail.add(key)
        detail = str(rec.get("error") or rec.get("detail") or kind).strip()
        if not ok:
            rule_id = "experiment.candidate_error"
            ensure_rule(rule_id, "Experiment candidate crashed, timed out, or raised an error", "error")
            level = "error"
            msg = f"Candidate '{cand}' failed on case '{case_id}' ({kind}): {detail[:300]}"
        else:
            rule_id = "experiment.candidate_incorrect"
            ensure_rule(rule_id, "Experiment candidate produced an incorrect output", "error")
            g = gate_map.get(cand)
            level = "warning" if (g and g.get("passed", False)) else "error"
            msg = f"Candidate '{cand}' produced incorrect output on case '{case_id}': {detail[:300]}"
        findings.append({
            "ruleId": rule_id,
            "level": level,
            "message": {"text": msg},
            "locations": location,
            "properties": {"experiment": exp_name, "candidate": cand, "caseId": case_id, "kind": kind},
        })

    doc = _sarif_doc(list(rules_by_id.values()), findings)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def render_junit(results: dict[str, Any]) -> str:
    exp = results.get("experiment", {})
    exp_name = str(exp.get("name", "experiment"))
    exp_slug = _slug(exp_name)
    d = results.get("decision", {})
    summaries = results.get("summaries", {})
    rows = leaderboard(results)
    gate_map = d.get("gate", {})
    threshold = float(exp.get("selection", {}).get("correctness_threshold", 1.0))

    suites = ET.Element("testsuites", {"name": "irontools-experiment-engine"})
    suite = ET.SubElement(suites, "testsuite", {"name": _xml_safe(exp_name)})
    props = ET.SubElement(suite, "properties")
    for k, v in (
        ("status", d.get("status", "unknown")),
        ("winner", d.get("winner") or "none"),
        ("seed", results.get("seed", 0)),
        ("elapsed_s", results.get("elapsed_s", 0)),
    ):
        ET.SubElement(props, "property", {"name": k, "value": _xml_safe(str(v))})

    tests = 0
    failures = 0
    errors = 0

    for row in rows:
        cand = row["candidate"]
        tests += 1
        wall_s = float(row["wall_time_total"] or 0.0)
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": f"experiment.{exp_slug}", "name": _xml_safe(cand), "time": f"{wall_s:.3f}"},
        )
        s = summaries.get(cand, {})
        g = gate_map.get(cand)
        gate_failed = bool(g and not g.get("passed", True))
        err_map = s.get("errors", {}) or {}
        n_err = sum(err_map.values())
        trials = int(s.get("trials", 0))
        correct = int(s.get("correct", 0))
        incorrect_n = max(0, trials - correct - n_err)

        if gate_failed or n_err > 0 or incorrect_n > 0:
            failures += 1
            reasons: list[str] = []
            if gate_failed:
                reasons.append(f"correctness gate failed ({row['correctness']:.1%} < {threshold:.1%})")
            if n_err > 0:
                err_desc = ", ".join(f"{k}={v}" for k, v in sorted(err_map.items()))
                reasons.append(f"runtime errors ({err_desc})")
            if incorrect_n > 0:
                reasons.append(f"{incorrect_n}/{trials} incorrect trials")
            fail_type = "gate_failed" if gate_failed else ("crash" if n_err > 0 else "incorrect")
            cand_details = []
            for rec in results.get("records", []):
                if rec.get("candidate") == cand and not (rec.get("ok") and rec.get("correct")):
                    det = rec.get("error") or rec.get("detail") or rec.get("error_kind") or "failed"
                    cand_details.append(f"case={rec.get('case_id')} trial={rec.get('trial')}: {det}")
                    if len(cand_details) >= 20:
                        break
            ET.SubElement(
                tc,
                "failure",
                {"type": fail_type, "message": _xml_safe("; ".join(reasons)[:500])},
            ).text = _xml_safe("\n".join(cand_details) or "; ".join(reasons))

        rel = f"{row['relative_speed']:.2f}x" if row["relative_speed"] is not None else "n/a"
        ET.SubElement(tc, "system-out").text = _xml_safe(
            f"rank={row['rank']} status={row['status']} correctness={row['correctness']:.1%} "
            f"relative_speed={rel} trials={row['trials']} errors={row['errors']}"
        )

    if tests == 0:
        tests = 1
        tc = ET.SubElement(suite, "testcase", {"classname": f"experiment.{exp_slug}", "name": "verdict", "time": "0.000"})
        if d.get("status") == "no_eligible":
            failures += 1
            ET.SubElement(tc, "failure", {"type": "no_eligible", "message": "No eligible candidate"})

    elapsed = f"{float(results.get('elapsed_s', 0.0)):.3f}"
    for el in (suite, suites):
        el.set("tests", str(tests))
        el.set("failures", str(failures))
        el.set("errors", str(errors))
        el.set("time", elapsed)
    ET.indent(suites)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"


def render_github_summary(results: dict[str, Any]) -> str:
    exp = results["experiment"]
    d = results["decision"]
    status = d["status"]
    icon = {"winner": "✅", "tie": "🟡", "no_eligible": "❌"}.get(status, "❔")
    verdict = {
        "winner": f"Winner: **`{d['winner']}`**",
        "tie": "Statistical tie: " + ", ".join(f"**`{t}`**" for t in d["tied"]),
        "no_eligible": "**No eligible candidate** (all failed correctness gate)",
    }[status]
    lines = [
        f"## {icon} Experiment: {exp['name']}",
        "",
        f"{verdict} · {len(results.get('cases', []))} cases · {exp['trials']} trials · {results.get('elapsed_s', 0):.1f}s",
        "",
        "| # | Candidate | Status | Correct | Wall time | Relative | Peak mem | Errors |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in leaderboard(results):
        rel = f"{r['relative_speed']:.2f}x" if r["relative_speed"] is not None else "—"
        st = f"{_status_icon(r['status'])} {r['status']}"
        lines.append(
            f"| {r['rank']} | `{r['candidate']}` | {st} | {r['correctness']:.1%} | "
            f"{_fmt_opt(r['wall_time_total'], 'wall_time')} | {rel} | "
            f"{_fmt_opt(r['peak_memory'], 'peak_memory')} | {r['errors']} |"
        )
    lines.append("")
    if d.get("justification"):
        lines += ["### Decision", "", d["justification"].strip(), ""]
    failures = [r for r in results.get("records", []) if not (r.get("ok") and r.get("correct"))]
    if failures:
        seen: set[tuple[str, str]] = set()
        rows_md: list[str] = []
        for r in failures:
            key = (str(r["candidate"]), str(r["case_id"]))
            if key in seen:
                continue
            seen.add(key)
            what = str(r.get("error") or r.get("detail") or "").replace("\n", " ").replace("|", "\\|")[:140]
            rows_md.append(f"| `{r['candidate']}` | `{r['case_id']}` | {r.get('error_kind') or 'incorrect'} | {what} |")
            if len(seen) >= 20:
                break
        lines += [
            "<details>",
            f"<summary>Failed / crashed trials ({len(failures)} total)</summary>",
            "",
            "| Candidate | Case | Kind | Detail |",
            "|---|---|---|---|",
            *rows_md,
            "",
            "</details>",
            "",
        ]
    return "\n".join(lines)


def render(results: dict[str, Any], fmt: str, *, artifact_uri: str | None = None) -> str:
    if fmt == "text":
        return render_text(results)
    if fmt == "json":
        return render_json(results)
    if fmt in ("md", "markdown"):
        return render_markdown(results)
    if fmt == "html":
        return render_html(results)
    if fmt == "sarif":
        return render_sarif(results, artifact_uri=artifact_uri)
    if fmt == "junit":
        return render_junit(results)
    if fmt == "github-summary":
        return render_github_summary(results)
    raise ValueError(f"unknown format {fmt!r}")


def render_gate(
    results: dict[str, Any],
    fmt: str,
    *,
    passed: bool,
    reasons: list[str],
    artifact_uri: str | None = None,
    candidate: str | None = None,
) -> str:
    exp = results.get("experiment", {})
    exp_name = str(exp.get("name", "experiment"))
    exp_slug = _slug(exp_name)
    d = results.get("decision", {})
    if fmt == "json":
        payload = {
            "passed": passed,
            "status": d.get("status"),
            "winner": d.get("winner"),
            "tied": d.get("tied"),
            "reasons": reasons,
            "gate": d.get("gate", {}),
        }
        return json.dumps(clean_json(payload), indent=2, default=repr) + "\n"
    if fmt == "sarif":
        if passed:
            return json.dumps(_sarif_doc([], []), indent=2, ensure_ascii=False) + "\n"
        base_doc = json.loads(render_sarif(results, artifact_uri=artifact_uri))
        run = base_doc["runs"][0]
        existing_results: list[dict[str, Any]] = run["results"]
        if candidate is not None:
            existing_results = [
                r for r in existing_results
                if r.get("properties", {}).get("candidate") in (None, candidate)
            ]
        uri = _sarif_uri(artifact_uri, fallback=f"experiments/{exp_slug}.json")
        policy_results: list[dict[str, Any]] = []
        for reason in reasons or ["experiment gate failed"]:
            props: dict[str, Any] = {"experiment": exp_name}
            if candidate is not None:
                props["candidate"] = candidate
            policy_results.append({
                "ruleId": "experiment.gate_policy",
                "level": "error",
                "message": {"text": f"Experiment '{exp_name}' gate failed: {reason}"},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": uri}}}],
                "properties": props,
            })
        combined_results = policy_results + existing_results
        used_rule_ids = {r["ruleId"] for r in combined_results}
        rules_by_id = {r["id"]: r for r in run["tool"]["driver"]["rules"] if r["id"] in used_rule_ids}
        if "experiment.gate_policy" in used_rule_ids:
            rules_by_id["experiment.gate_policy"] = {
                "id": "experiment.gate_policy",
                "shortDescription": {"text": "Experiment gate policy requirement failed"},
                "defaultConfiguration": {"level": "error"},
            }
        ordered_rules = []
        for r in combined_results:
            rid = r["ruleId"]
            if rid in rules_by_id:
                ordered_rules.append(rules_by_id.pop(rid))
        doc = _sarif_doc(ordered_rules, combined_results)
        return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    if fmt == "junit":
        elapsed = f"{float(results.get('elapsed_s', 0.0)):.3f}"
        if passed:
            suites = ET.Element("testsuites", {"name": "irontools-experiment-engine"})
            suite = ET.SubElement(suites, "testsuite", {"name": _xml_safe(f"{exp_name}-gate")})
            props = ET.SubElement(suite, "properties")
            for k, v in (
                ("gate_passed", "true"),
                ("status", d.get("status", "unknown")),
                ("winner", d.get("winner") or "none"),
                ("seed", results.get("seed", 0)),
                ("elapsed_s", results.get("elapsed_s", 0)),
            ):
                ET.SubElement(props, "property", {"name": k, "value": _xml_safe(str(v))})
            rows = leaderboard(results)
            if candidate is not None:
                rows = [r for r in rows if r["candidate"] == candidate]
            gate_map = d.get("gate", {})
            tests = 0
            skipped = 0
            for row in rows:
                cand = row["candidate"]
                tests += 1
                wall_s = float(row["wall_time_total"] or 0.0)
                tc = ET.SubElement(
                    suite,
                    "testcase",
                    {"classname": f"experiment.gate.{exp_slug}", "name": _xml_safe(cand), "time": f"{wall_s:.3f}"},
                )
                g = gate_map.get(cand)
                if g and not g.get("passed", True):
                    skipped += 1
                    ET.SubElement(tc, "skipped", {"message": "gated out (not required by gate policy)"})
                ET.SubElement(tc, "system-out").text = _xml_safe(
                    f"rank={row['rank']} status={row['status']} correctness={row['correctness']:.1%}"
                )
            tests += 1
            ET.SubElement(suite, "testcase", {"classname": "experiment.gate", "name": "gate-policy", "time": "0.000"})
            for el in (suite, suites):
                el.set("tests", str(tests))
                el.set("failures", "0")
                el.set("errors", "0")
                el.set("skipped", str(skipped))
                el.set("time", elapsed)
            ET.indent(suites)
            return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"
        # Failed gate: always include a failing gate-policy testcase with every policy reason
        base_root = ET.fromstring(render_junit(results))
        suite = base_root.find("testsuite")
        assert suite is not None
        if candidate is not None:
            for tc in list(suite.findall("testcase")):
                if tc.get("name") != candidate:
                    suite.remove(tc)
        policy_reasons = reasons or ["experiment gate failed"]
        policy_tc = ET.SubElement(suite, "testcase", {"classname": "experiment.gate", "name": "gate-policy", "time": "0.000"})
        ET.SubElement(
            policy_tc,
            "failure",
            {"type": "gate_policy", "message": _xml_safe("; ".join(policy_reasons)[:500])},
        ).text = _xml_safe("\n".join(policy_reasons))
        tcs = suite.findall("testcase")
        n_tests = len(tcs)
        n_failures = sum(1 for tc in tcs if tc.find("failure") is not None)
        n_errors = sum(1 for tc in tcs if tc.find("error") is not None)
        for el in (suite, base_root):
            el.set("tests", str(n_tests))
            el.set("failures", str(n_failures))
            el.set("errors", str(n_errors))
        ET.indent(base_root)
        return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(base_root, encoding="unicode") + "\n"
    if fmt == "text":
        base = render_text(results)
        prefix = "GATE: PASS\n" if passed else f"GATE: FAIL ({'; '.join(reasons)})\n"
        return prefix + "\n" + base
    if fmt == "github-summary":
        base = render_github_summary(results)
        banner = "> ✅ **Gate passed**\n\n" if passed else f"> ❌ **Gate failed:** {'; '.join(reasons)}\n\n"
        return banner + base
    return render(results, fmt, artifact_uri=artifact_uri)


# --------------------------------------------------------------------------- Compare / regression-check renderers


def render_compare_text(cmp: dict[str, Any]) -> str:
    lines = [f"comparable cases: {cmp['comparable_cases']}"]
    if cmp["mismatched_inputs"]:
        lines.append(f"WARNING: inputs differ for cases {', '.join(cmp['mismatched_inputs'])} (excluded)")
    for k, (a, b) in cmp["environment_changes"].items():
        lines.append(f"environment: {k}: {a} -> {b}")
    lines.append(
        f"winner: {cmp['winner_old'] or cmp['status_old']} -> {cmp['winner_new'] or cmp['status_new']}"
        + ("  (CHANGED)" if cmp["winner_changed"] else "")
    )
    lines.append(f"\n{'candidate':<22}{'metric':<14}{'new/old':>9}{'p':>9}{'delta':>8}  verdict")
    for r in cmp["rows"]:
        ratio = f"{r['ratio']:.3f}" if isinstance(r.get("ratio"), (int, float)) else "—"
        p = f"{r['p_value']:.3g}" if r.get("p_value") is not None else "—"
        dl = f"{r['delta']:+.2f}" if r.get("delta") is not None else "—"
        lines.append(f"{r['candidate']:<22}{r['metric']:<14}{ratio:>9}{p:>9}{dl:>8}  {r['verdict']}")
    return "\n".join(lines) + "\n"


def render_compare_json(cmp: dict[str, Any]) -> str:
    return json.dumps(clean_json(cmp), indent=2, default=repr) + "\n"


def render_compare_markdown(cmp: dict[str, Any]) -> str:
    n_reg = len(cmp.get("regressions", []))
    n_imp = len(cmp.get("improvements", []))
    lines = [
        "# Experiment Comparison",
        "",
        f"- Comparable cases: **{cmp['comparable_cases']}**",
        f"- Winner: `{cmp['winner_old'] or cmp['status_old']}` → `{cmp['winner_new'] or cmp['status_new']}`"
        + (" **(CHANGED)**" if cmp["winner_changed"] else ""),
        f"- Regressions: **{n_reg}** · Improvements: **{n_imp}**",
        "",
    ]
    if cmp["mismatched_inputs"]:
        lines += [f"> Warning: mismatched inputs excluded: {', '.join(cmp['mismatched_inputs'])}", ""]
    lines += [
        "| Candidate | Metric | New/Old | p-value | Cliff's δ | Verdict |",
        "|---|---|---|---|---|---|",
    ]
    for r in cmp["rows"]:
        ratio = f"{r['ratio']:.3f}" if isinstance(r.get("ratio"), (int, float)) else "—"
        p = f"{r['p_value']:.3g}" if r.get("p_value") is not None else "—"
        dl = f"{r['delta']:+.2f}" if r.get("delta") is not None else "—"
        lines.append(f"| `{r['candidate']}` | `{r['metric']}` | {ratio} | {p} | {dl} | {r['verdict']} |")
    lines.append("")
    return "\n".join(lines)


def render_compare_github_summary(cmp: dict[str, Any]) -> str:
    regs = cmp.get("regressions", [])
    imps = cmp.get("improvements", [])
    icon = "❌" if regs else "✅"
    verdict_icon = {"regression": "❌", "improvement": "✅", "unchanged": "➖"}
    lines = [
        f"## {icon} Experiment Regression Check",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Status | {'❌ Regressions detected' if regs else '✅ No regressions'} |",
        f"| Winner | `{cmp['winner_old'] or cmp['status_old']}` → `{cmp['winner_new'] or cmp['status_new']}`"
        + (" **(CHANGED)**" if cmp["winner_changed"] else "") + " |",
        f"| Comparable cases | {cmp['comparable_cases']} |",
        f"| Regressions / Improvements | {len(regs)} / {len(imps)} |",
        "",
    ]
    if cmp["mismatched_inputs"]:
        lines += [f"- ⚠️ Mismatched inputs excluded: `{', '.join(cmp['mismatched_inputs'])}`", ""]
    lines += [
        "### Metric Comparison",
        "",
        "| Candidate | Metric | New/Old | p-value | Cliff's δ | Verdict |",
        "|---|---|---|---|---|---|",
    ]
    for r in cmp["rows"]:
        ratio = f"{r['ratio']:.3f}" if isinstance(r.get("ratio"), (int, float)) else "—"
        p = f"{r['p_value']:.3g}" if r.get("p_value") is not None else "—"
        dl = f"{r['delta']:+.2f}" if r.get("delta") is not None else "—"
        v_icon = verdict_icon.get(r["verdict"], "➖")
        lines.append(f"| `{r['candidate']}` | `{r['metric']}` | {ratio} | {p} | {dl} | {v_icon} {r['verdict']} |")
    lines.append("")
    return "\n".join(lines)


def render_compare_sarif(cmp: dict[str, Any], *, artifact_uri: str | None = None) -> str:
    uri = _sarif_uri(artifact_uri, fallback="experiment-results.json")
    location = [{"physicalLocation": {"artifactLocation": {"uri": uri}}}]
    rules_by_id: dict[str, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []

    def ensure_rule(rule_id: str, short_desc: str, default_level: str) -> None:
        if rule_id not in rules_by_id:
            rules_by_id[rule_id] = {
                "id": rule_id,
                "shortDescription": {"text": short_desc},
                "defaultConfiguration": {"level": default_level},
            }

    for r in cmp.get("regressions", []):
        metric = str(r["metric"])
        cand = str(r["candidate"])
        rule_id = f"experiment.regression.{_slug(metric)}"
        ensure_rule(rule_id, f"Statistical regression detected in {metric}", "error")
        ratio = f"{r['ratio']:.3f}x" if isinstance(r.get("ratio"), (int, float)) else "n/a"
        parts = [f"Regression for candidate '{cand}' on metric '{metric}': old={r.get('old')}, new={r.get('new')}, ratio={ratio}"]
        if r.get("p_value") is not None:
            parts.append(f"p={r['p_value']:.3g}")
        if r.get("delta") is not None:
            parts.append(f"delta={r['delta']:+.2f}")
        props: dict[str, Any] = {"candidate": cand, "metric": metric, "verdict": "regression"}
        if isinstance(r.get("ratio"), (int, float)) and math.isfinite(r["ratio"]):
            props["ratio"] = round(float(r["ratio"]), 6)
        if isinstance(r.get("p_value"), (int, float)) and math.isfinite(r["p_value"]):
            props["pValue"] = float(r["p_value"])
        if isinstance(r.get("delta"), (int, float)) and math.isfinite(r["delta"]):
            props["cliffsDelta"] = round(float(r["delta"]), 4)
        findings.append({
            "ruleId": rule_id,
            "level": "error",
            "message": {"text": ", ".join(parts)},
            "locations": location,
            "properties": props,
        })

    if cmp.get("mismatched_inputs"):
        rule_id = "experiment.input_mismatch"
        ensure_rule(rule_id, "Benchmark inputs differed between compared runs", "warning")
        findings.append({
            "ruleId": rule_id,
            "level": "warning",
            "message": {"text": f"Mismatched inputs excluded from comparison: {', '.join(cmp['mismatched_inputs'])}"},
            "locations": location,
            "properties": {"mismatchedCount": len(cmp["mismatched_inputs"])},
        })

    doc = _sarif_doc(list(rules_by_id.values()), findings)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def render_compare_junit(cmp: dict[str, Any]) -> str:
    suites = ET.Element("testsuites", {"name": "irontools-experiment-engine"})
    suite = ET.SubElement(suites, "testsuite", {"name": "experiment-regression-check"})
    props = ET.SubElement(suite, "properties")
    for k, v in (
        ("comparable_cases", cmp.get("comparable_cases", 0)),
        ("winner_old", cmp.get("winner_old") or cmp.get("status_old") or "none"),
        ("winner_new", cmp.get("winner_new") or cmp.get("status_new") or "none"),
        ("winner_changed", cmp.get("winner_changed", False)),
    ):
        ET.SubElement(props, "property", {"name": k, "value": _xml_safe(str(v))})

    tests = 0
    failures = 0
    for r in cmp.get("rows", []):
        tests += 1
        cand = str(r["candidate"])
        metric = str(r["metric"])
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": f"experiment.compare.{_slug(cand)}", "name": _xml_safe(metric), "time": "0.000"},
        )
        if r.get("verdict") == "regression":
            failures += 1
            ratio = f"{r['ratio']:.3f}x" if isinstance(r.get("ratio"), (int, float)) else "n/a"
            msg = _xml_safe(f"regression in {cand}.{metric} (new/old={ratio})")
            detail = _xml_safe(
                f"candidate={cand}\nmetric={metric}\nold={r.get('old')}\nnew={r.get('new')}\n"
                f"ratio={ratio}\np_value={r.get('p_value')}\ndelta={r.get('delta')}"
            )
            ET.SubElement(tc, "failure", {"type": "regression", "message": msg}).text = detail

    if tests == 0:
        tests = 1
        ET.SubElement(suite, "testcase", {"classname": "experiment.compare", "name": "comparison", "time": "0.000"})

    for el in (suite, suites):
        el.set("tests", str(tests))
        el.set("failures", str(failures))
        el.set("errors", "0")
        el.set("time", "0.000")
    ET.indent(suites)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"


def render_compare(cmp: dict[str, Any], fmt: str, *, artifact_uri: str | None = None) -> str:
    if fmt == "text":
        return render_compare_text(cmp)
    if fmt == "json":
        return render_compare_json(cmp)
    if fmt in ("md", "markdown"):
        return render_compare_markdown(cmp)
    if fmt == "sarif":
        return render_compare_sarif(cmp, artifact_uri=artifact_uri)
    if fmt == "junit":
        return render_compare_junit(cmp)
    if fmt == "github-summary":
        return render_compare_github_summary(cmp)
    raise ValueError(f"unknown format {fmt!r}")
