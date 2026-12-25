"""Remediation knowledge base, runbook generation/export and a safe step executor."""
from __future__ import annotations

import copy
import difflib
import importlib.util
import json
import locale
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .models import Cluster, ErrorEvent


# --------------------------------------------------------------------------------------
# data model
# --------------------------------------------------------------------------------------
@dataclass
class RetryPolicy:
    max_attempts: int = 5
    initial_delay: float = 1.0
    multiplier: float = 2.0
    max_delay: float = 60.0
    jitter: float = 0.1  # fraction of each delay added as random jitter (0 = deterministic)
    retry_on: list[str] = field(default_factory=list)
    respect_retry_after: bool = False

    def delays(self) -> list[float]:
        """Deterministic delay schedule (before jitter) between attempts."""
        out, d = [], self.initial_delay
        for _ in range(max(0, self.max_attempts - 1)):
            out.append(round(min(d, self.max_delay), 3))
            d *= self.multiplier
        return out

    def to_dict(self) -> dict[str, Any]:
        return {"max_attempts": self.max_attempts, "initial_delay": self.initial_delay,
                "multiplier": self.multiplier, "max_delay": self.max_delay, "jitter": self.jitter,
                "retry_on": self.retry_on, "respect_retry_after": self.respect_retry_after,
                "schedule": self.delays()}


@dataclass
class Step:
    kind: str  # diagnose | fix | verify
    title: str
    detail: str = ""
    command: str | None = None       # shell command for humans (never executed by the engine)
    code: str | None = None          # python snippet
    action: str | None = None        # built-in executor action
    params: dict[str, Any] = field(default_factory=dict)
    automatable: bool = False
    safe: bool = False
    retry: RetryPolicy | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind, "title": self.title, "detail": self.detail,
                             "automatable": self.automatable, "safe": self.safe}
        for k in ("command", "code", "action"):
            if getattr(self, k):
                d[k] = getattr(self, k)
        if self.params:
            d["params"] = self.params
        if self.retry:
            d["retry"] = self.retry.to_dict()
        return d


@dataclass
class Runbook:
    id: str
    title: str
    summary: str
    steps: list[Step]
    variables: dict[str, Any] = field(default_factory=dict)
    retry_policy: RetryPolicy | None = None
    references: list[str] = field(default_factory=list)
    fingerprint: str | None = None
    exc_type: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "title": self.title, "summary": self.summary,
                             "variables": self.variables, "steps": [s.to_dict() for s in self.steps]}
        if self.retry_policy:
            d["retry_policy"] = self.retry_policy.to_dict()
        if self.references:
            d["references"] = self.references
        for k in ("fingerprint", "exc_type", "message"):
            if getattr(self, k):
                d[k] = getattr(self, k)
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, default=str)

    def to_markdown(self) -> str:
        lines = [f"# Runbook: {self.title}", ""]
        if self.fingerprint:
            lines.append(f"**Cluster:** `{self.fingerprint}`  ")
        if self.exc_type:
            lines.append(f"**Failure:** `{self.exc_type}: {(self.message or '')[:200]}`  ")
        lines.append(f"**Class:** `{self.id}`")
        lines += ["", self.summary, ""]
        if self.variables:
            lines += ["## Extracted variables", "", "| name | value |", "|---|---|"]
            for k, v in sorted(self.variables.items()):
                cell = " ".join(str(v).split()).replace("|", "\\|")
                lines.append(f"| `{k}` | `{cell}` |")
            lines.append("")
        lines += ["## Steps", ""]
        for i, s in enumerate(self.steps, 1):
            flags = []
            if s.automatable:
                flags.append("automatable")
            if s.safe:
                flags.append("safe")
            flag = f" _({', '.join(flags)})_" if flags else ""
            lines.append(f"### {i}. [{s.kind}] {s.title}{flag}")
            lines.append("")
            if s.detail:
                lines += [s.detail, ""]
            if s.command:
                lines += ["```sh", s.command, "```", ""]
            if s.code:
                lines += ["```python", s.code.rstrip(), "```", ""]
            if s.action:
                lines += [f"Executor action: `{s.action}` with `{json.dumps(s.params, default=str)}`", ""]
            if s.retry:
                lines += [f"Retry: up to {s.retry.max_attempts} attempts, delays {s.retry.delays()} s", ""]
        if self.retry_policy:
            rp = self.retry_policy
            lines += ["## Retry / backoff policy", "",
                      f"- max attempts: {rp.max_attempts}",
                      f"- initial delay: {rp.initial_delay}s, multiplier ×{rp.multiplier}, cap {rp.max_delay}s, jitter {int(rp.jitter * 100)}%",
                      f"- schedule: {rp.delays()}",
                      f"- retry on: {', '.join(rp.retry_on) or 'n/a'}",
                      f"- honour `Retry-After`: {'yes' if rp.respect_retry_after else 'no'}", ""]
        if self.references:
            lines += ["## References", ""] + [f"- {r}" for r in self.references] + [""]
        return "\n".join(lines)


# --------------------------------------------------------------------------------------
# classification + variable extraction
# --------------------------------------------------------------------------------------
@dataclass
class FailureClass:
    id: str
    title: str
    types: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    statuses: tuple[int, ...] = ()
    tags: tuple[str, ...] = ()
    severity: str = "medium"


