"""Reporting and CI formatters: text, JSON, Markdown, SARIF 2.1.0, JUnit XML, GitHub Job Summary."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import re
from typing import Any
import urllib.parse
import xml.etree.ElementTree as ET

from . import __version__
from .models import Cluster, severity_rank
from .remediation import CLASS_BY_ID, build_runbook
from .rules import CaseResult, RuleSet
from .store import Store, sparkline

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
INFO_URI = "https://github.com/RealDealCPA-VR/IronTools"
FORMATS = ("text", "json", "md", "sarif", "junit", "github-summary")
_XML_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_TREND_ICON = {"rising": "🔴", "new": "🆕", "steady": "🟡", "falling": "🟢", "single": "⚪", "unknown": "❔"}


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


# --------------------------------------------------------------------------------------
# CI/CD format helpers (SARIF 2.1.0, JUnit XML, GitHub Job Summary, text, JSON)
# --------------------------------------------------------------------------------------
def _xml_safe(text: str) -> str:
    return _XML_BAD_CHARS.sub("", text)


def _split_uri_line(raw: str | None) -> tuple[str, int | None]:
    if not raw:
        return "", None
    s = raw.strip()
    if not s or s.startswith("<"):
        return "", None
    line: int | None = None
    # Split trailing :lineno without mis-parsing Windows drive letters like C:\foo.py
    m = re.match(r"^(?P<path>.+):(?P<line>\d+)$", s)
    if m and not re.fullmatch(r"[A-Za-z]", m.group("path")):
        s = m.group("path")
        num = int(m.group("line"))
        if num >= 1:
            line = num
    s = s.split("#", 1)[0]
    return s, line


def _sarif_uri_or_none(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip().replace("\\", "/")
    candidate = re.sub(r"^[A-Za-z]:/+", "", candidate)
    while candidate.startswith("./"):
        candidate = candidate[2:]
    candidate = candidate.lstrip("/")
    if not candidate or candidate in (".", "..") or candidate.startswith("<"):
        return None
    encoded = urllib.parse.quote(candidate, safe="/-._~")
    return encoded or None


def _sarif_uri(raw: str | None, fallback: str = "exception-engine/clusters") -> str:
    return _sarif_uri_or_none(raw) or fallback


def _cluster_location(c: Cluster, fallback: str = "exception-engine/clusters") -> dict[str, Any]:
    uri: str | None = None
    start_line: int | None = None
    if c.examples:
        ex = c.examples[0]
        for frame in reversed(ex.frames):
            real_uri = _sarif_uri_or_none(frame.filename)
            if real_uri is not None:
                uri = real_uri
                if frame.lineno is not None and frame.lineno >= 1:
                    start_line = int(frame.lineno)
                break
        if uri is None and ex.location:
            path_part, line_part = _split_uri_line(ex.location)
            loc_uri = _sarif_uri_or_none(path_part)
            if loc_uri is not None:
                uri = loc_uri
                start_line = line_part
    phys: dict[str, Any] = {"artifactLocation": {"uri": uri or fallback}}
    if uri is not None and start_line is not None and start_line >= 1:
        phys["region"] = {"startLine": start_line}
    return {"physicalLocation": phys}


def _sarif_level_for_cluster(c: Cluster, direction: str, severity: str | None = None) -> str:
    if severity:
        sev = severity.lower()
        if sev in ("critical", "high"):
            return "error"
        if sev == "medium":
            return "warning"
        return "note"
    if c.remediation and c.remediation in CLASS_BY_ID:
        sev = CLASS_BY_ID[c.remediation].severity.lower()
        if sev in ("critical", "high"):
            return "error"
    if direction in ("rising", "new"):
        return "error"
    return "warning"


def _sarif_doc(rules: list[dict[str, Any]], results: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "irontools-exception-engine",
                        "version": __version__,
                        "informationUri": INFO_URI,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


# ---- clusters ------------------------------------------------------------------------
def render_clusters_text(clusters: list[Cluster], trends: dict[str, dict[str, Any]]) -> str:
    if not clusters:
        return "no clusters (run `ingest` first)\n"
    lines = [f"{'fingerprint':<16}  {'count':>5}  {'last seen':<16}  {'trend':<8}  {'class':<17}  failure"]
    for c in clusters:
        direction = trends.get(c.fingerprint, {}).get("direction", "unknown")
        lines.append(
            f"{c.fingerprint:<16}  {c.count:>5}  {fmt_ts(c.last_seen):<16}  {direction:<8}  "
            f"{(c.remediation or '-'):<17}  {c.short_type}: {c.template[:70]}"
        )
    return "\n".join(lines) + "\n"


def render_clusters_json(clusters: list[Cluster], trends: dict[str, dict[str, Any]]) -> str:
    payload = [
        dict(c.to_dict(with_examples=False), trend=trends.get(c.fingerprint, {}).get("direction", "unknown"))
        for c in clusters
    ]
    return json.dumps(payload, indent=2, default=str, ensure_ascii=False) + "\n"


def render_clusters_markdown(clusters: list[Cluster], trends: dict[str, dict[str, Any]]) -> str:
    lines = ["# Exception Clusters", ""]
    if not clusters:
        lines += ["No failure clusters recorded.", ""]
        return "\n".join(lines)
    lines += [
        "| fingerprint | count | last seen | trend | class | failure |",
        "|---|---:|---|---|---|---|",
    ]
    for c in clusters:
        direction = trends.get(c.fingerprint, {}).get("direction", "unknown")
        lines.append(
            f"| `{c.fingerprint[:10]}` | {c.count} | {fmt_ts(c.last_seen)} | {direction} | "
            f"{c.remediation or '—'} | `{_cell(c.short_type, 30)}`: {_cell(c.template, 70)} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_clusters_github_summary(
    clusters: list[Cluster],
    trends: dict[str, dict[str, Any]],
    *,
    title: str = "Exception Clusters",
    severities: dict[str, str] | None = None,
) -> str:
    total_occ = sum(c.count for c in clusters)
    rising = sum(1 for c in clusters if trends.get(c.fingerprint, {}).get("direction") in ("rising", "new"))
    icon = "✅" if not clusters else ("❌" if rising else "⚠️")
    lines = [
        f"## {icon} {title}",
        "",
        f"**{len(clusters)}** cluster(s) · **{total_occ}** occurrence(s) · **{rising}** rising/new",
        "",
    ]
    if not clusters:
        lines += ["No failure clusters recorded.", ""]
        return "\n".join(lines)
    hdr = "| Fingerprint | Type | Template | Count | Last Seen | Trend | Class |" + (" Severity |" if severities else "")
    sep = "|---|---|---|---:|---|---|---|" + ("---|" if severities else "")
    lines += [hdr, sep]
    for c in clusters:
        direction = trends.get(c.fingerprint, {}).get("direction", "unknown")
        t_icon = _TREND_ICON.get(direction, "❔")
        row = (
            f"| `{c.fingerprint[:10]}` | `{_cell(c.short_type, 30)}` | {_cell(c.template, 70)} | {c.count} | "
            f"{fmt_ts(c.last_seen)} | {t_icon} {direction} | {c.remediation or '—'} |"
        )
        if severities:
            row += f" {severities.get(c.fingerprint, '—')} |"
        lines.append(row)
    lines.append("")
    return "\n".join(lines)


def render_clusters_sarif(
    clusters: list[Cluster],
    trends: dict[str, dict[str, Any]],
    *,
    severities: dict[str, str] | None = None,
    fallback_uri: str = "exception-engine/clusters",
) -> str:
    rules_by_id: dict[str, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []
    for c in clusters:
        direction = trends.get(c.fingerprint, {}).get("direction", "unknown")
        sev = severities.get(c.fingerprint) if severities else None
        level = _sarif_level_for_cluster(c, direction, sev)
        rule_id = f"EE-{c.fingerprint[:10]}"
        if rule_id not in rules_by_id:
            rules_by_id[rule_id] = {
                "id": rule_id,
                "shortDescription": {"text": f"{c.exc_type}: {c.template[:120]}" or c.exc_type},
                "defaultConfiguration": {"level": level},
            }
        parts = [f"{c.exc_type}: {c.template}", f"occurrences={c.count}", f"trend={direction}"]
        if c.remediation:
            parts.append(f"class={c.remediation}")
        if c.sources:
            parts.append(f"sources={', '.join(c.sources[:5])}")
        props: dict[str, Any] = {
            "fingerprint": c.fingerprint,
            "count": int(c.count),
            "trend": direction,
        }
        if c.remediation:
            props["failureClass"] = c.remediation
        if sev:
            props["severity"] = sev
        findings.append({
            "ruleId": rule_id,
            "level": level,
            "message": {"text": " | ".join(parts)},
            "locations": [_cluster_location(c, fallback=fallback_uri)],
            "properties": props,
        })
    doc = _sarif_doc(list(rules_by_id.values()), findings)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def render_clusters_junit(
    clusters: list[Cluster],
    trends: dict[str, dict[str, Any]],
    *,
    suite_name: str = "exception-engine",
) -> str:
    suites = ET.Element("testsuites", {"name": "irontools-exception-engine"})
    suite = ET.SubElement(suites, "testsuite", {"name": _xml_safe(suite_name)})
    if not clusters:
        ET.SubElement(suite, "testcase", {"classname": "exception_engine", "name": "no_open_clusters", "time": "0.000"})
        for el in (suite, suites):
            el.set("tests", "1")
            el.set("failures", "0")
            el.set("errors", "0")
            el.set("time", "0.000")
    else:
        for c in clusters:
            direction = trends.get(c.fingerprint, {}).get("direction", "unknown")
            tc = ET.SubElement(
                suite,
                "testcase",
                {
                    "classname": _xml_safe(f"exception_engine.{c.short_type}"),
                    "name": _xml_safe(f"{c.fingerprint[:10]}: {c.short_type}"),
                    "time": "0.000",
                },
            )
            fail_type = _xml_safe(c.remediation or c.short_type)
            msg = _xml_safe(f"{c.exc_type}: {c.template}"[:500])
            detail_lines = [
                f"fingerprint: {c.fingerprint}",
                f"count: {c.count}",
                f"trend: {direction}",
                f"sources: {', '.join(c.sources)}",
                f"stack_signature: {c.stack_signature}",
            ]
            if c.examples:
                ex = c.examples[0]
                detail_lines.append(f"example: {ex.location} — {ex.message[:300]}")
            ET.SubElement(tc, "failure", {"type": fail_type, "message": msg}).text = _xml_safe("\n".join(detail_lines))
        n = str(len(clusters))
        for el in (suite, suites):
            el.set("tests", n)
            el.set("failures", n)
            el.set("errors", "0")
            el.set("time", "0.000")
    ET.indent(suites)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"


def render_clusters(
    clusters: list[Cluster],
    trends: dict[str, dict[str, Any]],
    fmt: str,
    *,
    severities: dict[str, str] | None = None,
    title: str = "Exception Clusters",
) -> str:
    if fmt == "text":
        return render_clusters_text(clusters, trends)
    if fmt == "json":
        return render_clusters_json(clusters, trends)
    if fmt in ("md", "markdown"):
        return render_clusters_markdown(clusters, trends)
    if fmt == "sarif":
        return render_clusters_sarif(clusters, trends, severities=severities)
    if fmt == "junit":
        return render_clusters_junit(clusters, trends)
    if fmt == "github-summary":
        return render_clusters_github_summary(clusters, trends, title=title, severities=severities)
    raise ValueError(f"unknown format {fmt!r}")


# ---- incident report (multi-format) --------------------------------------------------
def render_report_format(
    store: Store,
    fmt: str,
    *,
    rules: RuleSet | None = None,
    top: int = 10,
    title: str = "Incident report",
    now: float | None = None,
    bucket_seconds: int = 86400,
) -> str:
    if top < 0:
        raise ValueError("top must be >= 0")
    if fmt in ("md", "markdown"):
        return render_report(store, rules=rules, top=top, title=title, now=now, bucket_seconds=bucket_seconds)
    stats = store.stats()
    all_clusters = store.clusters(sort="count", examples=3)
    shown = all_clusters[:top]
    trends = {c.fingerprint: store.trend(c.fingerprint, bucket_seconds) for c in all_clusters}
    coverage = rule_coverage(rules, all_clusters) if rules is not None else None
    severities = coverage["top_severity"] if coverage else None
    if fmt == "text":
        overall = store.trend(None, bucket_seconds)
        lines = [
            title,
            f"Occurrences: {stats['occurrences']} across {stats['clusters']} cluster(s) "
            f"(trend: {overall['direction']})",
            f"Window: {fmt_ts(stats['first_seen'])} -> {fmt_ts(stats['last_seen'])} UTC",
            "",
        ]
        lines.append(render_clusters_text(shown, trends).rstrip())
        return "\n".join(lines) + "\n"
    if fmt == "json":
        overall = store.trend(None, bucket_seconds)
        payload: dict[str, Any] = {
            "title": title,
            "stats": stats,
            "overall_trend": overall,
            "clusters": [
                dict(
                    c.to_dict(with_examples=False),
                    trend=trends[c.fingerprint]["direction"],
                    **({"severity": severities[c.fingerprint]} if severities and c.fingerprint in severities else {}),
                )
                for c in shown
            ],
            "total_clusters": len(all_clusters),
        }
        if coverage is not None and rules is not None:
            payload["rules"] = {
                "total": len(rules),
                "covered_clusters": len(all_clusters) - len(coverage["uncovered"]),
                "uncovered_clusters": len(coverage["uncovered"]),
            }
        return json.dumps(payload, indent=2, default=str, ensure_ascii=False) + "\n"
    if fmt == "sarif":
        return render_clusters_sarif(shown, trends, severities=severities, fallback_uri="exception-engine/report")
    if fmt == "junit":
        return render_clusters_junit(shown, trends, suite_name=title)
    if fmt == "github-summary":
        return render_clusters_github_summary(shown, trends, title=title, severities=severities)
    raise ValueError(f"unknown format {fmt!r}")


# ---- test-rules ----------------------------------------------------------------------
def render_rule_tests_text(results: list[CaseResult]) -> str:
    failed = [r for r in results if not r.passed]
    lines = [
        f"{'PASS' if r.passed else 'FAIL'}  {r.name}  matched={r.matched}" + (f"  -- {r.detail}" if r.detail else "")
        for r in results
    ]
    lines.append(f"{len(results) - len(failed)}/{len(results)} rule cases passed")
    return "\n".join(lines) + "\n"


def render_rule_tests_json(results: list[CaseResult]) -> str:
    failed = [r for r in results if not r.passed]
    payload = {"passed": len(results) - len(failed), "failed": len(failed), "results": [r.to_dict() for r in results]}
    return json.dumps(payload, indent=2, default=str, ensure_ascii=False) + "\n"


def render_rule_tests_markdown(results: list[CaseResult]) -> str:
    failed = [r for r in results if not r.passed]
    lines = [
        "# Rule Test Results",
        "",
        f"**{len(results) - len(failed)}/{len(results)}** passed ({len(failed)} failed)",
        "",
        "| Status | Case | Matched | Detail |",
        "|---|---|---|---|",
    ]
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        matched = ", ".join(f"`{m}`" for m in r.matched) or "—"
        lines.append(f"| {status} | `{_cell(r.name, 60)}` | {matched} | {_cell(r.detail or '—', 90)} |")
    lines.append("")
    return "\n".join(lines)


def render_rule_tests_github_summary(results: list[CaseResult]) -> str:
    failed = [r for r in results if not r.passed]
    icon = "❌" if failed else "✅"
    lines = [
        f"## {icon} Exception Rule Tests",
        "",
        f"**{len(results) - len(failed)}/{len(results)}** rule cases passed · **{len(failed)}** failed",
        "",
        "| Status | Case | Matched Rules | Detail |",
        "|---|---|---|---|",
    ]
    for r in results:
        st = "✅ pass" if r.passed else "❌ fail"
        matched = ", ".join(f"`{m}`" for m in r.matched) or "—"
        lines.append(f"| {st} | `{_cell(r.name, 60)}` | {matched} | {_cell(r.detail or '—', 90)} |")
    lines.append("")
    return "\n".join(lines)


def render_rule_tests_sarif(results: list[CaseResult], *, cases_uri: str | None = None) -> str:
    uri = _sarif_uri(cases_uri, fallback="rules/cases.json")
    rules: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    failed = [r for r in results if not r.passed]
    if failed:
        rules.append({
            "id": "exception.rule_test_failed",
            "shortDescription": {"text": "Exception classification rule test case failed"},
            "defaultConfiguration": {"level": "error"},
        })
        for r in failed:
            msg = f"Rule case '{r.name}' failed: {r.detail or 'assertion mismatch'} (matched={r.matched})"
            findings.append({
                "ruleId": "exception.rule_test_failed",
                "level": "error",
                "message": {"text": msg},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": uri}}}],
                "properties": {"caseName": r.name, "matched": list(r.matched)},
            })
    doc = _sarif_doc(rules, findings)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def render_rule_tests_junit(results: list[CaseResult]) -> str:
    suites = ET.Element("testsuites", {"name": "irontools-exception-engine"})
    suite = ET.SubElement(suites, "testsuite", {"name": "exception-engine-rules"})
    failures = 0
    for r in results:
        tc = ET.SubElement(
            suite,
            "testcase",
            {"classname": "exception_engine.rules", "name": _xml_safe(r.name), "time": "0.000"},
        )
        if not r.passed:
            failures += 1
            msg = _xml_safe((r.detail or "rule test failed")[:500])
            detail = _xml_safe(f"case: {r.name}\nmatched: {r.matched}\ndetail: {r.detail}")
            ET.SubElement(tc, "failure", {"type": "rule_mismatch", "message": msg}).text = detail
    for el in (suite, suites):
        el.set("tests", str(len(results)))
        el.set("failures", str(failures))
        el.set("errors", "0")
        el.set("time", "0.000")
    ET.indent(suites)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"


def render_rule_tests(results: list[CaseResult], fmt: str, *, cases_uri: str | None = None) -> str:
    if fmt == "text":
        return render_rule_tests_text(results)
    if fmt == "json":
        return render_rule_tests_json(results)
    if fmt in ("md", "markdown"):
        return render_rule_tests_markdown(results)
    if fmt == "sarif":
        return render_rule_tests_sarif(results, cases_uri=cases_uri)
    if fmt == "junit":
        return render_rule_tests_junit(results)
    if fmt == "github-summary":
        return render_rule_tests_github_summary(results)
    raise ValueError(f"unknown format {fmt!r}")
