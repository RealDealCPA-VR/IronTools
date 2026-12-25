"""Static validation of compiled procedures and tools."""
from __future__ import annotations

import ast
import json
import re
import shutil
from dataclasses import asdict, dataclass, field
from typing import Any

from .model import Bundle, Procedure, ToolSpec
from .params import WELL_KNOWN_ENV, BindingError, canonical_name, find_placeholders, substitute
from .render import bind_parameters, missing_required
from .risk import level_value
from .shellutil import is_interactive, logical_lines, scan_features, split_chain, tokenize

SEVERITIES = ("error", "warning", "info")
_ASSIGN = re.compile(r"^(?:export\s+|declare\s+(?:-x\s+)?|local\s+|readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)=")
_DOLLAR_USE = re.compile(r"(?<![\\$])\$\{?([A-Za-z_][A-Za-z0-9_]*)")


@dataclass
class Issue:
    severity: str
    code: str
    message: str
    target: str = ""
    step: int | None = None
    line: int = 0

    def format(self) -> str:
        loc = self.target + (f" step {self.step}" if self.step is not None else "")
        return f"{self.severity.upper():7} {self.code} {loc}: {self.message}"


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    def add(self, severity: str, code: str, message: str, target: str = "", step: int | None = None, line: int = 0) -> None:
        self.issues.append(Issue(severity, code, message, target, step, line))

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "warning"]

    def ok(self, strict: bool = False) -> bool:
        return not self.errors and not (strict and self.warnings)

    def counts(self) -> dict[str, int]:
        return {s: sum(1 for i in self.issues if i.severity == s) for s in SEVERITIES}

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok(), "counts": self.counts(), "checked": self.checked,
                "issues": [asdict(i) for i in self.issues]}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def format_text(self, min_severity: str = "info") -> str:
        limit = SEVERITIES.index(min_severity)
        lines = [i.format() for i in sorted(self.issues, key=lambda i: (SEVERITIES.index(i.severity), i.target, i.step or 0))
                 if SEVERITIES.index(i.severity) <= limit]
        c = self.counts()
        lines.append(f"checked {len(self.checked)} item(s): {c['error']} error(s), {c['warning']} warning(s), {c['info']} info")
        return "\n".join(lines)


def _risk_severity(level: str) -> str | None:
    return {"critical": "error", "high": "warning", "medium": "info"}.get(level)