# Order = priority: more specific classes first.
FAILURE_CLASSES: list[FailureClass] = [
    FailureClass("disk_full", "Disk full", (), (r"No space left on device", r"\bENOSPC\b", r"\[Errno 28\]",
                 r"disk (?:is )?full", r"not enough space on the disk", r"DiskFull", r"quota exceeded"),
                 tags=("storage", "infra"), severity="critical"),
    FailureClass("memory_error", "Out of memory", ("MemoryError", "OutOfMemoryError"),
                 (r"out of memory", r"Cannot allocate memory", r"\bOOM\b", r"OOMKilled", r"\[Errno 12\]",
                  r"MemoryError"), tags=("resources", "infra"), severity="critical"),
    FailureClass("auth_expired", "Authentication expired or rejected",
                 ("AuthenticationError", "ExpiredSignatureError", "InvalidTokenError", "Unauthorized",
                  "TokenExpiredError", "InvalidGrantError", "NotAuthenticated"),
                 (r"\b401\b", r"Unauthori[sz]ed", r"token (?:has )?expired", r"expired token", r"invalid_grant",
                  r"invalid[_ ]token", r"Signature has expired", r"credentials? (?:have |has )?expired",
                  r"authentication failed"), statuses=(401,), tags=("auth", "security"), severity="high"),
    FailureClass("http_429", "Rate limited (HTTP 429)", ("RateLimitError", "TooManyRequests", "RateLimitExceeded"),
                 (r"\b429\b", r"Too Many Requests", r"rate[ -]?limit", r"throttl"), statuses=(429,),
                 tags=("http", "rate-limit", "transient"), severity="medium"),
    FailureClass("http_5xx", "Upstream server error (HTTP 5xx)", ("InternalServerError", "ServiceUnavailable",
                 "BadGateway", "ServerError"),
                 (r"\b50[0-4]\b.*(?:Error|error|Server|Gateway|Unavailable|status)",
                  r"(?:status|code|HTTP)\s*[:=]?\s*5\d\d\b", r"\b5\d\d (?:Server Error|Internal|Bad Gateway|Service Unavailable|Gateway Timeout)",
                  r"Internal Server Error", r"Bad Gateway", r"Service Unavailable", r"Gateway Time-?out",
                  r"upstream (?:returned|responded with) 5\d\d"),
                 statuses=(500, 501, 502, 503, 504), tags=("http", "upstream", "transient"), severity="high"),
    FailureClass("timeout", "Timeout", ("TimeoutError", "timeout", "ReadTimeout", "ConnectTimeout", "Timeout",
                 "TimeoutExpired", "CancelledError", "ReadTimeoutError", "ConnectTimeoutError", "DeadlineExceeded"),
                 (r"timed? ?out", r"deadline exceeded", r"\bETIMEDOUT\b", r"Timeout"),
                 statuses=(408,), tags=("latency", "transient"), severity="medium"),
    FailureClass("connection_error", "Connection failure", ("ConnectionError", "ConnectionRefusedError",
                 "ConnectionResetError", "ConnectionAbortedError", "URLError", "MaxRetryError",
                 "NewConnectionError", "gaierror", "ClientConnectorError", "RemoteDisconnected",
                 "BrokenPipeError", "ProtocolError"),
                 (r"Connection refused", r"Connection reset", r"Name or service not known", r"nodename nor servname",
                  r"getaddrinfo failed", r"Failed to establish a new connection", r"\bECONNREFUSED\b",
                  r"\bECONNRESET\b", r"No route to host", r"Network is unreachable", r"Temporary failure in name resolution"),
                 tags=("network", "transient"), severity="high"),
    FailureClass("permission_denied", "Permission denied", ("PermissionError", "AccessDenied", "Forbidden"),
                 (r"Permission denied", r"\[Errno 13\]", r"\bEACCES\b", r"Access is denied", r"\bEPERM\b",
                  r"Operation not permitted", r"\b403\b.*Forbidden"), statuses=(403,),
                 tags=("filesystem", "security"), severity="high"),
    FailureClass("file_not_found", "File not found", ("FileNotFoundError", "NoSuchFile", "NotFoundError"),
                 (r"No such file or directory", r"\[Errno 2\]", r"\bENOENT\b", r"cannot find the (?:file|path) specified",
                  r"does not exist"), tags=("filesystem", "config"), severity="medium"),
    FailureClass("unicode_decode", "Text encoding error", ("UnicodeDecodeError", "UnicodeEncodeError", "UnicodeError"),
                 (r"codec can't (?:decode|encode)", r"invalid (?:start|continuation) byte", r"illegal multibyte"),
                 tags=("data", "encoding"), severity="medium"),
    FailureClass("json_decode", "Malformed JSON", ("JSONDecodeError",),
                 (r"Expecting (?:value|property name|',' delimiter|':' delimiter)", r"Unterminated string",
                  r"Extra data: line", r"Invalid control character", r"Invalid JSON"),
                 tags=("data", "parsing"), severity="medium"),
    FailureClass("schema_drift", "Missing key / schema drift", ("KeyError", "ValidationError", "SchemaError",
                 "MissingFieldError"),
                 (r"missing (?:required )?(?:field|key|property)", r"required property", r"field required",
                  r"unexpected (?:field|key)", r"schema"), tags=("data", "schema"), severity="medium"),
    FailureClass("import_error", "Import / dependency error", ("ImportError", "ModuleNotFoundError"),
                 (r"No module named", r"cannot import name", r"DLL load failed", r"undefined symbol"),
                 tags=("dependencies", "deploy"), severity="high"),
]
CLASS_BY_ID = {c.id: c for c in FAILURE_CLASSES}
_STATUS_RE = re.compile(r"(?:status(?:_code)?|code|HTTP(?:/\d\.\d)?)\s*[:=]?\s*\(?(\d{3})\b|\b(\d{3}) (?:Client|Server) Error")


def _short(t: str) -> str:
    return t.rsplit(".", 1)[-1]


def http_status(event: ErrorEvent) -> int | None:
    for key in ("status_code", "status", "http_status", "statusCode"):
        v = event.context.get(key)
        if (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, str) and v.isdigit()):
            return int(v)
    m = _STATUS_RE.search(event.message)
    if m:
        return int(m.group(1) or m.group(2))
    return None


