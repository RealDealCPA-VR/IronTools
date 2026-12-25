"""Typed records produced by the collectors.

Every record is a plain dataclass so it can be turned into JSON with :func:`to_jsonable`.
Snapshots store the JSON form; queries and diffs operate on that JSON form so that a
snapshot loaded from disk behaves exactly like a freshly collected one.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass, field
from typing import Any


def to_jsonable(obj: Any) -> Any:
    """Recursively convert dataclasses / paths / tuples / sets into JSON-compatible values."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, os.PathLike):
        return os.fspath(obj)
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        items = [to_jsonable(v) for v in obj]
        try:
            return sorted(items)
        except TypeError:
            return sorted(items, key=str)
    return obj


# --------------------------------------------------------------------------- commands


@dataclass
class CommandResult:
    argv: list[str]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    duration_ms: float = 0.0
    timed_out: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and not self.timed_out and self.returncode == 0


# --------------------------------------------------------------------------- system


@dataclass
class DiskInfo:
    mount: str
    total: int | None = None
    used: int | None = None
    free: int | None = None
    percent: float | None = None
    fstype: str | None = None


@dataclass
class SystemInfo:
    hostname: str
    os: str
    os_release: str
    os_version: str
    platform: str
    machine: str
    python_version: str
    python_implementation: str
    cpu_count: int | None = None
    memory_total: int | None = None
    memory_available: int | None = None
    memory_percent: float | None = None
    boot_time: float | None = None
    uptime_seconds: float | None = None
    load_average: list[float] | None = None
    disks: list[DiskInfo] = field(default_factory=list)


# --------------------------------------------------------------------------- processes


@dataclass
class ProcessInfo:
    pid: int
    name: str
    ppid: int | None = None
    cmdline: str | None = None
    user: str | None = None
    status: str | None = None
    cpu_percent: float | None = None
    memory_rss: int | None = None
    memory_percent: float | None = None
    started: str | None = None


# --------------------------------------------------------------------------- network


@dataclass
class Listener:
    protocol: str  # tcp, tcp6, udp, udp6
    address: str
    port: int
    pid: int | None = None
    process: str | None = None
    state: str | None = None


# --------------------------------------------------------------------------- services


@dataclass
class ServiceInfo:
    name: str
    status: str  # running | stopped | starting | stopping | paused | failed | unknown
    display_name: str | None = None
    manager: str | None = None  # sc | powershell | systemd | launchd | psutil
    pid: int | None = None
    start_type: str | None = None
    raw_state: str | None = None


# --------------------------------------------------------------------------- runtimes


@dataclass
class RuntimeInfo:
    name: str
    found: bool
    path: str | None = None
    version: str | None = None
    raw: str | None = None
    error: str | None = None


# --------------------------------------------------------------------------- environment


@dataclass
class EnvVar:
    name: str
    value: str
    masked: bool = False


@dataclass
class PathEntry:
    path: str
    exists: bool


@dataclass
class EnvironmentInfo:
    variables: list[EnvVar] = field(default_factory=list)
    path_entries: list[PathEntry] = field(default_factory=list)
    masked_count: int = 0


# --------------------------------------------------------------------------- databases


@dataclass
class ColumnInfo:
    name: str
    type: str
    notnull: bool = False
    default: str | None = None
    primary_key: bool = False


@dataclass
class IndexInfo:
    name: str
    unique: bool
    columns: list[str] = field(default_factory=list)


@dataclass
class TableInfo:
    name: str
    type: str = "table"  # table | view
    columns: list[ColumnInfo] = field(default_factory=list)
    indexes: list[IndexInfo] = field(default_factory=list)
    row_count: int | None = None


@dataclass
class SQLiteDatabase:
    path: str
    size: int
    tables: list[TableInfo] = field(default_factory=list)
    user_version: int | None = None
    journal_mode: str | None = None
    error: str | None = None


@dataclass
class DatabaseServer:
    engine: str
    port: int
    address: str | None = None
    pid: int | None = None
    process: str | None = None
    evidence: str = "port"  # port | process | port+process


@dataclass
class DatabasesInfo:
    sqlite: list[SQLiteDatabase] = field(default_factory=list)
    servers: list[DatabaseServer] = field(default_factory=list)


# --------------------------------------------------------------------------- dependencies


@dataclass
class Dependency:
    name: str
    spec: str
    ecosystem: str  # python | npm | go | cargo
    source: str
    kind: str = "runtime"  # runtime | dev | optional:<group> | build | peer
    marker: str | None = None
    extras: list[str] = field(default_factory=list)
    locked_version: str | None = None


@dataclass
class InstalledPackage:
    name: str
    version: str
    ecosystem: str
    location: str | None = None


@dataclass
class DependencyIssue:
    name: str
    ecosystem: str
    issue: str  # missing | version_mismatch | lock_mismatch | lock_drift | not_installed | parse_error | check_failed
    severity: str  # error | warning | info
    spec: str | None = None
    installed: str | None = None
    locked: str | None = None
    source: str | None = None
    message: str = ""


@dataclass
class DependencyReport:
    root: str
    manifests: list[str] = field(default_factory=list)
    declared: list[Dependency] = field(default_factory=list)
    installed: list[InstalledPackage] = field(default_factory=list)
    issues: list[DependencyIssue] = field(default_factory=list)
    python: str | None = None
    checked_ecosystems: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- git


@dataclass
class CommitInfo:
    sha: str
    author: str
    email: str
    date: str
    subject: str


@dataclass
class GitState:
    is_repo: bool
    root: str | None = None
    branch: str | None = None
    head: str | None = None
    detached: bool = False
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    dirty: bool = False
    staged: list[str] = field(default_factory=list)
    unstaged: list[str] = field(default_factory=list)
    untracked: list[str] = field(default_factory=list)
    conflicted: list[str] = field(default_factory=list)
    stash_count: int = 0
    remotes: dict[str, str] = field(default_factory=dict)
    last_commit: CommitInfo | None = None


# --------------------------------------------------------------------------- collectors


@dataclass
class CollectorResult:
    name: str
    ok: bool
    data: Any = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    backend: str | None = None
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)
