"""Renderers: text, markdown, JSON, SARIF 2.1.0, JUnit XML, and GitHub Job Summary."""
from __future__ import annotations

import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from . import __version__
from .checks import CheckResult, explain_check
from .crosscheck import CrossCheckResult
from .engine import NodeResult, VerificationResult, _failing_leaves
from .nl import CompileResult
from .spec import Check, Group, Node, Objective

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
INFO_URI = "https://github.com/RealDealCPA-VR/IronTools"
FORMATS = ("text", "json", "md", "sarif", "junit", "github-summary")

ICON = {"pass": "✅", "fail": "❌", "error": "⚠️", "skipped": "⏭️"}
VERDICT_ICON = {"ACHIEVED": "✅", "NOT_ACHIEVED": "❌", "PARTIAL": "🟡", "INCONCLUSIVE": "❔"}
CROSSCHECK_ICON = {
    "consistent": "✅",
    "claimed_success_but_failed": "❌",
    "overclaimed_partial": "🟡",
    "claimed_failure_but_achieved": "⚠️",
    "unverifiable": "❔",
    "no_claim": "❔",
}


def _cell(v: Any, n: int = 80) -> str:
    s = v if isinstance(v, str) else json.dumps(v, default=str, ensure_ascii=False)
    s = " ".join(s.split())
    if len(s) > n:
        s = s[: n - 1] + "…"
    return s.replace("|", "\\|")


def _tree_lines(nr: NodeResult, depth: int = 0) -> list[str]:
    pad = "  " * depth
    mark = {"pass": "✔", "fail": "✘", "unknown": "?"}[nr.status]
    score = "—" if nr.score is None else f"{nr.score:.2f}"
    if nr.check is not None:
        label = f"{nr.check.id} ({nr.check.type})"
    else:
        label = nr.kind.upper() + (f" {nr.id}" if nr.id else "")
    extra = f" w={nr.weight:g}" if nr.weight != 1 else ""
    extra += " critical" if nr.critical else ""
    lines = [f"{pad}{mark} {label} score={score}{extra}"]
    for c in nr.children:
        lines.extend(_tree_lines(c, depth + 1))
    return lines


def render_markdown(result: VerificationResult) -> str:
    c = result.counts
    lines = [
        f"# Verification: {result.objective}", "",
        f"**Verdict: {VERDICT_ICON[result.verdict]} {result.verdict}** — confidence {result.confidence:.2f}, "
        f"score {result.score:.2f}, coverage {result.coverage:.0%}", "",
        f"{c['pass']} passed · {c['fail']} failed · {c['error']} errors · {c['skipped']} skipped "
        f"— root `{result.root}` — {result.started_at} ({result.duration_ms:.0f} ms)", "",
    ]
    if result.reasons:
        lines += ["## Why", ""] + [f"- {r}" for r in result.reasons] + [""]
    lines += ["## Checks", "", "| | id | type | expected | observed | evidence | ms |", "|---|---|---|---|---|---|---|"]
    for r in result.checks:
        crit = " **(critical)**" if r.critical else ""
        lines.append(f"| {ICON.get(r.status, r.status)} | `{r.id}`{crit} | {r.type} | {_cell(r.expected, 50)} | "
                     f"{_cell(r.observed, 40)} | {_cell(r.message or r.evidence, 90)} | {r.duration_ms:.0f} |")
    lines.append("")
    problems = [r for r in result.checks if r.status != "pass"]
    if problems:
        lines += ["## Details for non-passing checks", ""]
        for r in problems:
            lines.append(f"### {ICON.get(r.status, '')} `{r.id}` — {r.status}")
            lines.append("")
            if r.clause:
                lines.append(f"- clause: _{r.clause}_")
            lines.append(f"- expected: {r.expected or '—'}")
            lines.append(f"- observed: `{_cell(r.observed, 200)}`")
            if r.message:
                lines.append(f"- message: {r.message}")
            if r.evidence:
                lines.append(f"- evidence: {r.evidence}")
            lines.append("")
    lines += ["## Check tree", "", "```", *_tree_lines(result.tree), "```", ""]
    return "\n".join(lines)