def classify(event: ErrorEvent) -> FailureClass | None:
    """Pick the knowledge-base class for an event (checks the exception chain too)."""
    status = http_status(event)
    excs = [event.exception, *reversed(event.chain)]
    texts = [f"{e.exc_type}: {e.message}" for e in excs] + [str(event.context.get("log_message", ""))]
    for fc in FAILURE_CLASSES:
        if status is not None and status in fc.statuses:
            return fc
    for fc in FAILURE_CLASSES:
        for e in excs:
            if _short(e.exc_type) in fc.types or e.exc_type in fc.types:
                # Generic OSError subclasses are refined by message patterns of more specific classes.
                return _refine(fc, texts)
        for pat in fc.patterns:
            if any(re.search(pat, t, re.IGNORECASE) for t in texts):
                return fc
    return None


def _refine(fc: FailureClass, texts: list[str]) -> FailureClass:
    # e.g. "OSError: [Errno 28] No space left" is already handled by pattern order; a
    # PermissionError that is really an expired token stays a permission error.
    for cand in FAILURE_CLASSES[: FAILURE_CLASSES.index(fc)]:
        if cand.id in ("disk_full", "memory_error") and any(
            re.search(p, t, re.IGNORECASE) for p in cand.patterns for t in texts
        ):
            return cand
    return fc


_QUOTED = r"""['"]([^'"]+)['"]"""


def _extract_from_exc(exc_type: str, msg: str, v: dict[str, Any]) -> None:
    if "path" not in v:
        m = re.search(r"(?:No such file or directory|Permission denied|Is a directory|Not a directory|"
                      r"cannot find the (?:file|path) specified|No space left on device)[^:]*:\s*" + _QUOTED, msg)
        if m:
            v["path"] = m.group(1)
    if "path" not in v:
        m = re.search(r"((?:[A-Za-z]:\\|/)[^\s'\"]+)", msg)
        if m and not msg.startswith("http"):
            cand = m.group(1).rstrip(".,;)")
            if not re.match(r"^/\d", cand) and "://" not in msg[max(0, m.start() - 3): m.start() + 1]:
                v["path"] = cand
    if "module" not in v:
        m = re.search(r"No module named " + _QUOTED, msg)
        if m:
            v["module"] = m.group(1)
            v["package"] = m.group(1).split(".")[0]
    if "name" not in v:
        m = re.search(r"cannot import name " + _QUOTED + r"(?: from " + _QUOTED + r")?", msg)
        if m:
            v["name"] = m.group(1)
            if m.group(2):
                v.setdefault("module", m.group(2))
                v.setdefault("package", m.group(2).split(".")[0])
    if "key" not in v and _short(exc_type) == "KeyError":
        m = re.match(r"^\s*" + _QUOTED + r"\s*$", msg) or re.match(r"^\s*(\S+)\s*$", msg)
        if m:
            v["key"] = m.group(1)
    if "key" not in v:
        m = re.search(r"(?:missing (?:required )?(?:field|key|property)|field required)[:\s]+" + _QUOTED, msg, re.I)
        if m:
            v["key"] = m.group(1)
    if "url" not in v:
        m = re.search(r"\b(https?://[^\s'\"<>)]+)", msg)
        if m:
            url = m.group(1).rstrip(".,;")
            v["url"] = url
            hm = re.match(r"https?://([^/:]+)(?::(\d+))?", url)
            if hm:
                v.setdefault("host", hm.group(1))
                v.setdefault("port", int(hm.group(2)) if hm.group(2) else (443 if url.startswith("https") else 80))
    m = re.search(r"host=" + _QUOTED + r"(?:,\s*port=(\d+))?", msg)
    if m:
        v.setdefault("host", m.group(1))
        if m.group(2):
            v.setdefault("port", int(m.group(2)))
    m = re.search(r"\b((?:\d{1,3}\.){3}\d{1,3}):(\d{2,5})\b", msg)
    if m:
        v.setdefault("host", m.group(1))
        v.setdefault("port", int(m.group(2)))
    if "retry_after" not in v:
        m = re.search(r"Retry-After[:=]\s*(\d+)", msg, re.I) or re.search(r"retry after (\d+)", msg, re.I)
        if m:
            v["retry_after"] = int(m.group(1))
    if "encoding" not in v:
        m = re.search(r"'([\w-]+)' codec can't (?:decode|encode)", msg)
        if m:
            v["encoding"] = m.group(1)
    if "position" not in v:
        m = re.search(r"position (\d+)", msg)
        if m:
            v["position"] = int(m.group(1))
    if "line" not in v:
        m = re.search(r"line (\d+) column (\d+) \(char (\d+)\)", msg)
        if m:
            v["line"], v["column"], v["char"] = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if "timeout_s" not in v:
        m = re.search(r"(?:after|timeout(?: of)?|timed out after)\s*=?\s*(\d+(?:\.\d+)?)\s*(ms|s|sec|seconds)?", msg, re.I)
        if m:
            val = float(m.group(1))
            v["timeout_s"] = val / 1000.0 if (m.group(2) or "").lower() == "ms" else val


def extract_variables(event: ErrorEvent) -> dict[str, Any]:
    """Pull useful parameters (path, module, key, url, host, port, ...) out of the failure."""
    v: dict[str, Any] = {}
    _extract_from_exc(event.exc_type, event.message, v)
    for cause in reversed(event.chain):
        _extract_from_exc(cause.exc_type, cause.message, v)
    args = event.context.get("args")
    for key in ("path", "file", "filename", "filepath"):
        if "path" not in v and isinstance(args, dict) and args.get(key):
            v["path"] = str(args[key])
    if "url" not in v:
        ctx_url = event.context.get("url") or (args.get("url") if isinstance(args, dict) else None)
        if ctx_url:
            m = re.search(r"\b(https?://[^\s'\"<>)]+)", str(ctx_url))
            if m:
                url = m.group(1).rstrip(".,;")
                v["url"] = url
                hm = re.match(r"https?://([^/:]+)(?::(\d+))?", url)
                if hm:
                    v.setdefault("host", hm.group(1))
                    v.setdefault("port", int(hm.group(2)) if hm.group(2) else (443 if url.startswith("https") else 80))
    status = http_status(event)
    if status:
        v["status"] = status
    if event.context.get("tool"):
        v["tool"] = event.context["tool"]
    if event.frames:
        inner = event.frames[-1]
        v["where"] = f"{inner.filename}:{inner.lineno} in {inner.function}"
    return v


