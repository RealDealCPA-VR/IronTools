"""Safe subprocess execution used by every collector.

* never uses ``shell=True``
* always has a timeout
* never raises: failures are reported in :class:`CommandResult`
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence

from .models import CommandResult

Runner = Callable[..., CommandResult]

DEFAULT_TIMEOUT = 8.0


def run_command(
    argv: Sequence[str],
    timeout: float = DEFAULT_TIMEOUT,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
) -> CommandResult:
    """Run *argv* and capture its output. Never raises."""
    argv = [str(a) for a in argv]
    if not argv:
        return CommandResult(argv=[], returncode=None, error="ValueError: empty command")
    start = time.perf_counter()
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    merged_env = None
    if env is not None:
        merged_env = dict(os.environ)
        merged_env.update(env)
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout,
            cwd=cwd,
            env=merged_env,
            input=input_text.encode("utf-8") if input_text is not None else None,
            stdin=None if input_text is not None else subprocess.DEVNULL,
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            argv=argv,
            returncode=None,
            stdout=_decode(exc.stdout),
            stderr=_decode(exc.stderr),
            duration_ms=(time.perf_counter() - start) * 1000,
            timed_out=True,
            error=f"timed out after {timeout}s",
        )
    except (OSError, ValueError) as exc:
        return CommandResult(
            argv=argv,
            returncode=None,
            duration_ms=(time.perf_counter() - start) * 1000,
            error=f"{type(exc).__name__}: {exc}",
        )
    return CommandResult(
        argv=argv,
        returncode=proc.returncode,
        stdout=_decode(proc.stdout),
        stderr=_decode(proc.stderr),
        duration_ms=(time.perf_counter() - start) * 1000,
    )


def _decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    for enc in ("utf-8", "mbcs" if sys.platform == "win32" else "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def which(name: str, path: str | None = None) -> str | None:
    """``shutil.which`` wrapper (kept separate so tests can monkeypatch it)."""
    return shutil.which(name, path=path)


class FakeRunner:
    """A deterministic runner for tests: maps a command key to canned output.

    The key is the first argv element's basename (without extension) followed by the
    remaining arguments joined with spaces, e.g. ``"netstat -ano"``. A value may be a
    string (stdout, rc 0), a :class:`CommandResult`, or an exception instance to simulate
    a missing binary.
    """

    def __init__(self, responses: Mapping[str, object] | None = None) -> None:
        self.responses: dict[str, object] = dict(responses or {})
        self.calls: list[list[str]] = []

    @staticmethod
    def key(argv: Sequence[str]) -> str:
        if not argv:
            return ""
        head = re.split(r"[\\/]", str(argv[0]))[-1]
        head = os.path.splitext(head)[0] if head.lower().endswith(".exe") else head
        return " ".join([head, *[str(a) for a in argv[1:]]])

    def __call__(self, argv: Sequence[str], timeout: float = DEFAULT_TIMEOUT, **_: object) -> CommandResult:
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if not argv:
            return CommandResult(argv=[], returncode=None, error="ValueError: empty command")
        k = self.key(argv)
        resp = self.responses.get(k)
        if resp is None:
            # prefix match lets tests register "git status" for "git status --porcelain=v2 ..."
            for rk, rv in self.responses.items():
                if k.startswith(rk):
                    resp = rv
                    break
        if resp is None:
            return CommandResult(argv=argv, returncode=None, error=f"FileNotFoundError: {argv[0]}")
        if isinstance(resp, CommandResult):
            return resp
        if isinstance(resp, BaseException):
            return CommandResult(argv=argv, returncode=None, error=f"{type(resp).__name__}: {resp}")
        return CommandResult(argv=argv, returncode=0, stdout=str(resp))
