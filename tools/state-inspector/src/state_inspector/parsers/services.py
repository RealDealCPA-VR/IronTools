"""Parsers for service managers: Windows ``sc queryex``, PowerShell ``Get-Service`` JSON,
``systemctl list-units`` and ``launchctl list``."""

from __future__ import annotations

import json
import re

from ..models import ServiceInfo

_SC_STATES = {
    "1": "stopped",
    "2": "starting",
    "3": "stopping",
    "4": "running",
    "5": "starting",  # continue pending
    "6": "stopping",  # pause pending
    "7": "paused",
}

_PS_STATUS = {
    1: "stopped",
    2: "starting",
    3: "stopping",
    4: "running",
    5: "starting",
    6: "stopping",
    7: "paused",
}

_PS_START = {0: "boot", 1: "system", 2: "automatic", 3: "manual", 4: "disabled"}


def parse_sc_query(text: str) -> list[ServiceInfo]:
    """Parse ``sc query`` / ``sc queryex`` output (English field names, numeric state codes)."""
    out: list[ServiceInfo] = []
    cur: dict[str, str] | None = None

    def flush() -> None:
        if cur and cur.get("SERVICE_NAME"):
            state_raw = cur.get("STATE", "")
            code = state_raw.split()[0] if state_raw else ""
            status = _SC_STATES.get(code)
            if status is None:
                word = state_raw.split()[1].lower() if len(state_raw.split()) > 1 else ""
                status = {"running": "running", "stopped": "stopped", "paused": "paused"}.get(word, "unknown")
            pid = cur.get("PID")
            out.append(
                ServiceInfo(
                    name=cur["SERVICE_NAME"],
                    display_name=cur.get("DISPLAY_NAME") or None,
                    status=status,
                    manager="sc",
                    pid=int(pid) if pid and pid.isdigit() and pid != "0" else None,
                    raw_state=" ".join(state_raw.split()[:2]) or None,
                )
            )

    for line in text.splitlines():
        if not line.strip():
            continue
        m = re.match(r"^\s*([A-Z0-9_]+)\s*:\s*(.*)$", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key == "SERVICE_NAME":
            flush()
            cur = {"SERVICE_NAME": value}
        elif cur is not None and key not in cur:
            cur[key] = value
    flush()
    return out


def parse_get_service_json(text: str) -> list[ServiceInfo]:
    """Parse ``Get-Service | Select Name,DisplayName,Status,StartType | ConvertTo-Json``."""
    text = text.strip()
    if not text:
        return []
    data = json.loads(text)
    if data is None:
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("expected JSON object or array for Get-Service")
    out: list[ServiceInfo] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("Name"):
            continue
        status = item.get("Status")
        if isinstance(status, int):
            status_s = _PS_STATUS.get(status, "unknown")
        else:
            status_s = str(status or "unknown").lower()
            status_s = {
                "startpending": "starting",
                "stoppending": "stopping",
                "continuepending": "starting",
                "pausepending": "stopping",
            }.get(status_s, status_s)
        start = item.get("StartType")
        if isinstance(start, int):
            start_s = _PS_START.get(start)
        else:
            start_s = str(start).lower() if start else None
        out.append(
            ServiceInfo(
                name=str(item.get("Name")),
                display_name=item.get("DisplayName"),
                status=status_s,
                manager="powershell",
                start_type=start_s,
                raw_state=str(status),
            )
        )
    return out


def parse_systemctl(text: str) -> list[ServiceInfo]:
    """Parse ``systemctl list-units --type=service --all --no-legend --no-pager --plain``."""
    out: list[ServiceInfo] = []
    for line in text.splitlines():
        line = line.strip().lstrip("●*").strip()
        if not line or line.startswith("UNIT ") or "loaded units listed" in line:
            continue
        parts = line.split(None, 4)
        if len(parts) < 4 or not parts[0].endswith((".service", ".socket", ".timer", ".target", ".mount")):
            continue
        unit, load, active, sub = parts[:4]
        desc = parts[4] if len(parts) > 4 else None
        if active == "active" and sub in ("running", "listening", "waiting"):
            status = "running"
        elif active == "active":
            status = sub  # exited, mounted...
        elif active == "failed":
            status = "failed"
        elif active == "activating":
            status = "starting"
        elif active == "deactivating":
            status = "stopping"
        else:
            status = "stopped"
        name = unit[: -len(".service")] if unit.endswith(".service") else unit
        out.append(
            ServiceInfo(
                name=name,
                display_name=desc,
                status=status,
                manager="systemd",
                raw_state=f"{load} {active} {sub}",
            )
        )
    return out


def parse_launchctl(text: str) -> list[ServiceInfo]:
    """Parse ``launchctl list`` (PID, Status, Label columns, tab separated)."""
    out: list[ServiceInfo] = []
    for line in text.splitlines():
        parts = line.split("\t") if "\t" in line else line.split(None, 2)
        if len(parts) < 3 or parts[0] == "PID":
            continue
        pid_s, status_s, label = parts[0].strip(), parts[1].strip(), parts[2].strip()
        running = pid_s.isdigit()
        if running:
            status = "running"
        elif status_s not in ("0", "-") and status_s.lstrip("-").isdigit():
            status = "failed"
        else:
            status = "stopped"
        out.append(
            ServiceInfo(
                name=label,
                status=status,
                manager="launchd",
                pid=int(pid_s) if running else None,
                raw_state=f"pid={pid_s} last_exit={status_s}",
            )
        )
    return out
