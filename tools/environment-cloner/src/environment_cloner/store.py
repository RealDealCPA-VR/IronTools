"""Content-addressed blob store (sha256) with fan-out directories and atomic writes."""

from __future__ import annotations

import os
import secrets
import shutil
import tempfile
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from .fileset import sha256_bytes, sha256_file


class BlobNotFound(KeyError):
    pass


class BlobStore:
    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)

    def path_for(self, sha: str) -> Path:
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValueError(f"invalid sha256: {sha!r}")
        return self.root / sha[:2] / sha[2:]

    def has(self, sha: str) -> bool:
        return self.path_for(sha).is_file()

    def _commit_tmp(self, tmp: Path, sha: str) -> bool:
        """Move *tmp* into place; returns True when a new blob was written."""
        dest = self.path_for(sha)
        if dest.exists():
            tmp.unlink(missing_ok=True)
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(tmp, dest)
        except OSError:
            tmp.unlink(missing_ok=True)
            if not dest.exists():
                raise
            return False
        return True

    def put_file(self, path: str | os.PathLike[str], sha: str | None = None) -> tuple[str, bool]:
        """Store a file's content. Returns ``(sha256, newly_written)``."""
        sha = sha or sha256_file(path)
        if self.has(sha):
            self._touch(sha)
            return sha, False
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.root, prefix=".tmp-")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copyfile(path, tmp)
            actual = sha256_file(tmp)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        if actual != sha:  # file changed while we were copying it
            sha = actual
        return sha, self._commit_tmp(tmp, sha)

    def put_bytes(self, data: bytes) -> str:
        sha = sha256_bytes(data)
        if self.has(sha):
            self._touch(sha)
            return sha
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.root, prefix=".tmp-")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        self._commit_tmp(tmp, sha)
        return sha

    def _touch(self, sha: str) -> None:
        """Refresh a re-used blob's mtime so a concurrent gc's grace period protects it."""
        try:
            os.utime(self.path_for(sha))
        except OSError:
            pass

    def get_bytes(self, sha: str) -> bytes:
        p = self.path_for(sha)
        try:
            return p.read_bytes()
        except FileNotFoundError as exc:
            raise BlobNotFound(sha) from exc

    def materialize(self, sha: str, dest: str | os.PathLike[str], mode: int | None = None) -> None:
        """Write blob *sha* to *dest* (atomically replacing any existing file)."""
        src = self.path_for(sha)
        if not src.is_file():
            raise BlobNotFound(sha)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{secrets.token_hex(2)}.restore-tmp")
        try:
            shutil.copyfile(src, tmp)
            if mode is not None:
                try:
                    os.chmod(tmp, mode)
                except OSError:
                    pass
            _replace(tmp, dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def iter_blobs(self) -> Iterator[str]:
        if not self.root.is_dir():
            return
        for sub in sorted(self.root.iterdir()):
            if sub.is_dir() and len(sub.name) == 2:
                for f in sorted(sub.iterdir()):
                    if f.is_file():
                        yield sub.name + f.name

    def size(self) -> int:
        total = 0
        for sha in self.iter_blobs():
            try:
                total += self.path_for(sha).stat().st_size
            except OSError:
                pass
        return total

    def gc(self, keep: Iterable[str], dry_run: bool = False, min_age: float = 0.0, now: float | None = None) -> tuple[int, int]:
        """Delete blobs not in *keep* and older than *min_age* seconds (a grace period that
        protects blobs written by a clone/checkpoint still in progress).
        Returns ``(removed_count, removed_bytes)``."""
        keep_set = set(keep)
        removed = freed = 0
        now = time.time() if now is None else now
        for sha in list(self.iter_blobs()):
            if sha in keep_set:
                continue
            p = self.path_for(sha)
            try:
                st = p.stat()
                if min_age > 0 and now - st.st_mtime < min_age:
                    continue
                size = st.st_size
                if not dry_run:
                    p.unlink()
                removed += 1
                freed += size
            except OSError:
                continue
        if not dry_run and self.root.is_dir():
            for sub in self.root.iterdir():
                if sub.is_dir():
                    try:
                        sub.rmdir()  # only succeeds when empty
                    except OSError:
                        pass
        return removed, freed


def _replace(tmp: Path, dest: Path) -> None:
    try:
        os.replace(tmp, dest)
    except PermissionError:
        # read-only destination on Windows: make writable and retry
        try:
            os.chmod(dest, 0o666)
        except OSError:
            pass
        os.replace(tmp, dest)
