"""Cross-platform inter-process lock built on OS byte-range / flock locks (stdlib only).

The OS releases the lock when the holder closes the file or dies, so there is no stale-lock
detection to get wrong. (An earlier ``O_EXCL`` lock-file design lost updates on Windows: two
waiters could both "break" the same stale lock and one deleted the other's fresh lock.) The lock
file itself is never deleted, because deleting it would let two processes lock two different
inodes with the same name.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path
from types import TracebackType

if os.name == "nt":  # pragma: no cover - platform specific
    import msvcrt

    def _try_lock(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

else:  # pragma: no cover - platform specific
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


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
    """Exclusive advisory lock on ``path``.

    * processes are serialised by an OS lock on the file (``msvcrt.locking`` / ``fcntl.flock``)
    * threads of one process by a per-path ``RLock``, so one ``FileLock`` object can be shared
    * re-entrant within the owning thread (nested ``with`` blocks)
    * the holder's pid/host/time are written into the file for diagnostics only
    """

    def __init__(self, path: str | os.PathLike[str], timeout: float = 30.0, poll: float = 0.02) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self.poll = poll
        self._rlock = _thread_lock_for(self.path)
        self._depth = 0  # only touched by the thread holding self._rlock
        self._fd: int | None = None

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout
        if not self._rlock.acquire(timeout=max(self.timeout, 0.001)):
            raise LockTimeout(f"could not acquire {self.path} within {self.timeout}s (held by another thread)")
        if self._depth:
            self._depth += 1
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
            try:
                while not _try_lock(fd):
                    if time.monotonic() >= deadline:
                        raise LockTimeout(f"could not acquire {self.path} within {self.timeout}s")
                    time.sleep(self.poll)
            except BaseException:
                os.close(fd)
                raise
            self._fd = fd
            self._depth = 1
            self._write_owner()
        except BaseException:
            self._rlock.release()
            raise

    def _write_owner(self) -> None:
        assert self._fd is not None
        info = json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "time": time.time()}).encode()
        try:
            # bytes after the first one: byte 0 is the locked byte on Windows
            os.lseek(self._fd, 1, os.SEEK_SET)
            os.write(self._fd, info)
            os.ftruncate(self._fd, 1 + len(info))
        except OSError:
            pass

    def owner(self) -> dict | None:
        """The last holder's pid/host/time as written into the lock file (diagnostics)."""
        try:
            with open(self.path, "rb") as fh:
                fh.seek(1)  # skip the locked byte (reading it fails on Windows while held)
                raw = fh.read()
            return json.loads(raw.decode("utf-8")) if raw else None
        except (OSError, ValueError):
            return None

    def release(self) -> None:
        if not self._depth:
            return
        self._depth -= 1
        if self._depth == 0 and self._fd is not None:
            fd, self._fd = self._fd, None
            _unlock(fd)
            os.close(fd)
        self._rlock.release()

    @property
    def held(self) -> bool:
        return self._depth > 0

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self.release()
