"""Validation gate: run a skill package's generated tests in an isolated subprocess."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CHECKS = Path("tests") / "skill_checks.py"


@dataclass
class GateResult:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    returncode: int | None = None
    duration_s: float = 0.0
    command: list[str] = field(default_factory=list)
    output: str = ""
    dry_run: bool = False
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return (not self.dry_run and not self.timed_out and self.returncode == 0
                and self.failed == 0 and self.errors == 0 and self.passed > 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "returncode": self.returncode,
            "duration_s": round(self.duration_s, 3),
            "command": self.command,
            "dry_run": self.dry_run,
            "timed_out": self.timed_out,
        }

    def summary(self) -> str:
        if self.dry_run:
            return "dry run: " + " ".join(self.command)
        if self.timed_out:
            return f"TIMEOUT after {self.duration_s:.1f}s"
        state = "PASS" if self.ok else "FAIL"
        return (f"{state}: {self.passed} passed, {self.failed} failed, {self.errors} errors, "
                f"{self.skipped} skipped in {self.duration_s:.2f}s")


_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)")


def parse_summary(text: str) -> dict[str, int]:
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    lines = text.strip().splitlines()[-5:]
    for line in reversed(lines):
        matches = _COUNT.findall(line)
        if matches:
            for n, kind in matches:
                key = "errors" if kind.startswith("error") else kind
                counts[key] = int(n)
            break
    return counts


def _decode_stream(data: str | bytes | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def run_tests(pkg_dir: str | Path, *, timeout: float = 120.0, dry_run: bool = False,
              python: str | None = None) -> GateResult:
    """Copy the package to a temp directory and run its generated tests there.

    The command is a fixed argument vector (no shell). ``dry_run`` only reports it.
    """
    pkg = Path(pkg_dir).resolve()
    if not (pkg / CHECKS).exists() or not (pkg / "skill.py").exists():
        res = GateResult(returncode=2, output=f"{pkg} is not a skill package (missing skill.py or {CHECKS})")
        return res
    exe = python or sys.executable
    if dry_run:
        cmd = [exe, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(pkg / CHECKS)]
        return GateResult(command=cmd, dry_run=True)
    with tempfile.TemporaryDirectory(prefix="skill-gate-") as tmp:
        work = Path(tmp) / pkg.name
        shutil.copytree(pkg, work, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
        cmd = [exe, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(work / CHECKS)]
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("PYTEST_ADDOPTS", None)
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            out = _decode_stream(exc.stdout) + _decode_stream(exc.stderr)
            return GateResult(command=cmd, output=out, timed_out=True, duration_s=time.perf_counter() - t0)
        counts = parse_summary(proc.stdout)
        return GateResult(returncode=proc.returncode, duration_s=time.perf_counter() - t0, command=cmd,
                          output=proc.stdout + proc.stderr, **counts)
