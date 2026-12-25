"""Renderers: markdown (humans), JSON (machines), JUnit XML (CI)."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from typing import Any

from .checks import explain_check
from .crosscheck import CrossCheckResult
from .engine import NodeResult, VerificationResult
from .nl import CompileResult
from .spec import Check, Group, Node, Objective

ICON = {"pass": "✅", "fail": "❌", "error": "⚠️", "skipped": "⏭️"}
VERDICT_ICON = {"ACHIEVED": "✅", "NOT_ACHIEVED": "❌", "PARTIAL": "🟡", "INCONCLUSIVE": "❔"}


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


_XML_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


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
    if fmt == "json":
        return render_json(result)
    if fmt == "junit":
        return render_junit(result)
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
