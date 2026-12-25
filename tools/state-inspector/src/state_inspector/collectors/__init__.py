"""Collector registry. Each collector is independent and fault tolerant."""

from __future__ import annotations

from .base import CollectContext, Collected, CollectorError, CollectorFn, run_collector
from .databases import collect_databases, inspect_sqlite
from .dependencies import analyze_dependencies, collect_dependencies, installed_python_packages
from .environment import collect_environment
from .git import collect_git
from .network import collect_network
from .processes import collect_processes
from .runtimes import collect_runtimes
from .services import collect_services
from .system import collect_system

# Order matters: network runs before databases so DB server detection reuses listeners.
COLLECTORS: dict[str, CollectorFn] = {
    "system": collect_system,
    "processes": collect_processes,
    "network": collect_network,
    "services": collect_services,
    "runtimes": collect_runtimes,
    "environment": collect_environment,
    "databases": collect_databases,
    "dependencies": collect_dependencies,
    "git": collect_git,
}

DESCRIPTIONS: dict[str, str] = {
    "system": "OS, CPU count, memory, disks, uptime",
    "processes": "running processes (pid, name, cmdline, user, memory)",
    "network": "listening TCP/UDP sockets and owning processes",
    "services": "OS services (Windows SCM, systemd, launchd)",
    "runtimes": "toolchains on PATH and their versions",
    "environment": "environment variables (secrets masked) and PATH entries",
    "databases": "SQLite files (schema, row counts) and DB servers by port/process",
    "dependencies": "declared vs installed dependencies and issues",
    "git": "git branch, dirty files, ahead/behind, last commit",
}


def collect(name: str, ctx: CollectContext | None = None):
    """Run a single collector by name and return its :class:`CollectorResult`."""
    if name not in COLLECTORS:
        raise KeyError(f"unknown collector {name!r}; known: {', '.join(COLLECTORS)}")
    return run_collector(name, COLLECTORS[name], ctx or CollectContext())


__all__ = [
    "COLLECTORS",
    "DESCRIPTIONS",
    "CollectContext",
    "Collected",
    "CollectorError",
    "analyze_dependencies",
    "collect",
    "inspect_sqlite",
    "installed_python_packages",
    "run_collector",
]
