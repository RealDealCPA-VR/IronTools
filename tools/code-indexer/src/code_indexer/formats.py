"""CI/CD output formatters for ``cycles`` and ``dead`` reports.

Supports ``text``, ``json``, ``md``, ``sarif`` (SARIF 2.1.0), ``junit`` (JUnit XML),
and ``github-summary`` (GitHub Actions Job Summary Markdown).
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from typing import Any

REPORT_FORMATS = ("text", "json", "md", "sarif", "junit", "github-summary")
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
TOOL_NAME = "irontools-code-indexer"
TOOL_URI = "https://github.com/RealDealCPA-VR/IronTools"
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_safe(text: Any) -> str:
    return _XML_ILLEGAL_RE.sub("", str(text))


def _md_cell(text: str) -> str:
    return (
        str(text)
        .replace("|", "\\|")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("`", "'")
        .replace("\r", "")
        .replace("\n", " ")
    )


def _sarif_envelope(version: str, rules: list[dict[str, Any]], results: list[dict[str, Any]]) -> str:
    doc = {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "version": version,
                        "informationUri": TOOL_URI,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(doc, indent=2, ensure_ascii=False)


def _xml_str(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body


# ---------------------------------------------------------------------------------------- cycles

def format_cycles(data: list[dict[str, Any]], fmt: str = "text", *, version: str = "0.1.0") -> str:
    """Format cycle detection findings in any of :data:`REPORT_FORMATS`."""
    if fmt == "text":
        if not data:
            return "no import cycles"
        lines = []
        for i, c in enumerate(data, 1):
            repos = ", ".join(sorted({m["repo"] for m in c["modules"]}))
            lines.append(f"cycle {i} ({repos}, {len(c['modules'])} modules): {' -> '.join(c['path'])}")
        return "\n".join(lines)

    if fmt == "json":
        return json.dumps(data, indent=2, default=str)

    if fmt == "md":
        if not data:
            return "# Import Cycles\n\nNo import cycles detected."
        lines = [
            "# Import Cycles",
            "",
            f"Detected **{len(data)}** import cycle(s).",
            "",
            "| # | Repo(s) | Modules | Cycle Path |",
            "|---:|---|---:|---|",
        ]
        for i, c in enumerate(data, 1):
            repos = ", ".join(sorted({m["repo"] for m in c["modules"]}))
            chain = " -> ".join(c["path"])
            lines.append(f"| {i} | {_md_cell(repos)} | {len(c['modules'])} | `{_md_cell(chain)}` |")
        return "\n".join(lines)

    if fmt == "github-summary":
        status = "PASS" if not data else "FAIL"
        lines = [
            "## IronTools Code Indexer: Import Cycles",
            "",
            "| Status | Cycles Detected |",
            "|---|---:|",
            f"| **{status}** | {len(data)} |",
            "",
        ]
        if not data:
            lines.append("No import cycles detected.")
            return "\n".join(lines)
        lines += [
            "<details open>",
            f"<summary>Import cycle details ({len(data)})</summary>",
            "",
            "| # | Repo(s) | Size | Cycle Path | Files |",
            "|---:|---|---:|---|---|",
        ]
        for i, c in enumerate(data, 1):
            repos = ", ".join(sorted({m["repo"] for m in c["modules"]}))
            chain = " -> ".join(c["path"])
            files = ", ".join(m["path"] for m in c["modules"])
            lines.append(
                f"| {i} | {_md_cell(repos)} | {len(c['modules'])} | `{_md_cell(chain)}` | `{_md_cell(files)}` |"
            )
        lines += ["", "</details>"]
        return "\n".join(lines)

    if fmt == "sarif":
        rules = [
            {
                "id": "code-indexer/import-cycle",
                "name": "ImportCycle",
                "shortDescription": {"text": "Circular module import detected"},
                "defaultConfiguration": {"level": "error"},
            }
        ]
        results: list[dict[str, Any]] = []
        for i, c in enumerate(data, 1):
            mods = c.get("modules") or []
            chain = " -> ".join(c.get("path") or [])
            repos = sorted({m["repo"] for m in mods})
            first = mods[0] if mods else {"path": "", "repo": "", "module": ""}
            related = [
                {
                    "id": idx,
                    "message": {"text": f"Cycle participant: {m['module']} ({m['repo']})"},
                    "physicalLocation": {
                        "artifactLocation": {"uri": m["path"]},
                        "region": {"startLine": 1},
                    },
                }
                for idx, m in enumerate(mods[1:], 1)
            ]
            res: dict[str, Any] = {
                "ruleId": "code-indexer/import-cycle",
                "level": "error",
                "message": {"text": f"Import cycle {i} ({len(mods)} modules): {chain}"},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": first["path"]},
                            "region": {"startLine": 1},
                        }
                    }
                ],
                "properties": {"repos": repos, "path": c.get("path") or []},
            }
            if related:
                res["relatedLocations"] = related
            results.append(res)
        return _sarif_envelope(version, rules, results)

    if fmt == "junit":
        tests = max(1, len(data))
        failures = len(data)
        root = ET.Element("testsuites", name=TOOL_NAME, tests=str(tests), failures=str(failures), errors="0")
        suite = ET.SubElement(root, "testsuite", name="code-indexer.cycles", tests=str(tests),
                              failures=str(failures), errors="0")
        if not data:
            ET.SubElement(suite, "testcase", classname="code_indexer.cycles", name="no_import_cycles")
        else:
            for i, c in enumerate(data, 1):
                chain = " -> ".join(c.get("path") or [])
                repos = ", ".join(sorted({m["repo"] for m in c["modules"]}))
                tc = ET.SubElement(suite, "testcase", classname="code_indexer.cycles", name=f"cycle_{i}")
                fail = ET.SubElement(tc, "failure", type="ImportCycle", message=_xml_safe(f"Import cycle: {chain}"))
                files = "\n".join(f"  - {m['repo']}:{m['path']} ({m['module']})" for m in c["modules"])
                fail.text = _xml_safe(f"Repos: {repos}\nPath: {chain}\nModules:\n{files}")
        return _xml_str(root)

    raise ValueError(f"unknown format {fmt!r} (expected one of {', '.join(REPORT_FORMATS)})")


# ---------------------------------------------------------------------------------------- dead code

def format_dead(data: list[dict[str, Any]], fmt: str = "text", *, version: str = "0.1.0") -> str:
    """Format dead-code candidate findings in any of :data:`REPORT_FORMATS`."""
    if fmt == "text":
        if not data:
            return "no dead-code candidates"
        return "\n".join(f"{s['location']}  {s['display']}  [{s['kind']}]" for s in data)

    if fmt == "json":
        return json.dumps(data, indent=2, default=str)

    if fmt == "md":
        if not data:
            return "# Dead-Code Candidates\n\nNo dead-code candidates detected."
        lines = [
            "# Dead-Code Candidates",
            "",
            f"Found **{len(data)}** unreferenced symbol candidate(s).",
            "",
            "| Repo | Location | Symbol | Kind |",
            "|---|---|---|---|",
        ]
        for s in data:
            loc = f"{s['path']}:{s['line']}"
            lines.append(
                f"| {_md_cell(s['repo'])} | `{_md_cell(loc)}` | `{_md_cell(s['display'])}` | {_md_cell(s['kind'])} |"
            )
        return "\n".join(lines)

    if fmt == "github-summary":
        status = "PASS" if not data else "FAIL"
        lines = [
            "## IronTools Code Indexer: Dead-Code Candidates",
            "",
            "| Status | Candidates Found |",
            "|---|---:|",
            f"| **{status}** | {len(data)} |",
            "",
        ]
        if not data:
            lines.append("No dead-code candidates detected.")
            return "\n".join(lines)
        lines += [
            "<details open>",
            f"<summary>Unreferenced symbol candidates ({len(data)})</summary>",
            "",
            "| Repo | File | Line | Symbol | Kind |",
            "|---|---|---:|---|---|",
        ]
        for s in data:
            lines.append(
                f"| {_md_cell(s['repo'])} | `{_md_cell(s['path'])}` | {s['line']} | "
                f"`{_md_cell(s['display'])}` | {_md_cell(s['kind'])} |"
            )
        lines += ["", "</details>"]
        return "\n".join(lines)

    if fmt == "sarif":
        rules = [
            {
                "id": "code-indexer/dead-code",
                "name": "DeadCode",
                "shortDescription": {"text": "Unreferenced symbol candidate"},
                "defaultConfiguration": {"level": "warning"},
            }
        ]
        results = []
        for s in data:
            start_line = max(1, int(s.get("line") or 1))
            end_line = max(start_line, int(s.get("end_line") or start_line))
            results.append(
                {
                    "ruleId": "code-indexer/dead-code",
                    "level": "warning",
                    "message": {
                        "text": f"Unreferenced {s['kind']} '{s['display']}' in {s['location']}"
                    },
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": s["path"]},
                                "region": {"startLine": start_line, "endLine": end_line},
                            }
                        }
                    ],
                    "properties": {
                        "repo": s["repo"],
                        "kind": s["kind"],
                        "qualname": s["qualname"],
                    },
                }
            )
        return _sarif_envelope(version, rules, results)

    if fmt == "junit":
        tests = max(1, len(data))
        failures = len(data)
        root = ET.Element("testsuites", name=TOOL_NAME, tests=str(tests), failures=str(failures), errors="0")
        suite = ET.SubElement(root, "testsuite", name="code-indexer.dead", tests=str(tests),
                              failures=str(failures), errors="0")
        if not data:
            ET.SubElement(suite, "testcase", classname="code_indexer.dead", name="no_dead_code")
        else:
            for s in data:
                tc = ET.SubElement(
                    suite,
                    "testcase",
                    classname=_xml_safe(f"{s['repo']}.{s['module']}"),
                    name=_xml_safe(f"{s['display']} ({s['path']}:{s['line']})"),
                )
                fail = ET.SubElement(
                    tc,
                    "failure",
                    type="DeadCode",
                    message=_xml_safe(f"Unreferenced {s['kind']} '{s['display']}' at {s['location']}"),
                )
                fail.text = _xml_safe(f"Symbol: {s['display']}\nKind: {s['kind']}\nLocation: {s['location']}")
        return _xml_str(root)

    raise ValueError(f"unknown format {fmt!r} (expected one of {', '.join(REPORT_FORMATS)})")


__all__ = ["REPORT_FORMATS", "SARIF_SCHEMA", "SARIF_VERSION", "format_cycles", "format_dead"]
