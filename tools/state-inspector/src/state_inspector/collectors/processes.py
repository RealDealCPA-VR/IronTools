"""Process collector with psutil, PowerShell CIM, ``tasklist`` and ``ps`` backends."""

from __future__ import annotations

import re

from ..masking import mask_text
from ..models import ProcessInfo
from ..parsers.processes import parse_ps, parse_tasklist_csv, parse_win32_process_json
from .base import CollectContext, Collected, CollectorError

PS_ARGV = ["ps", "-axww", "-o", "pid,ppid,user,%cpu,%mem,rss,stat,args"]
TASKLIST_ARGV = ["tasklist", "/fo", "csv", "/nh"]
CIM_ARGV = [
    "powershell",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,WorkingSetSize,CreationDate | ConvertTo-Json -Compress",
]
MAX_CMDLINE = 1000


def _via_psutil(ps) -> list[ProcessInfo]:
    out: list[ProcessInfo] = []
    attrs = ["pid", "name", "username", "memory_info", "create_time", "cmdline"]
    # On Windows psutil's per-process ppid()/status() are O(n) each; use one ppid map instead.
    ppids: dict[int, int] | None = None
    ppid_map = getattr(getattr(ps, "_psplatform", None), "ppid_map", None)
    if callable(ppid_map):
        try:
            ppids = dict(ppid_map())
        except Exception:  # noqa: BLE001
            ppids = None
    if ppids is None:
        attrs.append("ppid")
    if not ps.WINDOWS:
        attrs.append("status")
    try:
        total_mem = float(ps.virtual_memory().total)
    except Exception:  # noqa: BLE001
        total_mem = 0.0
    for p in ps.process_iter(attrs=attrs, ad_value=None):
        i = p.info
        if ppids is not None:
            i["ppid"] = ppids.get(i["pid"])
        mem = i.get("memory_info")
        if mem is not None and total_mem:
            i["memory_percent"] = 100.0 * mem.rss / total_mem
        cmd = i.get("cmdline")
        started = None
        if i.get("create_time"):
            import datetime as _dt

            try:
                started = _dt.datetime.fromtimestamp(i["create_time"], tz=_dt.timezone.utc).isoformat(timespec="seconds")
            except (OverflowError, OSError, ValueError):
                started = None
        out.append(
            ProcessInfo(
                pid=int(i["pid"]),
                name=i.get("name") or "?",
                ppid=i.get("ppid"),
                cmdline=" ".join(cmd) if cmd else None,
                user=i.get("username"),
                status=i.get("status"),
                memory_rss=int(mem.rss) if mem is not None else None,
                memory_percent=round(i["memory_percent"], 2) if i.get("memory_percent") is not None else None,
                started=started,
            )
        )
    return out


def list_processes(ctx: CollectContext) -> tuple[list[ProcessInfo], str, list[str]]:
    """Return ``(processes, backend, warnings)`` using the best available backend."""
    warnings: list[str] = []
    ps = ctx.psutil()
    if ps is not None:
        try:
            return _via_psutil(ps), "psutil", warnings
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"psutil failed: {exc}")
    if ctx.is_windows:
        if ctx.options.get("processes_cim", True):
            r = ctx.run(CIM_ARGV, timeout=max(ctx.timeout, 15))
            if r.ok and r.stdout.strip():
                try:
                    procs = parse_win32_process_json(r.stdout)
                    if procs:
                        return procs, "powershell-cim", warnings
                except ValueError as exc:
                    warnings.append(f"cim parse failed: {exc}")
            else:
                warnings.append(f"powershell cim unavailable: {r.error or r.stderr.strip()[:200]}")
        r = ctx.run(TASKLIST_ARGV)
        if r.ok:
            return parse_tasklist_csv(r.stdout), "tasklist", warnings
        raise CollectorError(f"tasklist failed: {r.error or r.stderr.strip()}")
    r = ctx.run(PS_ARGV)
    if r.ok:
        return parse_ps(r.stdout), "ps", warnings
    raise CollectorError(f"ps failed: {r.error or r.stderr.strip()}")


def collect_processes(ctx: CollectContext) -> Collected:
    procs, backend, warnings = list_processes(ctx)
    # Cache full pid -> name map before filtering/limiting so downstream collectors can enrich all listeners.
    ctx.cache["process_names"] = {p.pid: p.name for p in procs}
    pattern = ctx.options.get("process_filter")
    if pattern:
        rx = re.compile(pattern, re.IGNORECASE)
        procs = [p for p in procs if rx.search(p.name) or (p.cmdline and rx.search(p.cmdline))]
    for p in procs:
        if p.cmdline:
            if ctx.mask_secrets:
                p.cmdline = mask_text(p.cmdline)
            if len(p.cmdline) > MAX_CMDLINE:
                p.cmdline = p.cmdline[:MAX_CMDLINE] + "…"
    procs.sort(key=lambda p: p.pid)
    limit = ctx.options.get("process_limit")
    if limit:
        procs = procs[: int(limit)]
    return Collected(procs, backend=backend, warnings=warnings)


def process_name_map(ctx: CollectContext) -> dict[int, str]:
    """pid → name map, cached on the context (used to enrich network listeners)."""
    if "process_names" in ctx.cache:
        return ctx.cache["process_names"]
    try:
        if ctx.is_windows and ctx.psutil() is None:
            r = ctx.run(TASKLIST_ARGV)
            procs = parse_tasklist_csv(r.stdout) if r.ok else []
        else:
            procs, _, _ = list_processes(ctx)
    except Exception:  # noqa: BLE001
        procs = []
    ctx.cache["process_names"] = {p.pid: p.name for p in procs}
    return ctx.cache["process_names"]
