"""System collector: OS, CPU, memory, disks, uptime."""

from __future__ import annotations

import os
import platform
import shutil
import socket
import string
import sys
import time
from pathlib import Path

from ..models import DiskInfo, SystemInfo
from ..parsers.system import parse_meminfo, parse_proc_mounts, parse_proc_uptime, parse_sysctl_boottime, parse_vm_stat
from .base import CollectContext, Collected


def collect_system(ctx: CollectContext) -> Collected:
    warnings: list[str] = []
    info = SystemInfo(
        hostname=socket.gethostname(),
        os=platform.system(),
        os_release=platform.release(),
        os_version=platform.version(),
        platform=ctx.platform,
        machine=platform.machine(),
        python_version=platform.python_version(),
        python_implementation=platform.python_implementation(),
        cpu_count=os.cpu_count(),
    )
    backend = "stdlib"
    ps = ctx.psutil()
    if ps is not None:
        try:
            vm = ps.virtual_memory()
            info.memory_total, info.memory_available, info.memory_percent = int(vm.total), int(vm.available), float(vm.percent)
            info.boot_time = float(ps.boot_time())
            info.uptime_seconds = max(0.0, round(time.time() - info.boot_time, 1))
            for part in ps.disk_partitions(all=False):
                try:
                    du = ps.disk_usage(part.mountpoint)
                except (OSError, PermissionError):
                    continue
                info.disks.append(DiskInfo(mount=part.mountpoint, total=du.total, used=du.used, free=du.free, percent=du.percent, fstype=part.fstype or None))
            backend = "psutil"
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"psutil failed: {exc}")
            if info.memory_total is not None or info.disks:
                backend = "psutil"
    if info.memory_total is None:
        _memory_fallback(ctx, info, warnings)
    if info.uptime_seconds is None:
        _uptime_fallback(ctx, info, warnings)
    if not info.disks:
        info.disks = _disks_fallback(ctx)
    if hasattr(os, "getloadavg"):
        try:
            info.load_average = [round(x, 2) for x in os.getloadavg()]
        except OSError:
            pass
    if info.memory_total and info.memory_available is not None and info.memory_percent is None:
        info.memory_percent = round(100.0 * (info.memory_total - info.memory_available) / info.memory_total, 1)
    return Collected(info, backend=backend, warnings=warnings)


def _memory_fallback(ctx: CollectContext, info: SystemInfo, warnings: list[str]) -> None:
    try:
        if ctx.is_windows and sys.platform == "win32":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                info.memory_total = int(stat.ullTotalPhys)
                info.memory_available = int(stat.ullAvailPhys)
                info.memory_percent = float(stat.dwMemoryLoad)
        elif ctx.is_linux and Path("/proc/meminfo").exists():
            mi = parse_meminfo(Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace"))
            info.memory_total, info.memory_available = mi.get("total"), mi.get("available")
        elif ctx.is_macos:
            r = ctx.run(["sysctl", "-n", "hw.memsize"], timeout=3)
            if r.ok and r.stdout.strip().isdigit():
                info.memory_total = int(r.stdout.strip())
            r = ctx.run(["vm_stat"], timeout=3)
            if r.ok:
                info.memory_available = parse_vm_stat(r.stdout)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"memory fallback failed: {exc}")


def _uptime_fallback(ctx: CollectContext, info: SystemInfo, warnings: list[str]) -> None:
    try:
        if ctx.is_windows and sys.platform == "win32":
            import ctypes

            ms = ctypes.windll.kernel32.GetTickCount64  # type: ignore[attr-defined]
            ms.restype = ctypes.c_ulonglong
            info.uptime_seconds = round(ms() / 1000.0, 1)
        elif ctx.is_linux and Path("/proc/uptime").exists():
            info.uptime_seconds = parse_proc_uptime(Path("/proc/uptime").read_text(encoding="utf-8", errors="replace"))
        elif ctx.is_macos:
            r = ctx.run(["sysctl", "-n", "kern.boottime"], timeout=3)
            bt = parse_sysctl_boottime(r.stdout) if r.ok else None
            if bt:
                info.boot_time = bt
                info.uptime_seconds = max(0.0, round(time.time() - bt, 1))
        if info.uptime_seconds is not None and info.boot_time is None:
            info.boot_time = round(time.time() - info.uptime_seconds, 1)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"uptime fallback failed: {exc}")


def _disks_fallback(ctx: CollectContext) -> list[DiskInfo]:
    mounts: list[tuple[str, str | None]] = []
    if ctx.is_windows and sys.platform == "win32":
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                mounts.append((root, None))
    elif Path("/proc/mounts").exists():
        mounts = [(m, f) for m, f in parse_proc_mounts(Path("/proc/mounts").read_text(encoding="utf-8", errors="replace"))]
    if not mounts:
        mounts = [(os.path.abspath(os.sep), None)]
    out = []
    for mnt, fstype in mounts:
        try:
            du = shutil.disk_usage(mnt)
        except OSError:
            continue
        pct = round(100.0 * du.used / du.total, 1) if du.total else None
        out.append(DiskInfo(mount=mnt, total=du.total, used=du.used, free=du.free, percent=pct, fstype=fstype))
    return out
