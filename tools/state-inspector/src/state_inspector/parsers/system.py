"""Parsers for OS facts: ``/proc/meminfo``, ``/proc/uptime``, ``/proc/mounts``, macOS ``sysctl``
and ``vm_stat`` output."""

from __future__ import annotations

import re


def parse_meminfo(text: str) -> dict[str, int]:
    """Parse ``/proc/meminfo`` into bytes: returns keys ``total`` and ``available``."""
    vals: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^(\w+):\s+(\d+)\s*(kB)?", line)
        if m:
            mult = 1024 if m.group(3) else 1
            vals[m.group(1)] = int(m.group(2)) * mult
    out: dict[str, int] = {}
    if "MemTotal" in vals:
        out["total"] = vals["MemTotal"]
    if "MemAvailable" in vals:
        out["available"] = vals["MemAvailable"]
    elif "MemFree" in vals:
        out["available"] = vals["MemFree"] + vals.get("Buffers", 0) + vals.get("Cached", 0)
    return out


def parse_proc_uptime(text: str) -> float | None:
    parts = text.split()
    try:
        return float(parts[0])
    except (IndexError, ValueError):
        return None


def parse_sysctl_boottime(text: str) -> float | None:
    """Parse ``sysctl -n kern.boottime`` → ``{ sec = 1766500000, usec = 12345 } Wed ...``."""
    m = re.search(r"sec\s*=\s*(\d+)", text)
    if not m:
        return None
    usec = re.search(r"usec\s*=\s*(\d+)", text)
    return int(m.group(1)) + (int(usec.group(1)) / 1e6 if usec else 0.0)


def parse_vm_stat(text: str) -> int | None:
    """Return available bytes (free + inactive + speculative pages) from macOS ``vm_stat``."""
    m = re.search(r"page size of (\d+) bytes", text)
    page = int(m.group(1)) if m else 4096
    pages: dict[str, int] = {}
    for line in text.splitlines():
        mm = re.match(r'^"?(Pages [\w\s-]+?)"?:\s+(\d+)\.?', line.strip())
        if mm:
            pages[mm.group(1).lower()] = int(mm.group(2))
    if not pages:
        return None
    avail = sum(pages.get(k, 0) for k in ("pages free", "pages inactive", "pages speculative"))
    return avail * page


_VIRTUAL_FS = {
    "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "cgroup", "cgroup2", "securityfs", "pstore",
    "debugfs", "tracefs", "mqueue", "hugetlbfs", "configfs", "fusectl", "bpf", "autofs",
    "binfmt_misc", "overlay", "squashfs", "nsfs", "ramfs", "rpc_pipefs", "efivarfs", "selinuxfs",
}


def parse_proc_mounts(text: str) -> list[tuple[str, str]]:
    """Return ``(mountpoint, fstype)`` pairs for real filesystems in ``/proc/mounts``."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        dev, mnt, fstype = parts[0], parts[1].replace("\\040", " "), parts[2]
        if fstype in _VIRTUAL_FS or mnt in seen:
            continue
        if not (dev.startswith("/") or fstype in ("zfs", "btrfs", "9p", "drvfs", "nfs", "nfs4", "cifs")):
            continue
        seen.add(mnt)
        out.append((mnt, fstype))
    return out
