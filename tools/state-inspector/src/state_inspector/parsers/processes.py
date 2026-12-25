"""Parsers for process listings: ``tasklist /fo csv``, PowerShell CIM JSON and ``ps``."""

from __future__ import annotations

import csv
import io
import json
import os
import re

from ..models import ProcessInfo


def _int(value: object) -> int | None:
    if value is None:
        return None
    s = re.sub(r"[^\d-]", "", str(value))
    try:
        return int(s) if s not in ("", "-") else None
    except ValueError:
        return None


def _float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def parse_mem_usage(value: str) -> int | None:
    """Parse tasklist memory values such as ``"12,345 K"`` or ``"12.345 K"`` into bytes."""
    if not value:
        return None
    m = re.match(r"^\s*([\d.,\s\u00a0\u202f]+)\s*([KMG]?)B?\s*$", value.strip(), re.IGNORECASE)
    if not m:
        return None
    digits = re.sub(r"[^\d]", "", m.group(1))
    if not digits:
        return None
    mult = {"": 1024, "K": 1024, "M": 1024**2, "G": 1024**3}[m.group(2).upper()]
    return int(digits) * mult


def parse_tasklist_csv(text: str) -> list[ProcessInfo]:
    """Parse ``tasklist /fo csv`` (optionally ``/v``, with or without header)."""
    rows = [r for r in csv.reader(io.StringIO(text.strip())) if r and any(c.strip() for c in r)]
    if not rows:
        return []
    header: list[str] | None = None
    if len(rows[0]) > 1 and _int(rows[0][1]) is None:
        header = [h.strip().lower() for h in rows[0]]
        rows = rows[1:]
    if not rows:
        return []

    def col(names: tuple[str, ...], default: int | None) -> int | None:
        if header:
            for i, h in enumerate(header):
                if h in names:
                    return i
        return default

    i_name = col(("image name", "abbildname", "nom de l'image"), 0)
    i_pid = col(("pid", "pid-nummer"), 1)
    i_mem = col(("mem usage", "speichernutzung", "utilisation"), 4)
    i_status = col(("status",), 5 if len(rows[0]) >= 9 else None)
    i_user = col(("user name", "benutzername", "nom d'utilisateur"), 6 if len(rows[0]) >= 9 else None)

    out: list[ProcessInfo] = []
    for r in rows:
        pid = _int(r[i_pid]) if i_pid is not None and i_pid < len(r) else None
        if pid is None:
            continue
        user = r[i_user] if i_user is not None and i_user < len(r) else None
        if user in ("N/A", "", None):
            user = None
        out.append(
            ProcessInfo(
                pid=pid,
                name=r[i_name] if i_name is not None and i_name < len(r) else "?",
                memory_rss=parse_mem_usage(r[i_mem]) if i_mem is not None and i_mem < len(r) else None,
                status=(r[i_status].lower() if i_status is not None and i_status < len(r) and r[i_status] else None),
                user=user,
            )
        )
    return out


def parse_win32_process_json(text: str) -> list[ProcessInfo]:
    """Parse ``Get-CimInstance Win32_Process | Select ... | ConvertTo-Json`` output."""
    text = text.strip()
    if not text:
        return []
    data = json.loads(text)
    if data is None:
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("expected JSON object or array for Win32_Process")
    out: list[ProcessInfo] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        pid = _int(item.get("ProcessId"))
        if pid is None:
            continue
        ws = item.get("WorkingSetSize")
        out.append(
            ProcessInfo(
                pid=pid,
                name=str(item.get("Name") or "?"),
                ppid=_int(item.get("ParentProcessId")),
                cmdline=item.get("CommandLine") or None,
                memory_rss=_int(ws) if ws is not None else None,
                started=_cim_date(item.get("CreationDate")),
            )
        )
    return out


def _cim_date(value: object) -> str | None:
    """CIM dates come as ``"20261224093000.123456+060"`` or ``"/Date(1766600000000)/"``."""
    if not value:
        return None
    s = str(value)
    m = re.match(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/", s)
    if m:
        import datetime as _dt

        try:
            return _dt.datetime.fromtimestamp(int(m.group(1)) / 1000, tz=_dt.timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    m = re.match(r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", s)
    if m:
        y, mo, d, h, mi, se = m.groups()
        return f"{y}-{mo}-{d}T{h}:{mi}:{se}"
    return s


PS_COLUMNS = ["pid", "ppid", "user", "%cpu", "%mem", "rss", "stat", "args"]


def parse_ps(text: str) -> list[ProcessInfo]:
    """Parse ``ps -axww -o pid,ppid,user,%cpu,%mem,rss,stat,args`` (Linux procps and BSD/macOS)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    header = lines[0].split()
    has_header = header and header[0].upper() == "PID"
    cols = [h.lower() for h in header] if has_header else PS_COLUMNS
    body = lines[1:] if has_header else lines
    # the last column (args/command) may contain spaces
    ncols = len(cols)
    out: list[ProcessInfo] = []
    for ln in body:
        parts = ln.split(None, ncols - 1)
        if len(parts) < 2:
            continue
        rec = dict(zip(cols, parts))
        pid = _int(rec.get("pid"))
        if pid is None:
            continue
        args = rec.get("args") or rec.get("command") or rec.get("cmd") or rec.get("comm") or ""
        name = rec.get("comm") or _name_from_args(args)
        rss = _int(rec.get("rss"))
        out.append(
            ProcessInfo(
                pid=pid,
                name=name,
                ppid=_int(rec.get("ppid")),
                cmdline=args or None,
                user=rec.get("user"),
                status=_ps_stat(rec.get("stat")),
                cpu_percent=_float(rec.get("%cpu")),
                memory_percent=_float(rec.get("%mem")),
                memory_rss=rss * 1024 if rss is not None else None,
            )
        )
    return out


def _name_from_args(args: str) -> str:
    if not args:
        return "?"
    first = args.split()[0]
    if first.startswith("[") and args.rstrip().endswith("]"):
        return args.strip()[1:-1]  # kernel threads: [kworker/0:1]
    return os.path.basename(first.rstrip(":")) or first


def _ps_stat(stat: str | None) -> str | None:
    if not stat:
        return None
    return {
        "R": "running",
        "S": "sleeping",
        "I": "idle",
        "D": "disk-sleep",
        "T": "stopped",
        "t": "tracing-stop",
        "Z": "zombie",
        "X": "dead",
        "U": "uninterruptible",
    }.get(stat[0], stat)
