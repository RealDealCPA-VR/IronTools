"""Parsers for listening sockets: ``netstat`` (Windows/Linux/macOS), ``ss`` and ``lsof``."""

from __future__ import annotations

import re

from ..models import Listener


def split_host_port(addr: str) -> tuple[str, int | None]:
    """Split ``"0.0.0.0:80"``, ``"[::]:443"``, ``"*:22"``, ``"*.22"`` (BSD) or
    ``"127.0.0.53%lo:53"`` into ``(host, port)``."""
    addr = addr.strip()
    if not addr:
        return "", None
    if addr.startswith("["):
        m = re.match(r"^\[(?P<h>[^\]]*)\](?::(?P<p>\d+|\*))?$", addr)
        if m:
            p = m.group("p")
            host = m.group("h").split("%", 1)[0]
            return host, int(p) if p and p.isdigit() else None
    # last separator wins; BSD netstat uses '.' as port separator
    m = re.match(r"^(?P<h>.*)[:.](?P<p>\d+|\*)$", addr)
    if not m:
        return addr, None
    host = m.group("h")
    port = m.group("p")
    host = host.split("%", 1)[0]  # strip interface zone
    return host or "*", int(port) if port.isdigit() else None


def _proto(proto: str, host: str) -> str:
    proto = proto.lower()
    base = "udp" if proto.startswith("udp") else "tcp"
    if proto.endswith("6") or ":" in host:
        return base + "6"
    return base


def parse_netstat_windows(text: str, listening_only: bool = True) -> list[Listener]:
    """Parse ``netstat -ano`` output on Windows."""
    out: list[Listener] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0].upper() not in ("TCP", "UDP"):
            continue
        proto = parts[0].upper()
        if proto == "TCP":
            if len(parts) < 5:
                continue
            local, _remote, state, pid = parts[1], parts[2], parts[3], parts[4]
            if listening_only and state.upper() not in ("LISTENING", "ABHÖREN", "ÉCOUTE", "LISTEN"):
                continue
        else:
            if len(parts) < 4:
                continue
            local, pid = parts[1], parts[-1]
            state = None
        host, port = split_host_port(local)
        if port is None:
            continue
        out.append(
            Listener(
                protocol=_proto(proto, host),
                address=host,
                port=port,
                pid=int(pid) if pid.isdigit() else None,
                state="LISTEN" if state else None,
            )
        )
    return _dedupe(out)


_SS_USERS_RE = re.compile(r'\("(?P<name>[^"]+)",pid=(?P<pid>\d+)')


def parse_ss(text: str) -> list[Listener]:
    """Parse ``ss -ltnup`` (with or without header)."""
    out: list[Listener] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] in ("Netid", "State"):
            continue
        if parts[0] in ("tcp", "udp", "tcp6", "udp6"):
            proto, state, rest = parts[0], parts[1], parts[2:]
        elif parts[0] in ("LISTEN", "UNCONN"):
            # `ss -ltn` without -u has no Netid column
            proto, state, rest = "tcp", parts[0], parts[1:]
        else:
            continue
        if state not in ("LISTEN", "UNCONN"):
            continue
        # rest: Recv-Q Send-Q Local Peer [Process]
        if len(rest) < 4:
            continue
        local = rest[2]
        proc = " ".join(rest[4:])
        host, port = split_host_port(local)
        if port is None:
            continue
        m = _SS_USERS_RE.search(proc)
        out.append(
            Listener(
                protocol=_proto(proto, host),
                address=host,
                port=port,
                pid=int(m.group("pid")) if m else None,
                process=m.group("name") if m else None,
                state="LISTEN" if state == "LISTEN" else None,
            )
        )
    return _dedupe(out)


def parse_lsof(text: str) -> list[Listener]:
    """Parse ``lsof -nP -iTCP -sTCP:LISTEN -iUDP`` output."""
    out: list[Listener] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 9 or parts[0] == "COMMAND":
            continue
        command, pid = parts[0], parts[1]
        # NAME may be followed by "(LISTEN)"
        state = None
        if parts[-1].startswith("("):
            state = parts[-1].strip("()")
            name = parts[-2]
            node = parts[-3]
        else:
            name = parts[-1]
            node = parts[-2]
        if node.upper() not in ("TCP", "UDP"):
            continue
        if "->" in name:
            continue  # established connection
        if node.upper() == "TCP" and state and state != "LISTEN":
            continue
        type_ = parts[4] if len(parts) > 4 else ""
        host, port = split_host_port(name)
        if port is None:
            continue
        proto = node.lower() + ("6" if type_ == "IPv6" else "")
        out.append(
            Listener(
                protocol=_proto(proto, host),
                address=host,
                port=port,
                pid=int(pid) if pid.isdigit() else None,
                process=command.replace("\\x20", " "),
                state="LISTEN" if node.upper() == "TCP" else None,
            )
        )
    return _dedupe(out)


def parse_netstat_posix(text: str) -> list[Listener]:
    """Parse Linux ``netstat -tulpn`` or macOS ``netstat -an`` output."""
    out: list[Listener] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        proto = parts[0].lower()
        if not (proto.startswith("tcp") or proto.startswith("udp")):
            continue
        if len(parts) < 5:
            continue
        local = parts[3]
        state = None
        pid = None
        pname = None
        if proto.startswith("tcp"):
            if len(parts) < 6 or parts[5].upper() != "LISTEN":
                continue
            state = "LISTEN"
            tail = parts[6:]
        else:
            tail = parts[5:]
        for tok in tail:
            m = re.match(r"^(\d+)/(.+)$", tok)
            if m:
                pid, pname = int(m.group(1)), m.group(2)
                break
        host, port = split_host_port(local)
        if port is None:
            continue
        out.append(Listener(protocol=_proto(proto, host), address=host, port=port, pid=pid, process=pname, state=state))
    return _dedupe(out)


def _dedupe(items: list[Listener]) -> list[Listener]:
    seen: set[tuple] = set()
    out: list[Listener] = []
    for it in items:
        k = (it.protocol, it.address, it.port, it.pid)
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    out.sort(key=lambda x: (x.port, x.protocol, x.address))
    return out
