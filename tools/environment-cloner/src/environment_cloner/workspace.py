"""Managed workspace: layout, clone metadata, and a lock-protected registry.

Layout::

    <workspace>/
      registry.json            index of clones (updated under registry.lock)
      registry.lock
      objects/ab/cdef...       content-addressed blobs shared by all clones
      clones/<id>/
        meta.json              CloneMeta
        tree/                  the sandbox copy (cwd for runs)
        checkpoints/<cp>.json  file indexes (``base`` = state at clone time)
        runs.jsonl             run log
        runs/<run-id>.out|.err captured output
        venv/                  optional virtual environment
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .locking import FileLock
from .store import BlobStore

ENV_HOME = "IRONTOOLS_CLONER_HOME"


class CloneNotFound(KeyError):
    pass


def default_workspace() -> Path:
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env).expanduser()
    return Path.home() / ".irontools" / "clones"


_TTL_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*$", re.IGNORECASE)
_TTL_MULT = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_ttl(value: str | float | int | None) -> float | None:
    """Parse ``"90"``, ``"30m"``, ``"2h"``, ``"7d"``, ``"1w"`` into seconds; ``None``/"0"/"never" → no TTL."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid TTL {value!r} (examples: 90, 30m, 2h, 7d)")
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if str(value).strip().lower() in ("", "0", "none", "never"):
        return None
    m = _TTL_RE.match(str(value))
    if not m:
        raise ValueError(f"invalid TTL {value!r} (examples: 90, 30m, 2h, 7d)")
    seconds = float(m.group(1)) * _TTL_MULT[m.group(2).lower()]
    return seconds if seconds > 0 else None


def slugify(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return s[:32] or "clone"


def new_id(name: str) -> str:
    return f"{slugify(name)}-{time.strftime('%Y%m%d')}-{secrets.token_hex(3)}"


@dataclass
class CloneMeta:
    id: str
    name: str
    source: str
    created: float
    strategy: str = "auto"
    link_mode: str = "auto"
    clone_strategy: str = "copy"
    ttl: float | None = None
    expires: float | None = None
    labels: dict[str, str] = field(default_factory=dict)
    parent: str | None = None
    venv: str | None = None
    base_venv: str | None = None
    share_pip_cache: bool = True
    pip_cache_dir: str | None = None
    excludes: dict[str, Any] = field(default_factory=dict)
    file_count: int = 0
    bytes: int = 0
    linked_files: int = 0
    copied_files: int = 0
    reflinked_files: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CloneMeta":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})

    def expired(self, now: float | None = None) -> bool:
        return self.expires is not None and (now if now is not None else time.time()) >= self.expires


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(2)}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, sort_keys=False), encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: target briefly opened by a reader
                time.sleep(0.01 * (attempt + 1))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def read_json(path: Path, default: Any = None) -> Any:
    for attempt in range(10):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (PermissionError, ValueError):
            time.sleep(0.01 * (attempt + 1))
    return json.loads(path.read_text(encoding="utf-8"))


def rmtree_force(path: Path) -> None:
    """``shutil.rmtree`` that also removes read-only files (Windows)."""

    def onerror(func, p, _exc):  # type: ignore[no-untyped-def]
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass

    if not path.exists():
        return
    try:
        shutil.rmtree(path, onexc=onerror)  # type: ignore[call-arg]
    except TypeError:  # Python < 3.12
        shutil.rmtree(path, onerror=onerror)


class Workspace:
    def __init__(self, root: str | os.PathLike[str] | None = None) -> None:
        self.root = Path(root) if root is not None else default_workspace()
        self.root = self.root.expanduser().resolve()
        self.store = BlobStore(self.root / "objects")
        self.lock = FileLock(self.root / "registry.lock")

    # ------------------------------------------------------------------ paths
    @property
    def registry_path(self) -> Path:
        return self.root / "registry.json"

    @property
    def clones_dir(self) -> Path:
        return self.root / "clones"

    @property
    def pip_cache_dir(self) -> Path:
        return self.root / "pip-cache"

    def clone_dir(self, clone_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", clone_id):
            raise ValueError(f"invalid clone id {clone_id!r}")
        return self.clones_dir / clone_id

    def tree_dir(self, clone_id: str) -> Path:
        return self.clone_dir(clone_id) / "tree"

    def checkpoints_dir(self, clone_id: str) -> Path:
        return self.clone_dir(clone_id) / "checkpoints"

    # ------------------------------------------------------------------ registry
    def _read_registry(self) -> dict[str, Any]:
        data = read_json(self.registry_path, default=None)
        if not isinstance(data, dict) or "clones" not in data:
            data = {"version": 1, "clones": {}}
        return data

    def registry(self) -> dict[str, dict[str, Any]]:
        return self._read_registry()["clones"]

    def register(self, meta: CloneMeta) -> None:
        with self.lock:
            reg = self._read_registry()
            reg["clones"][meta.id] = {"id": meta.id, "name": meta.name, "source": meta.source, "created": meta.created,
                                      "expires": meta.expires, "labels": meta.labels, "parent": meta.parent}
            write_json_atomic(self.registry_path, reg)

    def unregister(self, clone_id: str) -> None:
        with self.lock:
            reg = self._read_registry()
            reg["clones"].pop(clone_id, None)
            write_json_atomic(self.registry_path, reg)

    # ------------------------------------------------------------------ metadata
    def save_meta(self, meta: CloneMeta) -> None:
        write_json_atomic(self.clone_dir(meta.id) / "meta.json", meta.to_dict())

    def load_meta(self, clone_id: str) -> CloneMeta:
        p = self.clone_dir(clone_id) / "meta.json"
        data = read_json(p)
        if data is None:
            raise CloneNotFound(clone_id)
        return CloneMeta.from_dict(data)

    def resolve(self, ref: str) -> CloneMeta:
        """Find a clone by exact id, unique id prefix, or unique name."""
        try:
            return self.load_meta(ref)
        except (CloneNotFound, ValueError):
            pass
        ids = self.list_ids()
        named = []
        for i in ids:
            try:
                if self.load_meta(i).name == ref:
                    named.append(i)
            except CloneNotFound:
                continue
        # an exact, unique name wins over id prefixes ("demo" vs "demo-fork1-...")
        matches = named if len(named) == 1 else [i for i in ids if i.startswith(ref)] or named
        if len(matches) == 1:
            return self.load_meta(matches[0])
        if not matches:
            raise CloneNotFound(f"no clone matches {ref!r}")
        raise CloneNotFound(f"{ref!r} is ambiguous: {', '.join(sorted(matches))}")

    def list_ids(self) -> list[str]:
        ids = set(self.registry())
        if self.clones_dir.is_dir():
            ids |= {p.name for p in self.clones_dir.iterdir() if (p / "meta.json").is_file()}
        return sorted(ids)

    def list_meta(self) -> list[CloneMeta]:
        out = []
        for i in self.list_ids():
            try:
                out.append(self.load_meta(i))
            except CloneNotFound:
                continue
        out.sort(key=lambda m: (m.created, m.id))
        return out
