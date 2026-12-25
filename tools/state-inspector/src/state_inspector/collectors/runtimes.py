"""Runtime / application collector: discovers toolchains on PATH and their versions."""

from __future__ import annotations

import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .. import runner as _runner
from ..models import RuntimeInfo
from .base import CollectContext, Collected


@dataclass(frozen=True)
class RuntimeSpec:
    name: str
    executables: tuple[str, ...]
    args: tuple[str, ...] = ("--version",)
    pattern: str = r"(\d+\.\d+(?:\.\d+)?(?:[\w.+-]*)?)"


RUNTIMES: tuple[RuntimeSpec, ...] = (
    RuntimeSpec("python", ("python3", "python", "py")),
    RuntimeSpec("pip", ("pip3", "pip")),
    RuntimeSpec("uv", ("uv",)),
    RuntimeSpec("node", ("node",)),
    RuntimeSpec("npm", ("npm",)),
    RuntimeSpec("pnpm", ("pnpm",)),
    RuntimeSpec("yarn", ("yarn",)),
    RuntimeSpec("bun", ("bun",)),
    RuntimeSpec("deno", ("deno",)),
    RuntimeSpec("git", ("git",)),
    RuntimeSpec("docker", ("docker",)),
    RuntimeSpec("podman", ("podman",)),
    RuntimeSpec("kubectl", ("kubectl",), ("version", "--client")),
    RuntimeSpec("java", ("java",), ("-version",), r'version "?(\d+(?:\.\d+)*(?:[_+.\w-]*)?)'),
    RuntimeSpec("go", ("go",), ("version",), r"go(\d+\.\d+(?:\.\d+)?)"),
    RuntimeSpec("dotnet", ("dotnet",)),
    RuntimeSpec("rustc", ("rustc",)),
    RuntimeSpec("cargo", ("cargo",)),
    RuntimeSpec("ruby", ("ruby",)),
    RuntimeSpec("php", ("php",)),
    RuntimeSpec("perl", ("perl",), ("-e", "print $^V"), r"v?(\d+\.\d+(?:\.\d+)?)"),
    RuntimeSpec("gcc", ("gcc",)),
    RuntimeSpec("clang", ("clang",)),
    RuntimeSpec("make", ("make",)),
    RuntimeSpec("cmake", ("cmake",)),
    RuntimeSpec("sqlite3", ("sqlite3",)),
    RuntimeSpec("psql", ("psql",)),
    RuntimeSpec("mysql", ("mysql",)),
    RuntimeSpec("redis-server", ("redis-server",)),
    RuntimeSpec("pwsh", ("pwsh",)),
)


def extract_version(text: str, pattern: str = RuntimeSpec.pattern) -> str | None:
    m = re.search(pattern, text)
    return m.group(1).rstrip(".,") if m else None


def probe_runtime(spec: RuntimeSpec, ctx: CollectContext) -> RuntimeInfo:
    """Probe each candidate executable in turn; the first one reporting a version wins.

    (Candidates that are found but broken — e.g. Windows Store ``python3`` stubs — are
    skipped in favour of a working alternative, but reported if nothing works.)
    """
    first_failure: RuntimeInfo | None = None
    seen: set[str] = set()
    path_env = None
    if ctx.environ is not None:
        path_env = next((v for k, v in ctx.environ.items() if k.upper() == "PATH"), None)
    for exe in spec.executables:
        path = _runner.which(exe, path=path_env) if path_env is not None else _runner.which(exe)
        if not path:
            continue
        norm = os.path.normcase(path)
        if norm in seen:
            continue
        seen.add(norm)
        info = _probe_path(spec, path, ctx)
        if info.version:
            return info
        first_failure = first_failure or info
    return first_failure or RuntimeInfo(name=spec.name, found=False)


def _probe_path(spec: RuntimeSpec, path: str, ctx: CollectContext) -> RuntimeInfo:
    r = ctx.run([path, *spec.args], timeout=ctx.options.get("runtime_timeout", 5))
    text = (r.stdout + "\n" + r.stderr).strip()
    first = text.splitlines()[0][:200] if text else None
    if r.error or r.timed_out:
        return RuntimeInfo(name=spec.name, found=True, path=path, raw=first, error=r.error)
    version = extract_version(text, spec.pattern)
    return RuntimeInfo(name=spec.name, found=True, path=path, version=version, raw=first,
                       error=None if version else f"could not parse version (rc={r.returncode})")


def collect_runtimes(ctx: CollectContext) -> Collected:
    wanted = ctx.options.get("runtimes")
    wanted_low = {str(w).lower() for w in wanted} if wanted else None
    specs = [s for s in RUNTIMES if wanted_low is None or s.name.lower() in wanted_low]
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(specs)))) as pool:
        results = list(pool.map(lambda s: probe_runtime(s, ctx), specs))
    # the interpreter running the inspector is always known
    results.insert(
        0,
        RuntimeInfo(
            name="python (current)",
            found=True,
            path=sys.executable,
            version="{0}.{1}.{2}".format(*sys.version_info[:3]),
            raw=sys.version.splitlines()[0],
        ),
    )
    if not ctx.options.get("include_missing_runtimes", True):
        results = [r for r in results if r.found]
    return Collected(results, backend="path-probe")
