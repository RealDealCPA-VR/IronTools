"""Creating clones (sandbox copies of a project) and forks (clones of clones)."""

from __future__ import annotations

import fnmatch
import os
import shutil
import subprocess
import time
import venv as _venv
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .fileset import FileEntry, index_of, index_to_json, scan_tree, tree_bytes
from .gitignore import DEFAULT_EXCLUDES, IgnoreMatcher
from .workspace import CloneMeta, Workspace, new_id, parse_ttl, rmtree_force, write_json_atomic

STRATEGIES = ("copy", "hardlink", "auto")


class CloneError(RuntimeError):
    pass


def clone_matcher(root: Path, excludes: Mapping[str, Any]) -> IgnoreMatcher:
    """Build the ignore matcher a clone uses (same rules as when it was created)."""
    return IgnoreMatcher(
        root,
        use_gitignore=bool(excludes.get("gitignore", True)),
        defaults=tuple(excludes.get("defaults", DEFAULT_EXCLUDES)),
        extra=tuple(excludes.get("extra", ())),
    )


def _copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _link_file(src: Path, dst: Path) -> bool:
    """Hardlink *src* to *dst*; returns False when linking is impossible (caller copies)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
        return True
    except (OSError, NotImplementedError, AttributeError):
        return False


def materialize_tree(
    source: Path,
    dest: Path,
    entries: Iterable[FileEntry],
    strategy: str = "copy",
    link_globs: Iterable[str] = (),
) -> tuple[int, int]:
    """Copy/link *entries* from *source* into *dest*. Returns ``(linked, copied)``."""
    if strategy not in STRATEGIES:
        raise CloneError(f"unknown strategy {strategy!r}; use one of {STRATEGIES}")
    globs = list(link_globs)
    linked = copied = 0
    for e in entries:
        src, dst = source / e.path, dest / e.path
        want_link = strategy == "hardlink" and (not globs or any(fnmatch.fnmatch(e.path, g) for g in globs))
        if want_link and _link_file(src, dst):
            linked += 1
            continue
        _copy_file(src, dst)
        copied += 1
    return linked, copied


def _store_baseline(ws: Workspace, clone_id: str, tree: Path, entries: list[FileEntry], message: str, cp_id: str = "base") -> dict[str, Any]:
    new_blobs = 0
    for e in entries:
        _sha, new = ws.store.put_file(tree / e.path, e.sha256)
        new_blobs += int(new)
    cp = {"id": cp_id, "message": message, "created": round(time.time(), 3), "files": index_to_json(index_of(entries)),
          "file_count": len(entries), "bytes": tree_bytes(entries), "new_blobs": new_blobs}
    write_json_atomic(ws.checkpoints_dir(clone_id) / f"{cp_id}.json", cp)
    return cp


def create_venv(env_dir: Path, with_pip: bool = True, system_site_packages: bool = False) -> Path:
    """Create a virtual environment with the stdlib ``venv`` module; returns its python path."""
    builder = _venv.EnvBuilder(with_pip=with_pip, symlinks=os.name != "nt", system_site_packages=system_site_packages, clear=True)
    builder.create(str(env_dir))
    return venv_python(env_dir)


def venv_python(env_dir: Path) -> Path:
    win = env_dir / "Scripts" / "python.exe"
    return win if win.exists() or os.name == "nt" else env_dir / "bin" / "python"


def venv_bin(env_dir: Path) -> Path:
    return env_dir / ("Scripts" if os.name == "nt" else "bin")


def install_requirements(python: Path, requirements: Path, timeout: float = 1800, extra_args: Iterable[str] = ()) -> subprocess.CompletedProcess:
    """``python -m pip install -r requirements`` (network access is up to the caller)."""
    return subprocess.run([str(python), "-m", "pip", "install", "-r", str(requirements), *extra_args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def create_clone(
    source: str | os.PathLike[str],
    ws: Workspace,
    *,
    name: str | None = None,
    ttl: str | float | None = None,
    labels: Mapping[str, str] | None = None,
    strategy: str = "copy",
    link_globs: Iterable[str] = (),
    use_gitignore: bool = True,
    defaults: Iterable[str] = DEFAULT_EXCLUDES,
    extra_excludes: Iterable[str] = (),
    venv: bool = False,
    venv_with_pip: bool = True,
    install: bool = False,
    requirements: str | None = None,
    clone_id: str | None = None,
) -> CloneMeta:
    """Create a disposable copy of *source* inside the workspace."""
    src = Path(source).resolve()
    if not src.is_dir():
        raise CloneError(f"source {src} is not a directory")
    if ws.root == src:
        raise CloneError("workspace cannot be the same directory as the source project")
    extra = list(extra_excludes)
    try:  # never copy the workspace into itself
        rel_ws = ws.root.relative_to(src)
        extra.append("/" + rel_ws.as_posix() + "/")
    except ValueError:
        pass
    excludes = {"gitignore": use_gitignore, "defaults": list(defaults), "extra": extra}
    matcher = clone_matcher(src, excludes)
    entries = scan_tree(src, matcher)
    seconds = parse_ttl(ttl)
    now = time.time()
    cid = clone_id or new_id(name or src.name)
    cdir = ws.clone_dir(cid)
    if cdir.exists():
        raise CloneError(f"clone {cid} already exists")
    tree = ws.tree_dir(cid)
    tree.mkdir(parents=True)
    try:
        linked, copied = materialize_tree(src, tree, entries, strategy, link_globs)
        meta = CloneMeta(
            id=cid, name=name or src.name, source=str(src), created=round(now, 3), strategy=strategy,
            ttl=seconds, expires=round(now + seconds, 3) if seconds else None, labels=dict(labels or {}),
            excludes=excludes, file_count=len(entries), bytes=tree_bytes(entries), linked_files=linked, copied_files=copied,
        )
        _store_baseline(ws, cid, tree, entries, f"baseline of {src}")
        if venv:
            env_dir = cdir / "venv"
            py = create_venv(env_dir, with_pip=venv_with_pip or install)
            meta.venv = str(env_dir)
            if install:
                req = tree / (requirements or "requirements.txt")
                if requirements is not None and not req.is_file():
                    raise CloneError(f"requirements file not found: {requirements}")
                if req.is_file():
                    r = install_requirements(py, req)
                    (cdir / "venv-install.log").write_text(r.stdout + "\n" + r.stderr, encoding="utf-8")
                    if r.returncode != 0:
                        raise CloneError(f"pip install failed (see {cdir / 'venv-install.log'})")
        ws.save_meta(meta)
        ws.register(meta)
    except BaseException:
        rmtree_force(cdir)
        raise
    return meta


def _copy_tree_exact(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, symlinks=True, copy_function=shutil.copy2)


def fork_clone(
    ws: Workspace,
    ref: str,
    n: int = 1,
    *,
    name: str | None = None,
    ttl: str | float | None = None,
    labels: Mapping[str, str] | None = None,
    max_workers: int = 4,
) -> list[CloneMeta]:
    """Create *n* forks of an existing clone in parallel. Each fork keeps the parent's baseline
    (so diffs/patches still target the original source) and its checkpoints, and records a
    ``fork-point`` checkpoint of the parent's current state."""
    if n < 1:
        raise CloneError("n must be >= 1")
    parent = ws.resolve(ref)
    parent_tree = ws.tree_dir(parent.id)
    seconds = parse_ttl(ttl) if ttl is not None else parent.ttl

    def make(i: int) -> CloneMeta:
        if name:
            base_name = name if n == 1 else f"{name}-{i + 1}"
        else:
            base_name = f"{parent.name}-fork{i + 1}"
        cid = new_id(base_name)
        cdir = ws.clone_dir(cid)
        try:
            _copy_tree_exact(parent_tree, cdir / "tree")
            pcp = ws.checkpoints_dir(parent.id)
            if pcp.is_dir():
                shutil.copytree(pcp, cdir / "checkpoints")
            now = time.time()
            matcher = clone_matcher(cdir / "tree", parent.excludes)
            entries = scan_tree(cdir / "tree", matcher)
            meta = CloneMeta(
                id=cid, name=base_name, source=parent.source, created=round(now, 3), strategy="fork",
                ttl=seconds, expires=round(now + seconds, 3) if seconds else None,
                labels={**parent.labels, **dict(labels or {}), "fork_of": parent.id},
                parent=parent.id, excludes=parent.excludes, file_count=len(entries), bytes=tree_bytes(entries),
                copied_files=len(entries),
            )
            _store_baseline(ws, cid, cdir / "tree", entries, f"fork point of {parent.id}", cp_id="fork-point")
            if parent.venv:
                # venvs are not relocatable: create a fresh one for the fork
                py_dir = cdir / "venv"
                create_venv(py_dir, with_pip=False)
                meta.venv = str(py_dir)
            ws.save_meta(meta)
            ws.register(meta)
            return meta
        except BaseException:
            rmtree_force(cdir)
            raise

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, n))) as pool:
        return list(pool.map(make, range(n)))