def render_json(result: VerificationResult) -> str:
    return json.dumps(result.to_dict(), indent=2, default=str, ensure_ascii=False)


def render_text(result: VerificationResult) -> str:
    c = result.counts
    lines = [
        f"Objective: {result.objective}",
        f"Verdict: {result.verdict} (confidence {result.confidence:.2f}, score {result.score:.2f}, "
        f"coverage {result.coverage:.0%})",
        f"Counts: {c['pass']} passed, {c['fail']} failed, {c['error']} errors, {c['skipped']} skipped "
        f"({result.duration_ms:.0f} ms)",
    ]
    if result.reasons:
        lines.append("Reasons:")
        for reason in result.reasons:
            lines.append(f"  - {reason}")
    lines.append("Checks:")
    for r in result.checks:
        tag = {"pass": "PASS", "fail": "FAIL", "error": "ERROR", "skipped": "SKIP"}.get(r.status, r.status.upper())
        crit = " [critical]" if r.critical else ""
        detail = r.message or r.evidence or ""
        lines.append(f"  [{tag:<5}] {r.id} ({r.type}){crit}: {detail}")
    return "\n".join(lines) + "\n"


def _sarif_uri(raw: str | None, root: str | None = None, fallback: str = "objective.json") -> str:
    if not raw:
        return fallback
    candidate = raw.strip()
    if not candidate:
        return fallback
    if root:
        try:
            root_path = Path(root).resolve()
            p = Path(candidate)
            if p.is_absolute():
                candidate = p.resolve().relative_to(root_path).as_posix()
        except (OSError, ValueError):
            pass
    candidate = candidate.replace("\\", "/")
    candidate = re.sub(r"^[A-Za-z]:/+", "", candidate)
    while candidate.startswith("./"):
        candidate = candidate[2:]
    candidate = candidate.lstrip("/")
    if not candidate or candidate in (".", ".."):
        return fallback
    encoded = urllib.parse.quote(candidate, safe="/-._~")
    return encoded or fallback


def _sarif_check_message(r: CheckResult, *, negated: bool = False) -> str:
    label = f"not({r.id})" if negated else r.id
    status_desc = "negated check failed (expected check to fail, but it passed)" if negated else r.status
    parts = [f"[{label}] ({r.type}) {status_desc}"]
    if r.clause:
        parts.append(f"clause: {r.clause}")
    if r.message:
        parts.append(r.message)
    elif r.evidence:
        parts.append(r.evidence)
    if r.expected:
        parts.append(f"expected: {r.expected}")
    if r.observed is not None:
        obs = r.observed if isinstance(r.observed, str) else json.dumps(r.observed, default=str, ensure_ascii=False)
        parts.append(f"observed: {obs[:200]}")
    return "; ".join(parts)


def _active_error_leaves(nr: NodeResult, negated: bool = False) -> list[tuple[str, CheckResult]]:
    """Collect error leaves that are not inside an already-satisfied branch (e.g. a passing ``any``)."""
    satisfied = (nr.status == "fail") if negated else (nr.status == "pass")
    if satisfied:
        return []
    if nr.check is not None:
        if nr.check.status == "error":
            label = f"not({nr.check.id})" if negated else nr.check.id
            return [(label, nr.check)]
        return []
    out: list[tuple[str, CheckResult]] = []
    for c in nr.children:
        out.extend(_active_error_leaves(c, negated ^ (nr.kind == "not")))
    return out


