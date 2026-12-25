"""Native CI output formatters: SARIF 2.1.0, JUnit XML, and GitHub Job Summary Markdown."""
from __future__ import annotations

import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
DEFAULT_INFO_URI = "https://github.com/RealDealCPA-VR/IronTools"

# XML 1.0 illegal control characters (everything < 0x20 except \t, \n, \r, plus DEL/C1/nonchars)
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\ud800-\udfff\ufffe\uffff]")
_BACKTICK_RUN_RE = re.compile(r"`+")


@dataclass(frozen=True)
class Finding:
    """Normalized diagnostic finding for SARIF / GitHub summary reporting."""

    rule_id: str
    message: str
    level: str = "error"  # error | warning | note
    uri: str | None = None
    line: int | None = None
    rule_name: str | None = None
    rule_description: str | None = None
    properties: dict[str, Any] = field(default_factory=dict)

    def normalized_level(self) -> str:
        lvl = self.level.strip().lower()
        if lvl in ("error", "fail", "failed", "critical", "high"):
            return "error"
        if lvl in ("warning", "warn", "medium"):
            return "warning"
        return "note"


@dataclass(frozen=True)
class CaseResult:
    """Normalized test-case outcome for JUnit XML output."""

    name: str
    classname: str = "irontools"
    passed: bool = True
    duration_s: float = 0.0
    message: str = ""
    details: str = ""
    status: str = "passed"  # passed | failed | error | skipped


def _normalize_uri(uri: str) -> str:
    if uri.startswith(("file://", "http://", "https://")):
        return uri
    p = Path(uri)
    if p.is_absolute():
        return p.resolve().as_uri()
    cleaned = uri.replace("\\", "/")
    while cleaned.startswith("./") and len(cleaned) > 2:
        cleaned = cleaned[2:]
    return urllib.parse.quote(cleaned, safe="/:@-._~!$&'()*+,;=")


def _strip_xml_illegal(text: str) -> str:
    return _XML_ILLEGAL_RE.sub("", text)


def _coerce_finding(item: Finding | Mapping[str, Any]) -> Finding:
    if isinstance(item, Finding):
        return item
    return Finding(
        rule_id=str(item.get("rule_id") or item.get("ruleId") or "IRON001"),
        message=str(item.get("message") or ""),
        level=str(item.get("level") or "error"),
        uri=str(item["uri"]) if item.get("uri") else None,
        line=int(item["line"]) if item.get("line") is not None else None,
        rule_name=str(item["rule_name"]) if item.get("rule_name") else None,
        rule_description=str(item["rule_description"]) if item.get("rule_description") else None,
        properties=dict(item.get("properties") or {}),
    )


