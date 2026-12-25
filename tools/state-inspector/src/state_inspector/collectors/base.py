"""Collector plumbing: context, result wrapper and fault isolation."""

from __future__ import annotations

import os
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..models import CollectorResult, to_jsonable
from ..runner import DEFAULT_TIMEOUT, Runner, run_command


@dataclass
class CollectContext:
    """Everything a collector may need. Tests inject ``runner``, ``platform``, ``environ``."""

    root: Path = field(default_factory=Path.cwd)
    runner: Runner = run_command
    timeout: float = DEFAULT_TIMEOUT
    platform: str = sys.platform
    use_psutil: bool = True
    mask_secrets: bool = True
    environ: dict[str, str] | None = None
    options: dict[str, Any] = field(default_factory=dict)
    # cache shared between collectors within one snapshot (e.g. listeners for databases)
    cache: dict[str, Any] = field(default_factory=dict)

    @property
    def is_windows(self) -> bool:
        return self.platform.startswith("win")

    @property
    def is_macos(self) -> bool:
        return self.platform == "darwin"

    @property
    def is_linux(self) -> bool:
        return self.platform.startswith("linux")

    def env(self) -> dict[str, str]:
        return dict(self.environ) if self.environ is not None else dict(os.environ)

    def run(self, argv: list[str], timeout: float | None = None, **kw: Any):
        return self.runner(argv, timeout=timeout or self.timeout, **kw)

    def psutil(self):
        """Return the psutil module if allowed and importable, else ``None``."""
        if not self.use_psutil:
            return None
        try:
            import psutil  # type: ignore[import-not-found]
        except Exception:  # pragma: no cover - depends on host
            return None
        return psutil


@dataclass
class Collected:
    data: Any
    backend: str | None = None
    warnings: list[str] = field(default_factory=list)


class CollectorError(RuntimeError):
    """Raised by a collector when no backend could produce data."""


CollectorFn = Callable[[CollectContext], Collected]


def run_collector(name: str, fn: CollectorFn, ctx: CollectContext) -> CollectorResult:
    """Run one collector, isolating failures and timing it."""
    start = time.perf_counter()
    try:
        res = fn(ctx)
        return CollectorResult(
            name=name,
            ok=True,
            data=to_jsonable(res.data),
            warnings=list(res.warnings),
            backend=res.backend,
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
        )
    except Exception as exc:  # noqa: BLE001 - fault isolation is the point
        tb = traceback.format_exception_only(type(exc), exc)[-1].strip()
        return CollectorResult(
            name=name,
            ok=False,
            data=None,
            error=tb,
            duration_ms=round((time.perf_counter() - start) * 1000, 2),
        )