def _collect_tree_findings(result: VerificationResult) -> list[tuple[str, CheckResult, bool, str]]:
    """Return ``(label, check, negated, level)`` for active failures/errors honoring ``any`` and ``not``."""
    if result.verdict == "ACHIEVED":
        return []
    collected: list[tuple[str, CheckResult, bool, str]] = []
    seen: set[tuple[str, int]] = set()
    for label, chk in _failing_leaves(result.tree):
        negated = label.startswith("not(") and label.endswith(")")
        key = (label, id(chk))
        if key not in seen:
            seen.add(key)
            collected.append((label, chk, negated, "error"))
    for label, chk in _active_error_leaves(result.tree):
        negated = label.startswith("not(") and label.endswith(")")
        key = (label, id(chk))
        if key not in seen:
            seen.add(key)
            collected.append((label, chk, negated, "warning"))
    return collected


def _sarif_location(uri: str, start_line: int | None = None) -> dict[str, Any]:
    phys: dict[str, Any] = {"artifactLocation": {"uri": uri}}
    if start_line is not None and start_line >= 1:
        phys["region"] = {"startLine": int(start_line)}
    return {"physicalLocation": phys}


def _sarif_doc(rules: list[dict[str, Any]], results: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "irontools-objective-verifier",
                        "version": __version__,
                        "informationUri": INFO_URI,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


def render_sarif(result: VerificationResult) -> str:
    rules_by_id: dict[str, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []

    def ensure_rule(rule_id: str, short_desc: str, default_level: str) -> None:
        if rule_id not in rules_by_id:
            rules_by_id[rule_id] = {
                "id": rule_id,
                "shortDescription": {"text": short_desc},
                "defaultConfiguration": {"level": default_level},
            }

    for label, r, negated, level in _collect_tree_findings(result):
        rule_id = f"objective.{r.type}"
        ensure_rule(rule_id, f"Objective verification check: {r.type}", level)
        uri = _sarif_uri(r.artifact, root=result.root, fallback="objective.json")
        findings.append({
            "ruleId": rule_id,
            "level": level,
            "message": {"text": _sarif_check_message(r, negated=negated)},
            "locations": [_sarif_location(uri)],
            "properties": {
                "checkId": label,
                "checkType": r.type,
                "status": "fail" if negated else r.status,
                "negated": negated,
                "critical": bool(r.critical),
                "weight": float(r.weight),
            },
        })

    if result.verdict != "ACHIEVED" and not findings:
        rule_id = "objective.verdict"
        level = "error" if result.verdict == "NOT_ACHIEVED" else "warning"
        ensure_rule(rule_id, "Objective verification verdict not achieved", level)
        reason_text = "; ".join(result.reasons) if result.reasons else f"verdict was {result.verdict}"
        findings.append({
            "ruleId": rule_id,
            "level": level,
            "message": {"text": f"Objective '{result.objective}' verdict {result.verdict}: {reason_text}"},
            "locations": [_sarif_location("objective.json")],
            "properties": {"verdict": result.verdict, "score": float(result.score)},
        })

    doc = _sarif_doc(list(rules_by_id.values()), findings)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def render_github_summary(result: VerificationResult) -> str:
    c = result.counts
    icon = VERDICT_ICON.get(result.verdict, "❔")
    lines = [
        f"## {icon} Objective Verification: {result.objective}",
        "",
        "| Verdict | Confidence | Score | Coverage | Passed | Failed | Errors | Skipped | Duration |",
        "|---|---|---|---|---|---|---|---|---|",
        f"| {icon} **{result.verdict}** | {result.confidence:.2f} | {result.score:.2f} | {result.coverage:.0%} "
        f"| {c['pass']} | {c['fail']} | {c['error']} | {c['skipped']} | {result.duration_ms:.0f} ms |",
        "",
    ]
    if result.reasons:
        lines += ["### Summary", ""] + [f"- {r}" for r in result.reasons] + [""]
    lines += [
        "### Checks",
        "",
        "| Status | Check | Type | Expected | Observed | Evidence |",
        "|---|---|---|---|---|---|",
    ]
    for r in result.checks:
        crit = " **(critical)**" if r.critical else ""
        lines.append(
            f"| {ICON.get(r.status, r.status)} `{r.status}` | `{r.id}`{crit} | `{r.type}` | "
            f"{_cell(r.expected, 50)} | {_cell(r.observed, 40)} | {_cell(r.message or r.evidence, 90)} |"
        )
    lines.append("")
    problems = [r for r in result.checks if r.status != "pass"]
    if problems:
        lines += ["<details>", f"<summary>Non-passing check details ({len(problems)})</summary>", ""]
        for r in problems:
            lines.append(f"- **{ICON.get(r.status, '')} `{r.id}` ({r.status})**: {_cell(r.message or r.evidence or r.expected, 200)}")
        lines += ["", "</details>", ""]
    return "\n".join(lines)


_XML_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_safe(text: str) -> str:
    return _XML_BAD_CHARS.sub("", text)


def render_junit(result: VerificationResult) -> str:
    c = result.counts
    suite = ET.Element("testsuite", {
        "name": _xml_safe(result.objective[:200]), "tests": str(len(result.checks)), "failures": str(c["fail"]),
        "errors": str(c["error"]), "skipped": str(c["skipped"]), "time": f"{result.duration_ms / 1000:.3f}",
        "timestamp": result.started_at,
    })
    props = ET.SubElement(suite, "properties")
    for k, v in (("verdict", result.verdict), ("confidence", result.confidence), ("score", result.score),
                 ("coverage", result.coverage)):
        ET.SubElement(props, "property", {"name": k, "value": _xml_safe(str(v))})
    for r in result.checks:
        tc = ET.SubElement(suite, "testcase", {"classname": f"objective.{r.type}", "name": _xml_safe(r.id),
                                               "time": f"{r.duration_ms / 1000:.3f}"})
        detail = _xml_safe(f"expected: {r.expected}\nobserved: {json.dumps(r.observed, default=str)}\nevidence: {r.evidence}")
        if r.status == "fail":
            ET.SubElement(tc, "failure", {"message": _xml_safe((r.message or r.evidence or "check failed")[:500])}).text = detail
        elif r.status == "error":
            ET.SubElement(tc, "error", {"message": _xml_safe(r.message[:500])}).text = detail
        elif r.status == "skipped":
            ET.SubElement(tc, "skipped", {"message": _xml_safe(r.message[:500])})
        if r.clause:
            ET.SubElement(tc, "system-out").text = _xml_safe(f"clause: {r.clause}")
    verdict_case = ET.SubElement(suite, "testcase", {"classname": "objective", "name": "verdict", "time": "0"})
    if result.verdict != "ACHIEVED":
        ET.SubElement(verdict_case, "failure", {"message": f"verdict {result.verdict}"}).text = _xml_safe("\n".join(result.reasons))
    suite.set("tests", str(len(result.checks) + 1))
    suite.set("failures", str(c["fail"] + (result.verdict != "ACHIEVED")))
    ET.indent(suite)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"


def render(result: VerificationResult, fmt: str) -> str:
    if fmt == "text":
        return render_text(result)
    if fmt == "json":
        return render_json(result)
    if fmt == "sarif":
        return render_sarif(result)
    if fmt == "junit":
        return render_junit(result)
    if fmt == "github-summary":
        return render_github_summary(result)
    if fmt in ("md", "markdown"):
        return render_markdown(result)
    raise ValueError(f"unknown format {fmt!r}")


# --------------------------------------------------------------------------------------
# explain / compile / cross-check renderers
# --------------------------------------------------------------------------------------
def _explain_node(node: Node, obj: Objective, depth: int) -> list[str]:
    pad = "  " * depth
    if isinstance(node, Check):
        flags = []
        if node.weight != 1:
            flags.append(f"weight {node.weight:g}")
        if node.critical:
            flags.append("critical")
        if node.confidence < 1:
            flags.append(f"parse confidence {node.confidence:.2f}")
        tail = f" [{', '.join(flags)}]" if flags else ""
        return [f"{pad}- `{node.id}`: {explain_check(node, obj)}{tail}"]
    assert isinstance(node, Group)
    head = {"all": "ALL of", "any": "ANY of", "not": "NOT"}[node.mode]
    extra = f" (weight {node.weight:g})" if node.weight != 1 else ""
    if node.critical:
        extra += " [critical]"
    out = [f"{pad}- {head}{extra}:"]
    for c in node.children:
        out.extend(_explain_node(c, obj, depth + 1))
    return out


def explain_objective(obj: Objective) -> str:
    lines = [f"Objective: {obj.objective}", f"Root: {obj.root}"]
    if obj.vars:
        lines.append("Vars: " + ", ".join(f"{k}={v}" for k, v in obj.vars.items()))
    lines.append(f"Verdict rule: ACHIEVED if the tree passes; PARTIAL if it fails with weighted score >= "
                 f"{obj.partial_threshold} and no critical check failed; INCONCLUSIVE if errors prevent a decision.")
    lines.append("")
    lines.append(f"{len(obj.leaves())} check(s):")
    lines.extend(_explain_node(obj.checks, obj, 0))
    return "\n".join(lines)


def render_compile(res: CompileResult) -> str:
    lines = [f"Compiled {len(res.clauses)} clause(s), overall confidence {res.confidence:.2f}", ""]
    for c in res.clauses:
        kinds = ", ".join(f"{k.type}" for k in c.checks)
        lines.append(f"  [{c.confidence:.2f}] {c.text}  →  {kinds}  ({c.family})")
    if res.unparsed:
        lines += ["", "Unparsed (not verified):"] + [f"  - {u}" for u in res.unparsed]
    if res.warnings:
        lines += ["", "Warnings:"] + [f"  - {w}" for w in res.warnings]
    return "\n".join(lines)


def render_crosscheck(res: CrossCheckResult) -> str:
    lines = [f"# Claim cross-check: {res.status.upper().replace('_', ' ')}", ""]
    lines.append(f"- Claimed: **{res.claim.status}** (from {res.claim.source})"
                 + (f" — {', '.join(res.claim.evidence[:4])}" if res.claim.evidence else ""))
    if res.claim.text:
        lines.append(f"- Claim text: _{_cell(res.claim.text, 300)}_")
    if res.verification:
        v = res.verification
        lines.append(f"- Objective verdict: **{v.verdict}** (confidence {v.confidence:.2f}, score {v.score:.2f})")
    if res.claim_verification:
        cv = res.claim_verification
        lines.append(f"- Concrete claims verified: {cv.counts['pass']} true, {cv.counts['fail']} false, "
                     f"{cv.counts['error'] + cv.counts['skipped']} unverifiable")
    lines.append("")
    if res.flags:
        lines += ["## Flags", ""] + [f"- ⚠️ {f}" for f in res.flags] + [""]
    if res.trace_warnings:
        lines += ["## Trace warnings", ""] + [f"- {w}" for w in res.trace_warnings] + [""]
    if res.unparsed_claims:
        lines += ["## Claims that could not be turned into checks", ""] + [f"- {u}" for u in res.unparsed_claims] + [""]
    for title, v in (("Objective checks", res.verification), ("Claim checks", res.claim_verification)):
        if v:
            lines += [f"## {title}", "", "| | id | expected | evidence |", "|---|---|---|---|"]
            for r in v.checks:
                lines.append(f"| {ICON.get(r.status, r.status)} | `{r.id}` | {_cell(r.expected, 50)} | {_cell(r.message or r.evidence, 100)} |")
            lines.append("")
    return "\n".join(lines)


def render_crosscheck_json(res: CrossCheckResult) -> str:
    return json.dumps(res.to_dict(), indent=2, default=str, ensure_ascii=False)


def render_crosscheck_text(res: CrossCheckResult) -> str:
    lines = [
        f"Cross-check status: {res.status} (discrepancy={res.discrepancy})",
        f"Claimed: {res.claim.status} (source={res.claim.source})",
    ]
    if res.claim.text:
        lines.append(f"Claim: {' '.join(res.claim.text.split())[:300]}")
    if res.verification:
        v = res.verification
        lines.append(f"Objective verdict: {v.verdict} (confidence {v.confidence:.2f}, score {v.score:.2f})")
    if res.claim_verification:
        cv = res.claim_verification
        lines.append(
            f"Claim checks: {cv.counts['pass']} passed, {cv.counts['fail']} failed, "
            f"{cv.counts['error'] + cv.counts['skipped']} unverifiable"
        )
    if res.flags:
        lines.append("Flags:")
        for fl in res.flags:
            lines.append(f"  - {fl}")
    if res.trace_warnings:
        lines.append("Trace warnings:")
        for w in res.trace_warnings:
            lines.append(f"  - {w}")
    return "\n".join(lines) + "\n"


def render_crosscheck_sarif(res: CrossCheckResult, *, trace_uri: str | None = None) -> str:
    rules_by_id: dict[str, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []
    default_uri = _sarif_uri(trace_uri, fallback="trace.jsonl")

    def ensure_rule(rule_id: str, short_desc: str, default_level: str) -> None:
        if rule_id not in rules_by_id:
            rules_by_id[rule_id] = {
                "id": rule_id,
                "shortDescription": {"text": short_desc},
                "defaultConfiguration": {"level": default_level},
            }

    for scope, vr in (("objective", res.verification), ("claim", res.claim_verification)):
        if vr is None:
            continue
        for label, r, negated, level in _collect_tree_findings(vr):
            rule_id = f"crosscheck.{scope}.{r.type}"
            ensure_rule(rule_id, f"Cross-check {scope} check failed: {r.type}", level)
            uri = _sarif_uri(r.artifact, root=vr.root, fallback=default_uri)
            findings.append({
                "ruleId": rule_id,
                "level": level,
                "message": {"text": _sarif_check_message(r, negated=negated)},
                "locations": [_sarif_location(uri)],
                "properties": {
                    "scope": scope,
                    "checkId": label,
                    "status": "fail" if negated else r.status,
                    "negated": negated,
                },
            })

    for fl in res.flags:
        rule_id = f"crosscheck.{res.status}" if res.discrepancy else "crosscheck.flag"
        ensure_rule(rule_id, "Agent claim contradicted by independent evidence", "error")
        findings.append({
            "ruleId": rule_id,
            "level": "error",
            "message": {"text": fl},
            "locations": [_sarif_location(default_uri)],
            "properties": {"status": res.status, "claimed": res.claim.status},
        })

    for w in res.trace_warnings:
        rule_id = "crosscheck.trace_warning"
        ensure_rule(rule_id, "Internal inconsistency in agent trace", "warning")
        findings.append({
            "ruleId": rule_id,
            "level": "warning",
            "message": {"text": w},
            "locations": [_sarif_location(default_uri)],
            "properties": {"status": res.status},
        })

    doc = _sarif_doc(list(rules_by_id.values()), findings)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def render_crosscheck_junit(res: CrossCheckResult) -> str:
    suites = ET.Element("testsuites", {"name": "irontools-objective-verifier"})
    suite = ET.SubElement(suites, "testsuite", {"name": "claim-crosscheck"})
    tests = 0
    failures = 0
    errors = 0
    skipped = 0
    total_time = 0.0

    for scope, vr in (("objective", res.verification), ("claim", res.claim_verification)):
        if vr is None:
            continue
        total_time += vr.duration_ms / 1000.0
        active_by_id = {id(chk): (label, negated, level) for label, chk, negated, level in _collect_tree_findings(vr)}
        for r in vr.checks:
            tests += 1
            active = active_by_id.get(id(r))
            tc_name = active[0] if active is not None else r.id
            tc = ET.SubElement(
                suite,
                "testcase",
                {
                    "classname": f"crosscheck.{scope}.{r.type}",
                    "name": _xml_safe(tc_name),
                    "time": f"{r.duration_ms / 1000:.3f}",
                },
            )
            detail = _xml_safe(f"expected: {r.expected}\nobserved: {json.dumps(r.observed, default=str)}\nevidence: {r.evidence}")
            if active is not None:
                _, negated, level = active
                if level == "error":
                    failures += 1
                    fail_msg = (
                        f"negated check failed ({r.id} passed)"
                        if negated
                        else (r.message or r.evidence or "check failed")
                    )
                    ET.SubElement(tc, "failure", {"message": _xml_safe(fail_msg[:500])}).text = detail
                else:
                    errors += 1
                    ET.SubElement(tc, "error", {"message": _xml_safe((r.message or "check error")[:500])}).text = detail
            elif r.status == "skipped" and vr.verdict != "ACHIEVED":
                skipped += 1
                ET.SubElement(tc, "skipped", {"message": _xml_safe((r.message or "skipped")[:500])})

    tests += 1
    status_tc = ET.SubElement(suite, "testcase", {"classname": "crosscheck", "name": "claim-consistency", "time": "0.000"})
    if res.discrepancy:
        failures += 1
        msg = _xml_safe(f"discrepancy: {res.status}")
        body = _xml_safe("\n".join(res.flags or [f"claimed {res.claim.status}, status={res.status}"]))
        ET.SubElement(status_tc, "failure", {"message": msg}).text = body
    elif res.status == "unverifiable":
        skipped += 1
        ET.SubElement(status_tc, "skipped", {"message": "claim could not be verified"})

    for el in (suite, suites):
        el.set("tests", str(tests))
        el.set("failures", str(failures))
        el.set("errors", str(errors))
        el.set("skipped", str(skipped))
        el.set("time", f"{total_time:.3f}")
    ET.indent(suites)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"


def render_crosscheck_github_summary(res: CrossCheckResult) -> str:
    icon = CROSSCHECK_ICON.get(res.status, "❔")
    lines = [
        f"## {icon} Claim Cross-Check: {res.status.upper().replace('_', ' ')}",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Status | {icon} `{res.status}` |",
        f"| Discrepancy | {'❌ Yes' if res.discrepancy else '✅ No'} |",
        f"| Claimed | **{res.claim.status}** ({res.claim.source}) |",
    ]
    if res.verification:
        v = res.verification
        lines.append(f"| Objective verdict | {VERDICT_ICON.get(v.verdict, '')} **{v.verdict}** (score {v.score:.2f}, confidence {v.confidence:.2f}) |")
    if res.claim_verification:
        cv = res.claim_verification
        lines.append(f"| Concrete claims | {cv.counts['pass']} passed · {cv.counts['fail']} failed · {cv.counts['error'] + cv.counts['skipped']} unverifiable |")
    lines.append("")
    if res.flags:
        lines += ["### Flags", ""] + [f"- ❌ {f}" for f in res.flags] + [""]
    if res.trace_warnings:
        lines += ["### Trace warnings", ""] + [f"- ⚠️ {w}" for w in res.trace_warnings] + [""]
    for title, vr in (("Objective checks", res.verification), ("Claim checks", res.claim_verification)):
        if vr and vr.checks:
            lines += [f"### {title}", "", "| Status | Check | Type | Expected | Evidence |", "|---|---|---|---|---|"]
            for r in vr.checks:
                lines.append(
                    f"| {ICON.get(r.status, r.status)} `{r.status}` | `{r.id}` | `{r.type}` | "
                    f"{_cell(r.expected, 50)} | {_cell(r.message or r.evidence, 100)} |"
                )
            lines.append("")
    return "\n".join(lines)


def render_crosscheck_format(res: CrossCheckResult, fmt: str, *, trace_uri: str | None = None) -> str:
    if fmt == "text":
        return render_crosscheck_text(res)
    if fmt == "json":
        return render_crosscheck_json(res)
    if fmt == "sarif":
        return render_crosscheck_sarif(res, trace_uri=trace_uri)
    if fmt == "junit":
        return render_crosscheck_junit(res)
    if fmt == "github-summary":
        return render_crosscheck_github_summary(res)
    if fmt in ("md", "markdown"):
        return render_crosscheck(res)
    raise ValueError(f"unknown format {fmt!r}")