def validate_procedure(proc: Procedure, report: Report, bindings: dict[str, Any] | None = None,
                       check_commands: bool = False) -> None:
    t = proc.id
    report.checked.append(t)
    declared = {p.name for p in proc.parameters}
    # --- parameters --------------------------------------------------------------------
    for p in proc.parameters:
        undocumented = not p.documented and not p.description and p.default is None
        env_style = bool(p.placeholders) and all(ph.startswith("$") for ph in p.placeholders)
        if p.location == "declared-only":
            report.add("warning", "KC103", f"parameter {p.name!r} is documented but never used in a command", t)
        elif undocumented and env_style:
            # A bare shell variable that no step produces and no doc explains is most likely an
            # environment variable the author forgot to mention; it is treated as a parameter.
            report.add("warning", "KC131", f"variable {p.placeholders[0]} is never produced or documented; "
                                           "treating it as a required parameter", t)
        elif undocumented:
            report.add("info", "KC102", f"placeholder {', '.join(p.placeholders) or p.name} is not documented "
                                        "(no description, default or parameter table entry)", t)
    if bindings is not None:
        try:
            values = bind_parameters(proc.parameters, bindings)
        except BindingError as e:
            report.add("error", "KC104", str(e), t)
            values = dict(bindings)
        for name in missing_required(proc.parameters, values):
            report.add("error", "KC101", f"required parameter {name!r} is not bound", t)
    # --- steps ---------------------------------------------------------------------------
    executable = [s for s in proc.steps if s.commands]
    if not executable:
        report.add("warning", "KC143", "procedure has no executable steps", t)
    produced_at: dict[str, int] = {}
    for s in proc.steps:
        if s.captures:
            produced_at.setdefault(s.captures, s.index)
        for c in s.commands:
            if c.kind == "shell":
                for line, _ in logical_lines(c.code):
                    for _, seg in split_chain(line):
                        m = _ASSIGN.match(seg.strip())
                        if m:
                            produced_at.setdefault(canonical_name(m.group(1)), s.index)
    any_assert = False
    for s in proc.steps:
        if s.manual:
            report.add("info", "KC142", "manual step (no command to execute)", t, s.index, s.line)
            continue
        exps = s.all_expectations()
        if any(e.kind != "manual" for e in exps):
            any_assert = True
        else:
            report.add("info", "KC140", "step has no machine-checkable expected output", t, s.index, s.line)
        for e in exps:
            if e.kind == "regex":
                try:
                    re.compile(str(e.value))
                except re.error as err:
                    report.add("error", "KC144", f"invalid regex expectation {e.value!r}: {err}", t, s.index, s.line)
        level = s.risk
        sev = _risk_severity(level)
        if sev:
            rules = ", ".join(f"{f['rule']}: {f['message']}" for f in s.risk_findings if f["level"] == level)
            report.add(sev, "KC120", f"{level} risk ({rules})", t, s.index, s.line)
        for c in s.commands:
            if c.kind in ("write_file", "append_file"):
                path = c.path or ""
                if path.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", path) or ".." in path.replace("\\", "/").split("/"):
                    report.add("error", "KC151", f"file step writes outside the sandbox: {path!r}", t, s.index, c.line)
                continue
            if c.kind == "python":
                code, _ = substitute(c.code, {}, ("angle", "mustache", "bracket", "dollar_brace"))
                masked = re.sub(r"<[A-Za-z][\w.-]*>|\{\{[^}]+\}\}|\[your[-_ ][\w -]+\]", "PLACEHOLDER", code)
                try:
                    ast.parse(masked)
                except SyntaxError as err:
                    report.add("error", "KC112", f"python block does not parse: {err.msg} (line {err.lineno})", t, s.index, c.line)
                continue
            lang = (c.lang or "").lower()
            if lang in ("powershell", "ps1", "pwsh", "cmd", "bat", "batch"):
                report.add("info", "KC115", f"{lang} block runs only with --allow-shell on a host that has it", t, s.index, c.line)
                continue
            for line, off in logical_lines(c.code):
                try:
                    toks = tokenize(line)
                except ValueError as err:
                    report.add("error", "KC110", f"command does not tokenize ({err}): {line[:80]}", t, s.index, c.line + off)
                    continue
                feats = scan_features(line) - {"and", "sequence"}
                if feats:
                    report.add("warning" if feats & {"pipe", "redirect", "substitution", "heredoc", "subshell", "background", "or"} else "info",
                               "KC111", f"requires shell features ({', '.join(sorted(feats))}); runs only with --allow-shell: {line[:80]}",
                               t, s.index, c.line + off)
                if is_interactive(line):
                    report.add("warning", "KC113", f"interactive command will block without a TTY: {line[:80]}", t, s.index, c.line + off)
                if check_commands and toks:
                    prog = toks[0]
                    k = 0
                    while k < len(toks) and re.match(r"^[A-Za-z_]\w*=", toks[k]):
                        k += 1
                    prog = toks[k] if k < len(toks) else ""
                    if prog and prog not in ("echo", "cd", "export", "set", "unset", "pwd", "true", "false", "mkdir", "cat",
                                             "touch", "sleep", "python", "python3", "py", "pip", "pip3", "exit") \
                            and not find_placeholders(prog) and shutil.which(prog) is None:
                        report.add("info", "KC114", f"command not found on PATH: {prog}", t, s.index, c.line + off)
                for m in _DOLLAR_USE.finditer(line):
                    raw = m.group(1)
                    if raw in WELL_KNOWN_ENV:
                        continue
                    name = canonical_name(raw)
                    if name in declared:
                        continue
                    if name in produced_at:
                        if produced_at[name] > s.index:
                            report.add("error", "KC130", f"variable ${raw} is used before it is produced (step {produced_at[name]})",
                                       t, s.index, c.line + off)
                    else:
                        report.add("warning", "KC131", f"variable ${raw} is never produced or declared", t, s.index, c.line + off)
    if executable and not any_assert:
        report.add("warning", "KC141", "procedure has no expected-output assertions; runs can only check exit codes", t)
    if proc.confidence < 0.6:
        report.add("info", "KC150", f"low extraction confidence ({proc.confidence:.2f}); review the procedure", t)


def validate_tool(tool: ToolSpec, report: Report) -> None:
    t = tool.name
    report.checked.append(t)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tool.name):
        report.add("error", "KC170", "tool name is not a valid MCP/OpenAI function name", t)
    if tool.kind == "http" and tool.http:
        if not tool.http.get("base_url"):
            report.add("info", "KC160", "no base URL found in the document; pass --base-url when calling", t)
        path_params = {ph.name for ph in find_placeholders(tool.http.get("path", ""), ("path",))}
        declared = {p.name for p in tool.parameters if p.location == "path"}
        for missing in sorted(path_params - declared):
            report.add("error", "KC161", f"path parameter {missing!r} is not declared", t)
        undocumented = [p.name for p in tool.parameters if not p.documented and not p.description]
        if undocumented:
            report.add("info", "KC162", f"parameters without documentation: {', '.join(undocumented)}", t)
    if tool.kind == "cli" and tool.cli:
        if not tool.parameters:
            report.add("info", "KC163", "CLI tool has no documented arguments or options", t)
    sev = _risk_severity(tool.risk)
    if sev and tool.kind != "procedure":
        report.add(sev, "KC120", f"{tool.risk} risk tool", t)


def validate_bundle(bundle: Bundle, bindings: dict[str, Any] | None = None, check_commands: bool = False,
                    only: str | None = None) -> Report:
    report = Report()
    titles: dict[str, str] = {}
    for proc in bundle.procedures:
        if only and proc.id != only:
            continue
        key = proc.title.strip().lower()
        if key in titles:
            report.add("info", "KC152", f"duplicate procedure title (also {titles[key]})", proc.id)
        titles[key] = proc.id
        validate_procedure(proc, report, bindings, check_commands)
    for tool in bundle.tools:
        if only and tool.name != only:
            continue
        if tool.kind == "procedure":
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tool.name):
                report.add("error", "KC170", "tool name is not a valid MCP/OpenAI function name", tool.name)
            continue
        validate_tool(tool, report)
    if only and not report.checked:
        raise KeyError(f"no procedure or tool named {only!r}")
    return report


def risk_at_least(level: str, threshold: str) -> bool:
    return level_value(level) >= level_value(threshold)