# --------------------------------------------------------------------------------------
# knowledge base
# --------------------------------------------------------------------------------------
RETRY_SNIPPET = '''import random, time

def with_backoff(fn, *, attempts={attempts}, initial={initial}, multiplier={multiplier}, cap={cap},
                 jitter={jitter}, retry_on=({retry_on})):
    delay = initial
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except retry_on as exc:
            if attempt == attempts:
                raise
            retry_after = getattr(getattr(exc, "response", None), "headers", {{}}).get("Retry-After")
            wait = float(retry_after) if retry_after else min(delay, cap)
            time.sleep(wait * (1 + random.uniform(0, jitter)))
            delay *= multiplier
'''


def _retry_code(rp: RetryPolicy, exc_names: str) -> str:
    return RETRY_SNIPPET.format(attempts=rp.max_attempts, initial=rp.initial_delay, multiplier=rp.multiplier,
                                cap=rp.max_delay, jitter=rp.jitter, retry_on=exc_names)


def _kb() -> dict[str, Callable[[dict[str, Any]], Runbook]]:
    def file_not_found(v: dict[str, Any]) -> Runbook:
        return Runbook("file_not_found", "File not found",
                       "A file or directory the code expected was missing at runtime. Usually a wrong relative "
                       "path / working directory, a file not yet produced by an upstream step, or a typo in config.",
                       [Step("diagnose", "Check whether the path exists", "Confirm the exact path the code used.",
                             command='ls -la "{path}"', action="path_exists", params={"path": "{path}"},
                             automatable=True, safe=True),
                        Step("diagnose", "Find the nearest existing parent and similar names",
                             "Typos and wrong working directories show up as near-miss names.",
                             action="nearest_parent", params={"path": "{path}"}, automatable=True, safe=True),
                        Step("diagnose", "Check the working directory",
                             "Relative paths resolve against the process cwd, not the script location.",
                             code="import os; print(os.getcwd())", action="python_info", automatable=True, safe=True),
                        Step("fix", "Resolve paths relative to a known root and fail early with a clear message",
                             code='from pathlib import Path\nROOT = Path(__file__).resolve().parent\n'
                                  'path = (ROOT / "{path}").resolve()\nif not path.exists():\n'
                                  '    raise SystemExit(f"required input missing: {{path}}")'),
                        Step("fix", "If the file is produced upstream, add an explicit dependency/wait",
                             "Make the producing step a prerequisite instead of racing it."),
                        Step("verify", "Re-run the failing step and the generated regression test",
                             command="python -m pytest -q", automatable=False)])

    def permission_denied(v: dict[str, Any]) -> Runbook:
        return Runbook("permission_denied", "Permission denied",
                       "The process lacked rights to read, write or execute a resource (file, directory, socket) "
                       "or the file is locked by another process (common on Windows).",
                       [Step("diagnose", "Inspect access rights for the current user",
                             command='ls -ld "{path}"; id', action="check_access", params={"path": "{path}"},
                             automatable=True, safe=True),
                        Step("diagnose", "Check for another process holding the file (Windows locks)",
                             command='lsof "{path}"  # or: handle.exe "{path}" on Windows'),
                        Step("fix", "Write to a directory the service owns",
                             "Prefer a per-user cache/temp dir over shared system paths.",
                             code="import tempfile; out_dir = tempfile.mkdtemp(prefix='app-')"),
                        Step("fix", "Grant the minimal permission needed",
                             command='chmod u+rw "{path}"  # review before running; never chmod 777'),
                        Step("verify", "Repeat the operation as the service user",
                             action="check_access", params={"path": "{path}"}, automatable=True, safe=True)])

    def timeout(v: dict[str, Any]) -> Runbook:
        rp = RetryPolicy(max_attempts=4, initial_delay=1.0, multiplier=2.0, max_delay=30.0, jitter=0.2,
                         retry_on=["TimeoutError", "ReadTimeout", "ConnectTimeout"])
        return Runbook("timeout", "Operation timed out",
                       "An operation exceeded its deadline. Distinguish a slow-but-healthy dependency (raise the "
                       "timeout, add retries) from a hung one (fix the dependency, add a circuit breaker).",
                       [Step("diagnose", "Probe the dependency's reachability and latency",
                             action="tcp_probe", params={"host": "{host}", "port": "{port}", "timeout": 3},
                             automatable=True, safe=True),
                        Step("diagnose", "Compare the configured timeout with observed latency",
                             "Look at p95/p99 latency of the call; a timeout below p99 guarantees failures."),
                        Step("fix", "Retry idempotent calls with exponential backoff and jitter",
                             code=_retry_code(rp, "TimeoutError,"), retry=rp),
                        Step("fix", "Set explicit connect and read timeouts",
                             code="requests.get(url, timeout=(3.05, 30))  # (connect, read)"),
                        Step("verify", "Re-run under load and confirm the error rate drops",
                             automatable=False)], retry_policy=rp)

    def connection_error(v: dict[str, Any]) -> Runbook:
        rp = RetryPolicy(max_attempts=5, initial_delay=0.5, multiplier=2.0, max_delay=20.0, jitter=0.2,
                         retry_on=["ConnectionError", "ConnectionResetError", "ConnectionRefusedError"])
        return Runbook("connection_error", "Connection failure",
                       "The client could not establish or keep a connection: service down, wrong host/port, DNS "
                       "failure, firewall, or connection reset by a proxy/load balancer.",
                       [Step("diagnose", "Resolve the host name",
                             command="nslookup {host}", action="dns_lookup", params={"host": "{host}"},
                             automatable=True, safe=True),
                        Step("diagnose", "Check the port is accepting connections",
                             command="nc -vz {host} {port}", action="tcp_probe",
                             params={"host": "{host}", "port": "{port}", "timeout": 3}, automatable=True, safe=True),
                        Step("diagnose", "Check proxy / environment configuration",
                             action="env_present", params={"names": ["HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"]},
                             automatable=True, safe=True),
                        Step("fix", "Retry with backoff for transient resets",
                             code=_retry_code(rp, "ConnectionError,"), retry=rp),
                        Step("fix", "Fix the endpoint configuration (host, port, scheme) if resolution/probe fails"),
                        Step("verify", "Probe again and re-run the failing call",
                             action="tcp_probe", params={"host": "{host}", "port": "{port}", "timeout": 3},
                             automatable=True, safe=True)], retry_policy=rp)

    def http_429(v: dict[str, Any]) -> Runbook:
        rp = RetryPolicy(max_attempts=6, initial_delay=2.0, multiplier=2.0, max_delay=120.0, jitter=0.25,
                         retry_on=["429"], respect_retry_after=True)
        return Runbook("http_429", "Rate limited (HTTP 429)",
                       "The upstream API rejected requests because the client exceeded its quota or rate. Back "
                       "off (honouring Retry-After), reduce concurrency, and batch or cache requests.",
                       [Step("diagnose", "Read the rate-limit headers of a failing response",
                             "Look at Retry-After, X-RateLimit-Remaining and X-RateLimit-Reset."),
                        Step("diagnose", "Measure request rate and concurrency against the published limit"),
                        Step("fix", "Retry with exponential backoff honouring Retry-After",
                             code=_retry_code(rp, "HTTPError,"), retry=rp),
                        Step("fix", "Add a client-side token-bucket limiter",
                             code="import threading, time\n\nclass TokenBucket:\n    def __init__(self, rate, burst):\n"
                                  "        self.rate, self.tokens, self.burst = rate, burst, burst\n"
                                  "        self.t = time.monotonic(); self.lock = threading.Lock()\n\n"
                                  "    def take(self):\n        with self.lock:\n            now = time.monotonic()\n"
                                  "            self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)\n"
                                  "            self.t = now\n            if self.tokens < 1:\n"
                                  "                time.sleep((1 - self.tokens) / self.rate); self.tokens = 1\n"
                                  "            self.tokens -= 1\n"),
                        Step("verify", "Confirm 429 rate falls to zero over a full window", automatable=False)],
                       retry_policy=rp)

    def http_5xx(v: dict[str, Any]) -> Runbook:
        rp = RetryPolicy(max_attempts=4, initial_delay=1.0, multiplier=3.0, max_delay=60.0, jitter=0.2,
                         retry_on=["500", "502", "503", "504"])
        return Runbook("http_5xx", "Upstream server error (HTTP 5xx)",
                       "The upstream service failed. 502/503/504 are usually transient (deploys, overload); a "
                       "persistent 500 for a specific request usually means the request triggers a server bug.",
                       [Step("diagnose", "Check upstream health / status page",
                             action="tcp_probe", params={"host": "{host}", "port": "{port}", "timeout": 3},
                             automatable=True, safe=True),
                        Step("diagnose", "Check whether failures correlate with one request shape",
                             "If one payload always fails it is not transient: capture it for the vendor."),
                        Step("fix", "Retry idempotent requests with backoff; add a circuit breaker",
                             code=_retry_code(rp, "HTTPError,"), retry=rp),
                        Step("fix", "Degrade gracefully (cached/stale data, queue for later)"),
                        Step("verify", "Watch the cluster's trend after the change", automatable=False)],
                       retry_policy=rp)

    def json_decode(v: dict[str, Any]) -> Runbook:
        return Runbook("json_decode", "Malformed JSON",
                       "Input that should be JSON was empty, truncated, HTML (an error page), or contained "
                       "invalid syntax. 'Expecting value: line 1 column 1 (char 0)' almost always means empty "
                       "or non-JSON input.",
                       [Step("diagnose", "Validate the file and locate the syntax error",
                             action="json_validate", params={"path": "{path}"}, automatable=True, safe=True),
                        Step("diagnose", "Log the raw payload head and content-type before parsing",
                             code="log.debug('payload[:200]=%r content-type=%s', raw[:200], resp.headers.get('content-type'))"),
                        Step("fix", "Guard parsing and surface a useful error",
                             code="import json\ntry:\n    data = json.loads(raw)\nexcept json.JSONDecodeError as exc:\n"
                                  "    raise ValueError(f'invalid JSON at {exc.lineno}:{exc.colno}: {raw[:80]!r}') from exc"),
                        Step("fix", "Check HTTP status / content-type before decoding responses"),
                        Step("verify", "Run the regression test with the captured payload", automatable=False)])

    def schema_drift(v: dict[str, Any]) -> Runbook:
        return Runbook("schema_drift", "Missing key / schema drift",
                       "A record lacked a field the code assumed (KeyError) or failed validation. Usually the "
                       "producer changed its schema, the field is optional, or casing/renaming drifted.",
                       [Step("diagnose", "Inspect a failing record's actual keys",
                             code="print(sorted(record.keys()))  # compare with the expected schema"),
                        Step("diagnose", "Diff the producer's current schema against the consumer's expectation"),
                        Step("fix", "Validate records at the boundary and handle optional fields explicitly",
                             code="value = record.get('{key}')\nif value is None:\n"
                                  "    raise ValueError(f\"record missing '{key}': keys={{sorted(record)}}\")"),
                        Step("fix", "Version the schema / add a contract test with the producer"),
                        Step("verify", "Replay recent records through the validator", automatable=False)])

    def unicode_decode(v: dict[str, Any]) -> Runbook:
        return Runbook("unicode_decode", "Text encoding error",
                       "Bytes were decoded with the wrong codec (often UTF-8 vs cp1252/latin-1, or a UTF-16 BOM). "
                       "Platform default encodings differ (Windows uses the ANSI code page).",
                       [Step("diagnose", "Detect the file's actual encoding",
                             action="detect_encoding", params={"path": "{path}"}, automatable=True, safe=True),
                        Step("diagnose", "Check the platform default encoding", action="python_info",
                             automatable=True, safe=True),
                        Step("fix", "Always pass an explicit encoding",
                             code="text = Path(p).read_text(encoding='utf-8', errors='strict')  # or the detected codec"),
                        Step("fix", "For untrusted input, decode with errors='replace' and log the offset"),
                        Step("verify", "Re-read the failing file with the chosen encoding", automatable=False)])

    def memory_error(v: dict[str, Any]) -> Runbook:
        return Runbook("memory_error", "Out of memory",
                       "The process exhausted available memory: unbounded data loaded at once, a leak, or a "
                       "container limit set too low.",
                       [Step("diagnose", "Check available system memory", action="memory_info",
                             automatable=True, safe=True),
                        Step("diagnose", "Profile peak memory of the failing step",
                             code="import tracemalloc; tracemalloc.start(); ...; print(tracemalloc.get_traced_memory())"),
                        Step("fix", "Stream / chunk the data instead of loading it whole",
                             code="for chunk in iter(lambda: f.read(1 << 20), b''):\n    process(chunk)"),
                        Step("fix", "Raise the container/VM memory limit only after bounding the workload"),
                        Step("verify", "Re-run with the largest known input and watch peak RSS", automatable=False)])

    def disk_full(v: dict[str, Any]) -> Runbook:
        return Runbook("disk_full", "Disk full",
                       "A write failed because the filesystem (or a quota) ran out of space.",
                       [Step("diagnose", "Check free space on the affected filesystem",
                             command='df -h "{path}"', action="disk_usage", params={"path": "{path}"},
                             automatable=True, safe=True),
                        Step("diagnose", "Find the largest directories", command='du -xh --max-depth=2 / | sort -h | tail -20'),
                        Step("fix", "Rotate/compress logs and purge temp files (review before deleting)",
                             command="find /var/log -name '*.log' -size +100M  # inspect, then rotate"),
                        Step("fix", "Add free-space checks before large writes",
                             code="import shutil\nif shutil.disk_usage(target_dir).free < needed_bytes:\n"
                                  "    raise RuntimeError('not enough disk space')"),
                        Step("verify", "Confirm free space and re-run the write",
                             action="disk_usage", params={"path": "{path}"}, automatable=True, safe=True)])

    def import_error(v: dict[str, Any]) -> Runbook:
        return Runbook("import_error", "Import / dependency error",
                       "A module could not be imported: not installed in this environment, wrong interpreter / "
                       "virtualenv, a version without the requested name, or a circular import.",
                       [Step("diagnose", "Check whether the module is importable from this interpreter",
                             action="check_import", params={"module": "{module}"}, automatable=True, safe=True),
                        Step("diagnose", "Confirm which interpreter/environment is running",
                             command="python -c \"import sys; print(sys.executable)\"", action="python_info",
                             automatable=True, safe=True),
                        Step("fix", "Install / pin the dependency in the project's requirements",
                             command="python -m pip install {package}  # then pin it in requirements/pyproject"),
                        Step("fix", "For 'cannot import name', check the installed version's API",
                             command="python -m pip show {package}"),
                        Step("verify", "Import again", action="check_import", params={"module": "{module}"},
                             automatable=True, safe=True)])

    def auth_expired(v: dict[str, Any]) -> Runbook:
        return Runbook("auth_expired", "Authentication expired or rejected",
                       "Credentials were missing, expired or revoked (HTTP 401, expired JWT, invalid_grant). "
                       "Long-running jobs commonly outlive short-lived access tokens.",
                       [Step("diagnose", "Check that credential environment variables are present (values are not read)",
                             action="env_present", params={"names": ["API_TOKEN", "ACCESS_TOKEN", "OAUTH_CLIENT_ID"]},
                             automatable=True, safe=True),
                        Step("diagnose", "Decode the token's expiry claim (without verifying) to confirm expiry"),
                        Step("fix", "Refresh tokens proactively before expiry and retry once on 401",
                             code="if resp.status_code == 401:\n    token = refresh_token()\n    resp = send(request, token)"),
                        Step("fix", "Rotate the credential if it was revoked; never log token values"),
                        Step("verify", "Make one authenticated call with the refreshed credential", automatable=False)])

    return {"file_not_found": file_not_found, "permission_denied": permission_denied, "timeout": timeout,
            "connection_error": connection_error, "http_429": http_429, "http_5xx": http_5xx,
            "json_decode": json_decode, "schema_drift": schema_drift, "unicode_decode": unicode_decode,
            "memory_error": memory_error, "disk_full": disk_full, "import_error": import_error,
            "auth_expired": auth_expired}