def to_sarif(
    findings: Sequence[Finding | Mapping[str, Any]],
    *,
    tool_name: str = "IronTools",
    tool_version: str = "0.1.0",
    info_uri: str = DEFAULT_INFO_URI,
    invocations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Generate a schema-valid SARIF 2.1.0 document dict from normalized findings."""
    coerced = [_coerce_finding(f) for f in findings]
    rules_map: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []

    for f in coerced:
        if f.rule_id not in rules_map:
            rule_entry: dict[str, Any] = {
                "id": f.rule_id,
                "name": f.rule_name or f.rule_id,
                "shortDescription": {"text": f.rule_description or f.rule_name or f.rule_id},
                "defaultConfiguration": {"level": f.normalized_level()},
            }
            rules_map[f.rule_id] = rule_entry

        result_obj: dict[str, Any] = {
            "ruleId": f.rule_id,
            "level": f.normalized_level(),
            "message": {"text": f.message},
        }
        if f.uri:
            phys: dict[str, Any] = {"artifactLocation": {"uri": _normalize_uri(f.uri)}}
            if f.line is not None and f.line >= 1:
                phys["region"] = {"startLine": f.line}
            result_obj["locations"] = [{"physicalLocation": phys}]
        if f.properties:
            result_obj["properties"] = f.properties
        results.append(result_obj)

    run_obj: dict[str, Any] = {
        "tool": {
            "driver": {
                "name": tool_name,
                "version": tool_version,
                "informationUri": info_uri,
                "rules": list(rules_map.values()),
            }
        },
        "results": results,
    }
    if invocations is not None:
        run_obj["invocations"] = invocations

    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [run_obj],
    }


def render_sarif(
    findings: Sequence[Finding | Mapping[str, Any]],
    *,
    tool_name: str = "IronTools",
    tool_version: str = "0.1.0",
    info_uri: str = DEFAULT_INFO_URI,
) -> str:
    """Serialize findings to pretty-printed SARIF 2.1.0 JSON."""
    doc = to_sarif(findings, tool_name=tool_name, tool_version=tool_version, info_uri=info_uri)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def _coerce_case(item: CaseResult | Mapping[str, Any]) -> CaseResult:
    if isinstance(item, CaseResult):
        return item
    passed = bool(item.get("passed", item.get("status", "passed") == "passed"))
    status = str(item.get("status") or ("passed" if passed else "failed"))
    return CaseResult(
        name=str(item.get("name") or "unnamed"),
        classname=str(item.get("classname") or "irontools"),
        passed=passed,
        duration_s=float(item.get("duration_s") or 0.0),
        message=str(item.get("message") or ""),
        details=str(item.get("details") or ""),
        status=status,
    )


def to_junit_xml(
    suite_name: str,
    cases: Sequence[CaseResult | Mapping[str, Any]],
    *,
    duration_s: float | None = None,
) -> str:
    """Generate a valid JUnit XML report string."""
    coerced = [_coerce_case(c) for c in cases]
    failures = sum(1 for c in coerced if c.status == "failed" or (not c.passed and c.status not in ("error", "skipped")))
    errors = sum(1 for c in coerced if c.status == "error")
    skipped = sum(1 for c in coerced if c.status == "skipped")
    total_time = duration_s if duration_s is not None else sum(max(0.0, c.duration_s) for c in coerced)

    root = ET.Element("testsuites")
    suite = ET.SubElement(
        root,
        "testsuite",
        {
            "name": _strip_xml_illegal(suite_name),
            "tests": str(len(coerced)),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "time": f"{total_time:.6f}",
        },
    )
    for c in coerced:
        tc = ET.SubElement(
            suite,
            "testcase",
            {
                "classname": _strip_xml_illegal(c.classname),
                "name": _strip_xml_illegal(c.name),
                "time": f"{max(0.0, c.duration_s):.6f}",
            },
        )
        clean_msg = _strip_xml_illegal(c.message)
        clean_details = _strip_xml_illegal(c.details)
        if c.status == "skipped":
            sk = ET.SubElement(tc, "skipped")
            if clean_msg:
                sk.set("message", clean_msg)
        elif c.status == "error":
            el = ET.SubElement(tc, "error", {"message": clean_msg or "error", "type": "IronToolsError"})
            if clean_details:
                el.text = clean_details
        elif c.status == "failed" or not c.passed:
            el = ET.SubElement(tc, "failure", {"message": clean_msg or "check failed", "type": "VerificationFailure"})
            if clean_details:
                el.text = clean_details

    ET.indent(root, space="  ")
    xml_body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_body + "\n"


def _md_escape(text: str) -> str:
    return (
        text.replace("\r", "")
        .replace("\n", " ")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("|", "\\|")
    )


def _md_code_span(text: str) -> str:
    """Format ``text`` as a safe Markdown inline code span even if it contains backticks or pipes."""
    single_line = text.replace("\r", "").replace("\n", " ").replace("|", "\\|")
    runs = _BACKTICK_RUN_RE.findall(single_line)
    fence = "`" * (max((len(r) for r in runs), default=0) + 1)
    if single_line.startswith("`") or single_line.endswith("`") or (single_line.startswith(" ") and single_line.endswith(" ") and single_line.strip()):
        return f"{fence} {single_line} {fence}"
    return f"{fence}{single_line}{fence}"


def to_github_summary(
    title: str,
    *,
    status: str,
    metrics: Mapping[str, Any] | None = None,
    findings: Sequence[Finding | Mapping[str, Any]] = (),
    sections: Sequence[tuple[str, str]] = (),
) -> str:
    """Generate clean GitHub Actions Job Summary Markdown (for ``$GITHUB_STEP_SUMMARY``)."""
    safe_title = " ".join(title.replace("\r", " ").splitlines()).strip() or "IronTools Summary"
    badge = status.strip().upper()
    lines: list[str] = [f"## {safe_title}", "", f"**Status:** {_md_code_span(badge)}", ""]

    if metrics:
        lines.append("| Metric | Value |")
        lines.append("| --- | --- |")
        for k, v in metrics.items():
            lines.append(f"| {_md_escape(str(k))} | {_md_code_span(str(v))} |")
        lines.append("")

    coerced = [_coerce_finding(f) for f in findings]
    if coerced:
        lines.append("### Findings")
        lines.append("")
        lines.append("| Level | Rule | Location | Message |")
        lines.append("| --- | --- | --- | --- |")
        for f in coerced:
            loc = _normalize_uri(f.uri) if f.uri else "-"
            if f.uri and f.line is not None:
                loc = f"{loc}:{f.line}"
            lines.append(
                f"| {_md_code_span(f.normalized_level().upper())} | {_md_code_span(f.rule_id)} "
                f"| {_md_code_span(loc)} | {_md_escape(f.message)} |"
            )
        lines.append("")

    for heading, body in sections:
        if not body.strip():
            continue
        safe_heading = " ".join(heading.replace("\r", " ").splitlines()).strip()
        lines.append(f"### {safe_heading}")
        lines.append("")
        lines.append(body.rstrip())
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
