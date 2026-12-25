"""Calling compiled HTTP and CLI tools."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any

from .model import ToolSpec
from .params import format_value
from .render import bind_parameters, missing_required
from .risk import assess, level_value, max_level


class ToolCallError(RuntimeError):
    pass


@dataclass
class HttpRequest:
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes | None = None

    def to_dict(self, redact: bool = True) -> dict:
        h = dict(self.headers)
        if redact and "Authorization" in h:
            h["Authorization"] = "Bearer ***"
        return {"method": self.method, "url": self.url, "headers": h,
                "body": self.body.decode("utf-8") if self.body else None}


def build_http_request(tool: ToolSpec, args: dict[str, Any], base_url: str | None = None) -> HttpRequest:
    if tool.kind != "http" or not tool.http:
        raise ToolCallError(f"{tool.name} is not an HTTP tool")
    values = bind_parameters(tool.parameters, args)
    missing = missing_required(tool.parameters, values)
    if missing:
        raise ToolCallError(f"missing required parameters: {', '.join(missing)}")
    base = (base_url or tool.http.get("base_url") or "").rstrip("/")
    if not base:
        raise ToolCallError("no base URL: pass base_url")
    scheme = urllib.parse.urlparse(base).scheme.lower()
    if scheme not in ("http", "https"):
        raise ToolCallError(f"unsupported URL scheme {scheme!r}; expected http or https")
    path = tool.http["path"]
    by_loc: dict[str, dict[str, Any]] = {"query": {}, "body": {}, "header": {}}
    for p in tool.parameters:
        if p.name not in values or values[p.name] is None:
            continue
        v = values[p.name]
        if p.location == "path":
            for raw in p.placeholders or ["{" + p.name + "}"]:
                path = path.replace(raw, urllib.parse.quote(format_value(v), safe=""))
        elif p.location in by_loc:
            by_loc[p.location][p.name] = v
    url = base + (path if path.startswith("/") else "/" + path)
    if by_loc["query"]:
        qparams = {k: ([format_value(x) for x in v] if isinstance(v, list) else format_value(v))
                   for k, v in by_loc["query"].items()}
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(qparams, doseq=True)
    headers = {"Accept": "application/json", "User-Agent": "knowledge-compiler"}
    token = by_loc["header"].pop("api_token", None)
    if token and tool.http.get("auth") == "bearer":
        headers["Authorization"] = f"Bearer {token}"
    for k, v in by_loc["header"].items():
        headers[k.replace("_", "-").title()] = format_value(v)
    body = None
    method = tool.http["method"].upper()
    if by_loc["body"] or method in ("POST", "PUT", "PATCH"):
        body = json.dumps(by_loc["body"]).encode("utf-8")
        headers["Content-Type"] = "application/json"
    return HttpRequest(method=method, url=url, headers=headers, body=body)


def call_http_tool(tool: ToolSpec, args: dict[str, Any], base_url: str | None = None, timeout: float = 30.0) -> dict[str, Any]:
    req = build_http_request(tool, args, base_url)
    r = urllib.request.Request(req.url, data=req.body, headers=req.headers, method=req.method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:  # noqa: S310 - user-chosen URL
            status = resp.status
            raw = resp.read()
            headers = dict(resp.headers)
    except urllib.error.HTTPError as e:
        status = e.code
        raw = e.read()
        headers = dict(e.headers or {})
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ToolCallError(f"HTTP request failed: {reason}") from e
    text = raw.decode("utf-8", errors="replace")
    try:
        body: Any = json.loads(text) if text.strip() else None
    except ValueError:
        body = text
    return {"request": req.to_dict(), "status": status, "ok": 200 <= status < 300, "headers": headers, "body": body}


def build_cli_argv(tool: ToolSpec, args: dict[str, Any]) -> list[str]:
    if tool.kind != "cli" or not tool.cli:
        raise ToolCallError(f"{tool.name} is not a CLI tool")
    values = bind_parameters(tool.parameters, args)
    missing = missing_required(tool.parameters, values)
    if missing:
        raise ToolCallError(f"missing required parameters: {', '.join(missing)}")
    cli = tool.cli
    argv = [cli["program"], *cli.get("subcommand", [])]
    defaults = {p.name: p.default for p in tool.parameters}
    for name, meta in cli.get("options", {}).items():
        if name not in values or values[name] is None:
            continue
        v = values[name]
        if v != defaults.get(name):
            if meta.get("takes_value"):
                vals = v if isinstance(v, list) else [v]
                for item in vals:
                    argv += [meta["flag"], format_value(item)]
            elif meta.get("negated"):
                if v is False:
                    argv.append(meta["flag"])
            elif v is True:
                argv.append(meta["flag"])
    for name in cli.get("positionals", []):
        v = values.get(name)
        if v is None:
            continue
        if isinstance(v, list):
            argv.extend(format_value(x) for x in v)
        else:
            argv.append(format_value(v))
    return argv


@dataclass
class CliResult:
    argv: list[str]
    returncode: int | None
    stdout: str
    stderr: str
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def call_cli_tool(tool: ToolSpec, args: dict[str, Any], timeout: float = 60.0, cwd: str | None = None,
                  allow_risk: bool = False) -> CliResult:
    argv = build_cli_argv(tool, args)
    level = max_level([tool.risk] + [f.level for f in assess(" ".join(argv))])
    if level_value(level) >= level_value("high") and not allow_risk:
        return CliResult(argv, None, "", "", f"refused: risk {level}; pass allow_risk to run")
    prog = argv[0]
    exe = sys.executable if prog.lower() in ("python", "python3", "py", "python.exe", "python3.exe") else shutil.which(prog)
    if not exe:
        return CliResult(argv, 127, "", "", f"command not found: {prog}")
    try:
        cp = subprocess.run([exe] + argv[1:], capture_output=True, timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return CliResult(argv, None, "", "", f"timeout after {timeout}s")
    except OSError as e:
        return CliResult(argv, None, "", "", f"failed to start {prog}: {e}")
    return CliResult(argv, cp.returncode, cp.stdout.decode("utf-8", "replace"), cp.stderr.decode("utf-8", "replace"))
