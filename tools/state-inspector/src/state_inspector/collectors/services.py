"""Service collector: Windows SCM, systemd, launchd."""

from __future__ import annotations

import re

from ..models import ServiceInfo
from ..parsers.services import parse_get_service_json, parse_launchctl, parse_sc_query, parse_systemctl
from .base import CollectContext, Collected, CollectorError

SC_ARGV = ["sc", "queryex", "type=", "service", "state=", "all"]
PS_SERVICE_ARGV = [
    "powershell",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    "Get-Service | Select-Object Name,DisplayName,Status,StartType | ConvertTo-Json -Compress",
]
SYSTEMCTL_ARGV = ["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--no-pager", "--plain"]
LAUNCHCTL_ARGV = ["launchctl", "list"]


def list_services(ctx: CollectContext) -> tuple[list[ServiceInfo], str, list[str]]:
    warnings: list[str] = []
    if ctx.is_windows:
        r = ctx.run(SC_ARGV)
        if r.ok and "SERVICE_NAME" in r.stdout:
            return parse_sc_query(r.stdout), "sc", warnings
        warnings.append(f"sc unavailable: {r.error or r.stderr.strip()[:200]}")
        r = ctx.run(PS_SERVICE_ARGV, timeout=max(ctx.timeout, 15))
        if r.ok:
            return parse_get_service_json(r.stdout), "powershell", warnings
        raise CollectorError(f"no service backend: {r.error or r.stderr.strip()[:200]}")
    if ctx.is_macos:
        r = ctx.run(LAUNCHCTL_ARGV)
        if r.ok:
            return parse_launchctl(r.stdout), "launchd", warnings
        raise CollectorError(f"launchctl failed: {r.error or r.stderr.strip()[:200]}")
    r = ctx.run(SYSTEMCTL_ARGV)
    if r.ok:
        return parse_systemctl(r.stdout), "systemd", warnings
    warnings.append(f"systemctl unavailable: {r.error or r.stderr.strip()[:200]}")
    # psutil has no service API on POSIX; fall back to an empty but successful result
    # (containers commonly lack an init system).
    return [], "none", warnings


def collect_services(ctx: CollectContext) -> Collected:
    services, backend, warnings = list_services(ctx)
    pattern = ctx.options.get("service_filter")
    if pattern:
        rx = re.compile(pattern, re.IGNORECASE)
        services = [s for s in services if rx.search(s.name) or (s.display_name and rx.search(s.display_name))]
    services.sort(key=lambda s: s.name.lower())
    return Collected(services, backend=backend, warnings=warnings)
