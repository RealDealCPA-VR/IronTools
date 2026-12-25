"""Cross-platform inter-process file lock based on atomic exclusive file creation."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path
from types import TracebackType


class LockTimeout(TimeoutError):
    pass


_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(path))
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = _THREAD_LOCKS[key] = threading.RLock()
        return lock


class FileLock:
    """A simple advisory lock: holding the lock == owning ``<path>`` created with ``O_EXCL``.

    * threads of one process are serialised by a per-path ``RLock`` (so one ``FileLock`` object
      can be shared between threads), processes by the lock file
    * re-entrant within the owning thread (nested ``with`` blocks)
    * stale locks (older than *stale_after* seconds, or whose pid is gone on this host) are broken
    """

    def __init__(self, path: str | os.PathLike[str], timeout: float = 30.0, poll: float = 0.02, stale_after: float = 120.0) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self.poll = poll
        self.stale_after = stale_after
        self._rlock = _thread_lock_for(self.path)
        self._depth = 0  # only touched by the thread holding self._rlock

    def _try_create(self) -> bool:
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            os.write(fd, json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "time": time.time()}).encode())
        finally:
            os.close(fd)
        return True

    def _is_stale(self) -> bool:
        try:
            st = self.path.stat()
        except OSError:
            return False
        if time.time() - st.st_mtime > self.stale_after:
            return True
        try:
            info = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            return False
        if info.get("host") == socket.gethostname() and isinstance(info.get("pid"), int):
            return not _pid_alive(info["pid"])
        return False

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout
        if not self._rlock.acquire(timeout=max(self.timeout, 0.001)):
            raise LockTimeout(f"could not acquire {self.path} within {self.timeout}s (held by another thread)")
        if self._depth:
            self._depth += 1
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            while True:
                if self._try_create():
                    self._depth = 1
                    return
                if self._is_stale():
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"could not acquire {self.path} within {self.timeout}s")
                time.sleep(self.poll)
        except BaseException:
            self._rlock.release()
            raise

    def release(self) -> None:
        if not self._depth:
            return
        self._depth -= 1
        if self._depth == 0:
            try:
                self.path.unlink()
            except OSError:
                pass
        self._rlock.release()

    @property
    def held(self) -> bool:
        return self._depth > 0

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self.release()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