KNOWLEDGE_BASE = _kb()


def generic_runbook() -> Runbook:
    return Runbook("generic", "Unclassified failure",
                   "No knowledge-base entry matched. Use the captured traceback and context to reproduce it.",
                   [Step("diagnose", "Read the innermost project frame and the exception message"),
                    Step("diagnose", "Check whether the cluster is new or rising (exception-engine show)"),
                    Step("fix", "Reproduce with the generated regression test, then fix the root cause",
                         command="irontools-exception-engine gen-tests {fingerprint} --out tests/regressions"),
                    Step("verify", "Run the regression test", command="python -m pytest tests/regressions -q")])


def _escape_py_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("'", "\\'").replace("\r", "\\r").replace("\n", "\\n")


def _fill(value: Any, variables: dict[str, Any], *, escape_code: bool = False) -> Any:
    if isinstance(value, str):
        def rep(m: re.Match[str]) -> str:
            k = m.group(1)
            if k not in variables:
                return m.group(0)
            s = str(variables[k])
            return _escape_py_str(s) if escape_code else s
        return re.sub(r"(?<!\{)\{(\w+)\}(?!\})", rep, value)
    if isinstance(value, list):
        return [_fill(x, variables, escape_code=escape_code) for x in value]
    if isinstance(value, dict):
        return {k: _fill(x, variables, escape_code=escape_code) for k, x in value.items()}
    return value


