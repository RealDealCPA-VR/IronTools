"""Run a subprocess and measure *its own* CPU time and peak memory.

- POSIX: the child is reaped with ``os.wait4`` which returns that child's ``rusage``
  (``ru_utime + ru_stime`` and ``ru_maxrss``), so concurrent children never mix.
- Windows: ``GetProcessTimes`` and ``GetProcessMemoryInfo`` (PeakWorkingSetSize) are called
  through ctypes on the process handle after it exits.
- Anywhere: if ``psutil`` is installed it is used as a fallback (sampled RSS peak).

Values that cannot be measured are returned as ``None``.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass


@dataclass
class ProcResult:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    wall_time: float
    cpu_time: float | None
    peak_memory: int | None
    timed_out: bool = False


def _windows_stats(proc: subprocess.Popen) -> tuple[float | None, int | None]:
    try:
        import ctypes
        from ctypes import wintypes

        handle = int(proc._handle)  # type: ignore[attr-defined]

        class FILETIME(ctypes.Structure):
            _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(FILETIME)] * 4
        create, exit_, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        cpu = None
        if k32.GetProcessTimes(wintypes.HANDLE(handle), ctypes.byref(create), ctypes.byref(exit_),
                               ctypes.byref(kernel), ctypes.byref(user)):
            to_s = lambda ft: ((ft.hi << 32) | ft.lo) / 1e7  # noqa: E731 - 100ns units
            cpu = to_s(kernel) + to_s(user)
        mem = None
        try:
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            if psapi.GetProcessMemoryInfo(wintypes.HANDLE(handle), ctypes.byref(pmc), pmc.cb):
                mem = int(pmc.PeakWorkingSetSize)
        except OSError:
            pass
        return cpu, mem
    except Exception:  # noqa: BLE001 - measurement is best effort
        return None, None


def _psutil_sampler(pid: int, stop: threading.Event, box: dict[str, float]) -> None:
    try:
        import psutil  # type: ignore[import-not-found]
        p = psutil.Process(pid)
        while not stop.is_set():
            try:
                rss = p.memory_info().rss
                box["peak"] = max(box.get("peak", 0), rss)
                t = p.cpu_times()
                box["cpu"] = t.user + t.system
            except Exception:  # noqa: BLE001
                break
            stop.wait(0.005)
    except Exception:  # noqa: BLE001
        return


def run_measured(argv: list[str], *, stdin: bytes | None = None, cwd: str | None = None,
                 env: dict[str, str] | None = None, timeout: float = 30.0) -> ProcResult:
    """Run *argv* (never through a shell) and measure it."""
    start = time.perf_counter()
    exe = shutil.which(argv[0]) if argv and not os.path.isabs(argv[0]) else None
    full = [exe or argv[0], *argv[1:]]
    proc = subprocess.Popen(full, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    use_wait4 = hasattr(os, "wait4") and sys.platform != "win32"
    have_psutil = False
    stop = threading.Event()
    box: dict[str, float] = {}
    if sys.platform != "win32" and not use_wait4:  # pragma: no cover - exotic platforms
        try:
            import psutil  # type: ignore[import-not-found]  # noqa: F401
            have_psutil = True
            threading.Thread(target=_psutil_sampler, args=(proc.pid, stop, box), daemon=True).start()
        except ImportError:
            pass
    if use_wait4:
        return _run_posix(proc, stdin, timeout, start)
    timed_out = False
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
        timed_out = True
    wall = time.perf_counter() - start
    stop.set()
    cpu: float | None = None
    mem: int | None = None
    if sys.platform == "win32":
        cpu, mem = _windows_stats(proc)
    elif have_psutil:  # pragma: no cover
        cpu, mem = box.get("cpu"), int(box["peak"]) if "peak" in box else None
    return ProcResult(None if timed_out else proc.returncode, out or b"", err or b"", wall, cpu, mem, timed_out)


def _run_posix(proc: subprocess.Popen, stdin: bytes | None, timeout: float, start: float) -> ProcResult:  # pragma: no cover - POSIX only
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def pump(stream, sink):  # type: ignore[no-untyped-def]
        for chunk in iter(lambda: stream.read(65536), b""):
            sink.append(chunk)
        stream.close()

    readers = [threading.Thread(target=pump, args=(proc.stdout, out_chunks), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, err_chunks), daemon=True)]
    for t in readers:
        t.start()
    if proc.stdin is not None:
        try:
            if stdin:
                proc.stdin.write(stdin)
            proc.stdin.close()
        except BrokenPipeError:
            pass
    timed_out = threading.Event()

    def killer() -> None:
        timed_out.set()
        try:
            proc.kill()
        except OSError:
            pass

    timer = threading.Timer(timeout, killer)
    timer.start()
    try:
        _, status, ru = os.wait4(proc.pid, 0)
    finally:
        timer.cancel()
    wall = time.perf_counter() - start
    proc.returncode = os.waitstatus_to_exitcode(status)
    for t in readers:
        t.join(5)
    maxrss = int(ru.ru_maxrss) * (1 if sys.platform == "darwin" else 1024)
    return ProcResult(None if timed_out.is_set() else proc.returncode, b"".join(out_chunks), b"".join(err_chunks),
                      wall, ru.ru_utime + ru.ru_stime, maxrss, timed_out.is_set())
