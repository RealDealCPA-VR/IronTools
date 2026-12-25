"""Scanning project trees into hashed file indexes."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .gitignore import IgnoreMatcher

CHUNK = 1024 * 1024


@dataclass(frozen=True)
class FileEntry:
    path: str  # posix, relative to the scanned root
    size: int
    sha256: str
    mode: int  # permission bits (st_mode & 0o777)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "FileEntry":
        return cls(path=d["path"], size=int(d["size"]), sha256=d["sha256"], mode=int(d.get("mode", 0o644)))


def sha256_file(path: str | os.PathLike[str]) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def entry_for(root: Path, rel: str) -> FileEntry | None:
    full = root / rel
    try:
        st = full.stat()
    except OSError:
        return None  # broken symlink or vanished
    if not stat.S_ISREG(st.st_mode):
        return None
    return FileEntry(path=rel, size=st.st_size, sha256=sha256_file(full), mode=stat.S_IMODE(st.st_mode))


def scan_tree(root: str | os.PathLike[str], matcher: IgnoreMatcher | None = None) -> list[FileEntry]:
    """Return a sorted list of :class:`FileEntry` for every non-ignored regular file."""
    root = Path(root)
    matcher = matcher or IgnoreMatcher(root)
    out = []
    for rel in matcher.walk():
        e = entry_for(root, rel)
        if e is not None:
            out.append(e)
    out.sort(key=lambda e: e.path)
    return out


def index_of(entries: Iterable[FileEntry]) -> dict[str, FileEntry]:
    return {e.path: e for e in entries}


def index_to_json(index: dict[str, FileEntry]) -> dict[str, dict[str, Any]]:
    return {p: {"sha256": e.sha256, "size": e.size, "mode": e.mode} for p, e in sorted(index.items())}


def index_from_json(data: dict[str, dict[str, Any]]) -> dict[str, FileEntry]:
    return {p: FileEntry(path=p, size=int(v["size"]), sha256=v["sha256"], mode=int(v.get("mode", 0o644))) for p, v in data.items()}


def tree_bytes(entries: Iterable[FileEntry]) -> int:
    return sum(e.size for e in entries)


def dir_size(path: str | os.PathLike[str]) -> int:
    """Total size of all files below *path* (best effort; hardlinked files counted once)."""
    total = 0
    seen: set[tuple[int, int]] = set()
    for dirpath, _dirs, files in os.walk(path):
        for f in files:
            try:
                st = os.lstat(os.path.join(dirpath, f))
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if st.st_ino and st.st_nlink > 1:
                if key in seen:
                    continue
                seen.add(key)
            total += st.st_size
    return total