def build_runbook(target: ErrorEvent | Cluster, class_id: str | None = None) -> Runbook:
    """Build a runbook for an event or cluster with variables substituted into the steps."""
    if isinstance(target, Cluster):
        if not target.examples:
            raise ValueError("cluster has no example occurrences")
        event = target.examples[0]
        fingerprint = target.fingerprint
    else:
        event = target
        fingerprint = event.fingerprint or None
    if class_id is not None and class_id != "generic" and class_id not in KNOWLEDGE_BASE:
        raise ValueError(f"unknown remediation class {class_id!r}; expected one of {sorted(KNOWLEDGE_BASE)}")
    if class_id is None:
        fc = classify(event)
        class_id = fc.id if fc else None
    variables = extract_variables(event)
    if fingerprint:
        variables.setdefault("fingerprint", fingerprint)
    factory = KNOWLEDGE_BASE.get(class_id or "")
    rb = factory(variables) if factory else generic_runbook()
    rb = copy.deepcopy(rb)
    for step in rb.steps:
        step.command = _fill(step.command, variables) if step.command else None
        step.code = step.code.replace("{{", "\x00").replace("}}", "\x01") if step.code else None
        if step.code:
            step.code = _fill(step.code, variables, escape_code=True).replace("\x00", "{").replace("\x01", "}")
        step.params = _fill(step.params, variables)
    rb.variables = variables
    rb.fingerprint = fingerprint
    rb.exc_type = event.exc_type
    rb.message = event.message
    return rb


