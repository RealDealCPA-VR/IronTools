"""Markdown incident report."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from .models import Cluster, severity_rank
from .remediation import CLASS_BY_ID, build_runbook
from .rules import RuleSet
from .store import Store, sparkline


def fmt_ts(ts: float | None) -> str:
    if ts is None:
        return "—"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _cell(text: str, limit: int = 70, table: bool = True) -> str:
    t = " ".join(str(text).split())
    if len(t) > limit:
        t = t[: limit - 1] + "…"
    return t.replace("|", "\\|") if table else t


def rule_coverage(rules: RuleSet, clusters: list[Cluster]) -> dict[str, Any]:
    """Which rules match which clusters (by their first example), weighted by occurrence count."""
    per_rule: Counter[str] = Counter()
    per_rule_clusters: Counter[str] = Counter()
    top_sev: dict[str, str] = {}
    uncovered = []
    for c in clusters:
        if not c.examples:
            continue
        matches = rules.match(c.examples[0])
        if not matches:
            uncovered.append(c)
            continue
        top_sev[c.fingerprint] = matches[0].rule.severity
        for m in matches:
            per_rule[m.rule.id] += c.count
            per_rule_clusters[m.rule.id] += 1
    return {"per_rule": per_rule, "per_rule_clusters": per_rule_clusters, "uncovered": uncovered,
            "top_severity": top_sev}


def render_report(store: Store, rules: RuleSet | None = None, top: int = 10, title: str = "Incident report",
                  now: float | None = None, bucket_seconds: int = 86400) -> str:
    if top < 0:
        raise ValueError("top must be >= 0")
    stats = store.stats()
    clusters = store.clusters(sort="count", examples=3)
    generated = now if now is not None else datetime.now(tz=timezone.utc).timestamp()
    lines = [f"# {title}", "", f"_Generated {fmt_ts(generated)} UTC by Exception Engine._", ""]

    # ---- summary ------------------------------------------------------------------------
    overall = store.trend(None, bucket_seconds)
    lines += ["## Summary", "",
              f"- **{stats['occurrences']}** failure occurrences in **{stats['clusters']}** failure groups",
              f"- Window: {fmt_ts(stats['first_seen'])} → {fmt_ts(stats['last_seen'])} UTC",
              f"- Overall trend: {overall['direction']} `{sparkline(overall['series'])}`"]
    if stats["by_source"]:
        lines.append("- Sources: " + ", ".join(f"`{s}` ({n})" for s, n in stats["by_source"][:8]))
    if stats["by_type"]:
        lines.append("- Top types: " + ", ".join(f"`{t}` ({n})" for t, n in stats["by_type"][:6]))
    lines.append("")
    if not clusters:
        lines += ["No failures recorded.", ""]
        return "\n".join(lines)

    coverage = rule_coverage(rules, clusters) if rules is not None else None

    # ---- clusters -----------------------------------------------------------------------
    lines += ["## Top failure groups", "",
              "| # | fingerprint | type | message template | count | first seen | last seen | trend | class |"
              + (" severity |" if coverage else ""),
              "|---|---|---|---|---|---|---|---|---|" + ("---|" if coverage else "")]
    for i, c in enumerate(clusters[:top], 1):
        tr = store.trend(c.fingerprint, bucket_seconds)
        row = (f"| {i} | `{c.fingerprint[:10]}` | `{_cell(c.short_type, 30)}` | {_cell(c.template)} | {c.count} | "
               f"{fmt_ts(c.first_seen)} | {fmt_ts(c.last_seen)} | `{sparkline(tr['series'][-14:])}` {tr['direction']} | "
               f"{c.remediation or '—'} |")
        if coverage:
            row += f" {coverage['top_severity'].get(c.fingerprint, '—')} |"
        lines.append(row)
    if len(clusters) > top:
        lines.append(f"\n_…and {len(clusters) - top} more groups._")
    lines.append("")

    # ---- trends ---------------------------------------------------------------------------
    rising = []
    for c in clusters:
        d = store.trend(c.fingerprint, bucket_seconds)["direction"]
        if d in ("rising", "new"):
            rising.append((c, d))
    lines += ["## Trends", ""]
    if rising:
        for c, d in rising[:10]:
            lines.append(f"- **{d}**: `{c.fingerprint[:10]}` {c.short_type} — {_cell(c.template, 90)} ({c.count}×)")
    else:
        lines.append("- No rising or new failure groups.")
    lines.append("")

    # ---- details ----------------------------------------------------------------------------
    lines += ["## Failure group details", ""]
    for c in clusters[: min(top, 5)]:
        ex = c.examples[0] if c.examples else None
        lines += [f"### `{c.fingerprint}` — {c.exc_type}", "",
                  f"- Template: `{_cell(c.template, 200, table=False)}`",
                  f"- Count: {c.count}; sources: {', '.join(c.sources)}",
                  f"- Stack signature: `{_cell(c.stack_signature, 200, table=False)}`"]
        if ex is not None:
            lines.append(f"- Example: `{ex.location}` — {_cell(ex.message, 160, table=False)}")
            if ex.chain:
                lines.append("- Caused by: " + " → ".join(f"`{x.short_type}`" for x in ex.chain))
            if ex.context.get("tool"):
                lines.append(f"- Failing tool: `{ex.context['tool']}`")
            rb = build_runbook(c, class_id=c.remediation if c.remediation in CLASS_BY_ID else None)
            first = next((s for s in rb.steps if s.kind == "diagnose"), None)
            lines.append(f"- Runbook: **{rb.title}** (`{rb.id}`)" + (f"; first step: {first.title}" if first else ""))
        lines.append("")

    # ---- rules ------------------------------------------------------------------------------
    if coverage is not None and rules is not None:
        covered = len(clusters) - len(coverage["uncovered"])
        lines += ["## Rules", "",
                  f"{len(rules)} rules; {covered}/{len(clusters)} failure groups covered.", "",
                  "| rule | severity | groups | occurrences | remediation |", "|---|---|---|---|---|"]
        for r in sorted(rules.rules, key=lambda r: (-coverage["per_rule"].get(r.id, 0), -severity_rank(r.severity))):
            n = coverage["per_rule"].get(r.id, 0)
            if n:
                lines.append(f"| `{r.id}` | {r.severity} | {coverage['per_rule_clusters'][r.id]} | {n} | "
                             f"{r.remediation or '—'} |")
        if coverage["uncovered"]:
            lines += ["", "Uncovered groups (consider `gen-rules`):", ""]
            for c in coverage["uncovered"][:10]:
                lines.append(f"- `{c.fingerprint[:10]}` {c.short_type}: {_cell(c.template, 90)}")
        lines.append("")

    # ---- tests ------------------------------------------------------------------------------
    tests = store.artifacts("test")
    lines += ["## Regression tests", ""]
    if tests:
        latest: dict[str, dict[str, Any]] = {}
        for t in tests:
            latest[t["fingerprint"] or "unknown"] = t
        repro = sum(1 for t in latest.values() if (t["detail"] or {}).get("reproducible"))
        lines.append(f"{len(latest)} groups have generated tests ({repro} real reproductions, "
                     f"{len(latest) - repro} xfail scaffolds).")
        lines.append("")
        for fp, t in sorted(latest.items()):
            d = t["detail"] or {}
            lines.append(f"- `{fp[:10]}` → `{t['path']}` ({d.get('strategy', '?')})")
    else:
        lines.append("No regression tests generated yet (`gen-tests`).")
    lines.append("")

    # ---- remediation classes ------------------------------------------------------------------
    classes: Counter[str] = Counter()
    for c in clusters:
        classes[c.remediation or "unclassified"] += c.count
    lines += ["## Remediation classes", "", "| class | occurrences | runbook |", "|---|---|---|"]
    for cls, n in classes.most_common():
        title = CLASS_BY_ID[cls].title if cls in CLASS_BY_ID else "generic triage"
        lines.append(f"| `{cls}` | {n} | {title} |")
    lines.append("")
    return "\n".join(lines)
