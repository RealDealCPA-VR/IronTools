"""Network listener collector: which ports are open and which process owns them."""

from __future__ import annotations

from ..models import Listener
from ..parsers.network import _dedupe, parse_lsof, parse_netstat_posix, parse_netstat_windows, parse_ss
from .base import CollectContext, Collected, CollectorError
from .processes import process_name_map

NETSTAT_WIN = ["netstat", "-ano"]
SS_ARGV = ["ss", "-ltnupH"]
SS_ARGV_HEADER = ["ss", "-ltnup"]
LSOF_ARGV = ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-iUDP"]
NETSTAT_LINUX = ["netstat", "-tulpn"]
NETSTAT_BSD = ["netstat", "-an"]


def _via_psutil(ps) -> list[Listener]:
    out: list[Listener] = []
    import socket

    for c in ps.net_connections(kind="inet"):
        if not c.laddr:
            continue
        is_tcp = c.type == socket.SOCK_STREAM
        if is_tcp and c.status != ps.CONN_LISTEN:
            continue
        if not is_tcp and c.raddr:
            continue
        fam6 = c.family == socket.AF_INET6
        proto = ("tcp" if is_tcp else "udp") + ("6" if fam6 else "")
        out.append(Listener(protocol=proto, address=c.laddr.ip, port=c.laddr.port, pid=c.pid, state="LISTEN" if is_tcp else None))
    return _dedupe(out)


def list_listeners(ctx: CollectContext) -> tuple[list[Listener], str, list[str]]:
    warnings: list[str] = []
    ps = ctx.psutil()
    if ps is not None:
        try:
            return _via_psutil(ps), "psutil", warnings
        except Exception as exc:  # noqa: BLE001 - AccessDenied on macOS etc.
            warnings.append(f"psutil failed: {exc}")
    if ctx.is_windows:
        r = ctx.run(NETSTAT_WIN)
        if r.ok:
            return parse_netstat_windows(r.stdout), "netstat", warnings
        raise CollectorError(f"netstat failed: {r.error or r.stderr.strip()}")
    attempts = [(SS_ARGV, parse_ss, "ss"), (LSOF_ARGV, parse_lsof, "lsof")]
    if ctx.is_macos:
        attempts = [(LSOF_ARGV, parse_lsof, "lsof"), (NETSTAT_BSD, parse_netstat_posix, "netstat")]
    else:
        attempts.append((NETSTAT_LINUX, parse_netstat_posix, "netstat"))
    for argv, parser, name in attempts:
        r = ctx.run(argv)
        # Some older ss builds lack -H; retry with header if ss exists but exited non-zero with no output.
        if argv is SS_ARGV and r.error is None and not r.timed_out and r.returncode not in (0, None) and not r.stdout.strip():
            r2 = ctx.run(SS_ARGV_HEADER)
            if r2.error is None and not r2.timed_out and (r2.returncode == 0 or r2.stdout.strip()):
                return parser(r2.stdout), name, warnings
        # lsof exits 1 when nothing matched; accept output if any
        if r.error is None and not r.timed_out and (r.returncode == 0 or r.stdout.strip()):
            return parser(r.stdout), name, warnings
        warnings.append(f"{name} unavailable: {r.error or r.stderr.strip()[:200]}")
    raise CollectorError("no network backend available (tried " + ", ".join(a[2] for a in attempts) + ")")


def collect_network(ctx: CollectContext) -> Collected:
    listeners, backend, warnings = list_listeners(ctx)
    if any(lst.pid and not lst.process for lst in listeners) and ctx.options.get("resolve_process_names", True):
        names = process_name_map(ctx)
        for lst in listeners:
            if lst.pid and not lst.process:
                lst.process = names.get(lst.pid)
    listeners.sort(key=lambda x: (x.port, x.protocol, x.address))
    ctx.cache["listeners"] = listeners
    return Collected(listeners, backend=backend, warnings=warnings)