# --------------------------------------------------------------------------------------
# safe executor
# --------------------------------------------------------------------------------------
@dataclass
class StepResult:
    index: int
    title: str
    status: str  # planned | ok | failed | skipped
    reason: str = ""
    output: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "title": self.title, "status": self.status, "reason": self.reason,
                "output": self.output}


def _unresolved(params: Any) -> list[str]:
    text = json.dumps(params, default=str)
    return sorted(set(re.findall(r"(?<!\{)\{(\w+)\}(?!\})", text)))


def _act_path_exists(p: dict[str, Any]) -> dict[str, Any]:
    path = Path(p["path"]).expanduser()
    return {"path": str(path), "exists": path.exists(), "is_file": path.is_file(), "is_dir": path.is_dir()}


def _nearest_existing(path: Path) -> Path | None:
    cur = path
    for _ in range(64):
        if cur.exists():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent
    return None


def _act_nearest_parent(p: dict[str, Any]) -> dict[str, Any]:
    path = Path(p["path"]).expanduser()
    parent = _nearest_existing(path.parent if not path.exists() else path)
    out: dict[str, Any] = {"path": str(path), "nearest_existing": str(parent) if parent else None}
    if parent and parent.is_dir():
        try:
            names = sorted(x.name for x in parent.iterdir())[:2000]
        except OSError as exc:
            out["error"] = str(exc)
            names = []
        missing = path.relative_to(parent).parts[0] if parent in path.parents else path.name
        out["missing_component"] = missing
        out["similar"] = difflib.get_close_matches(missing, names, n=5, cutoff=0.5)
    return out


def _act_check_access(p: dict[str, Any]) -> dict[str, Any]:
    path = Path(p["path"]).expanduser()
    target = path if path.exists() else _nearest_existing(path)
    if target is None:
        return {"path": str(path), "exists": False}
    return {"path": str(path), "checked": str(target), "exists": path.exists(),
            "readable": os.access(target, os.R_OK), "writable": os.access(target, os.W_OK),
            "executable": os.access(target, os.X_OK)}


def _act_disk_usage(p: dict[str, Any]) -> dict[str, Any]:
    path = Path(p.get("path") or ".").expanduser()
    target = _nearest_existing(path) or Path.cwd()
    du = shutil.disk_usage(target)
    return {"checked": str(target), "total_gb": round(du.total / 1e9, 2), "free_gb": round(du.free / 1e9, 2),
            "used_pct": round(100 * du.used / du.total, 1) if du.total else None}


def _act_check_import(p: dict[str, Any]) -> dict[str, Any]:
    mod = str(p["module"])
    try:
        spec = importlib.util.find_spec(mod)
    except (ImportError, ValueError) as exc:
        return {"module": mod, "importable": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"module": mod, "importable": spec is not None, "origin": getattr(spec, "origin", None)}


def _act_python_info(p: dict[str, Any]) -> dict[str, Any]:
    return {"executable": sys.executable, "version": platform.python_version(), "platform": sys.platform,
            "cwd": os.getcwd(), "preferred_encoding": locale.getpreferredencoding(False),
            "filesystem_encoding": sys.getfilesystemencoding()}


def _act_env_present(p: dict[str, Any]) -> dict[str, Any]:
    names = p.get("names") or [p.get("name")]
    return {"present": {n: (n in os.environ) for n in names if n}}


def _act_json_validate(p: dict[str, Any]) -> dict[str, Any]:
    path = Path(p["path"]).expanduser()
    if not path.is_file():
        return {"path": str(path), "exists": False}
    limit = 50_000_000
    size = path.stat().st_size
    if size > limit:
        return {"path": str(path), "valid": False, "bytes": size, "error": f"file exceeds {limit} byte validation cap"}
    with path.open("rb") as fh:
        raw = fh.read(limit)
    try:
        json.loads(raw.decode("utf-8-sig"))
        return {"path": str(path), "valid": True, "bytes": len(raw)}
    except UnicodeDecodeError as exc:
        return {"path": str(path), "valid": False, "error": f"not UTF-8: {exc}"}
    except json.JSONDecodeError as exc:
        return {"path": str(path), "valid": False, "error": exc.msg, "line": exc.lineno, "column": exc.colno,
                "bytes": len(raw), "head": raw[:80].decode("utf-8", "replace")}


def _act_detect_encoding(p: dict[str, Any]) -> dict[str, Any]:
    path = Path(p["path"]).expanduser()
    if not path.is_file():
        return {"path": str(path), "exists": False}
    with path.open("rb") as fh:
        raw = fh.read(1_000_000)
    bom = None
    for name, mark in (
        ("utf-8-sig", b"\xef\xbb\xbf"),
        ("utf-32-le", b"\xff\xfe\x00\x00"),
        ("utf-32-be", b"\x00\x00\xfe\xff"),
        ("utf-16-le", b"\xff\xfe"),
        ("utf-16-be", b"\xfe\xff"),
    ):
        if raw.startswith(mark):
            bom = name
            break
    ok = []
    for enc in ("utf-8", "utf-16", "cp1252", "latin-1"):
        try:
            raw.decode(enc)
            ok.append(enc)
        except UnicodeDecodeError:
            pass
    return {"path": str(path), "bom": bom, "decodes_as": ok, "likely": bom or (ok[0] if ok else None)}


def _act_memory_info(p: dict[str, Any]) -> dict[str, Any]:
    try:
        import psutil  # type: ignore[import-not-found]

        vm = psutil.virtual_memory()
        return {"total_mb": vm.total // 2**20, "available_mb": vm.available // 2**20, "source": "psutil"}
    except ImportError:
        pass
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        vals = {}
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            k, _, rest = line.partition(":")
            if k in ("MemTotal", "MemAvailable"):
                vals[k] = int(rest.split()[0]) // 1024
        return {"total_mb": vals.get("MemTotal"), "available_mb": vals.get("MemAvailable"), "source": "/proc/meminfo"}
    if sys.platform == "win32":
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):  # type: ignore[attr-defined]
            return {"total_mb": st.ullTotalPhys // 2**20, "available_mb": st.ullAvailPhys // 2**20,
                    "source": "GlobalMemoryStatusEx"}
    if hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and page_size > 0:
                return {"total_mb": (pages * page_size) // 2**20, "available_mb": None, "source": "os.sysconf"}
        except (ValueError, OSError):
            pass
    return {"total_mb": None, "available_mb": None, "source": "unavailable"}


def _act_tcp_probe(p: dict[str, Any]) -> dict[str, Any]:
    host, port = str(p["host"]), int(p["port"])
    timeout = float(p.get("timeout", 3))
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"host": host, "port": port, "reachable": True,
                    "connect_ms": round((time.perf_counter() - start) * 1000, 1)}
    except OSError as exc:
        return {"host": host, "port": port, "reachable": False, "error": f"{type(exc).__name__}: {exc}"}


def _act_dns_lookup(p: dict[str, Any]) -> dict[str, Any]:
    host = str(p["host"])
    try:
        infos = socket.getaddrinfo(host, None)
        return {"host": host, "resolved": True, "addresses": sorted({i[4][0] for i in infos})[:10]}
    except OSError as exc:
        return {"host": host, "resolved": False, "error": str(exc)}


def _act_command(p: dict[str, Any]) -> dict[str, Any]:
    argv = p.get("argv")
    if not isinstance(argv, list) or not argv:
        raise ValueError("command action needs an argv list")
    proc = subprocess.run(
        [str(a) for a in argv],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=float(p.get("timeout", 30)),
        shell=False,
    )
    return {"argv": argv, "exit_code": proc.returncode, "stdout": proc.stdout[-4000:], "stderr": proc.stderr[-4000:]}


ACTIONS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "path_exists": _act_path_exists, "nearest_parent": _act_nearest_parent, "check_access": _act_check_access,
    "disk_usage": _act_disk_usage, "check_import": _act_check_import, "python_info": _act_python_info,
    "env_present": _act_env_present, "json_validate": _act_json_validate, "detect_encoding": _act_detect_encoding,
    "memory_info": _act_memory_info, "tcp_probe": _act_tcp_probe, "dns_lookup": _act_dns_lookup,
    "command": _act_command,
}
NETWORK_ACTIONS = {"tcp_probe", "dns_lookup"}


def execute_runbook(runbook: Runbook, dry_run: bool = True, allow_network: bool = False,
                    allow_commands: bool = False) -> list[StepResult]:
    """Run the automatable + safe steps of a runbook.

    Dry-run (the default) only reports what would run. Steps that are not both automatable and
    safe are always skipped. Network probes need ``allow_network``; ``command`` actions need
    ``allow_commands`` and never use a shell.
    """
    results: list[StepResult] = []
    for i, step in enumerate(runbook.steps, 1):
        if not step.action:
            results.append(StepResult(i, step.title, "skipped", "manual step (no executor action)"))
            continue
        if not (step.automatable and step.safe):
            results.append(StepResult(i, step.title, "skipped", "not flagged automatable+safe"))
            continue
        if step.action not in ACTIONS:
            results.append(StepResult(i, step.title, "skipped", f"unknown action {step.action!r}"))
            continue
        missing = _unresolved(step.params)
        if missing:
            results.append(StepResult(i, step.title, "skipped", f"missing variables: {', '.join(missing)}"))
            continue
        if step.action in NETWORK_ACTIONS and not allow_network:
            results.append(StepResult(i, step.title, "skipped" if not dry_run else "planned",
                                      "network action (needs --allow-network)", {"action": step.action, "params": step.params}))
            continue
        if step.action == "command" and not allow_commands:
            results.append(StepResult(i, step.title, "skipped", "command action (needs --allow-commands)"))
            continue
        if dry_run:
            results.append(StepResult(i, step.title, "planned", "dry run", {"action": step.action, "params": step.params}))
            continue
        try:
            out = ACTIONS[step.action](step.params)
            results.append(StepResult(i, step.title, "ok", "", out))
        except Exception as exc:  # noqa: BLE001 - executor must report, not crash
            results.append(StepResult(i, step.title, "failed", f"{type(exc).__name__}: {exc}"))
    return results
