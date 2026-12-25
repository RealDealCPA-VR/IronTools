"""Creating clones (sandbox copies of a project) and forks (clones of clones).

Supports Copy-on-Write (CoW) cloning via Linux ``FICLONE`` ioctl and macOS ``clonefile(2)``,
with automatic safe fallback to byte copy (keeping clones isolated and mutable), plus optional
hardlinking, shared ``PIP_CACHE_DIR`` wheel caching, and read-only base venv reuse.
"""

from __future__ import annotations

import ctypes
import fnmatch
import os
import shutil
import subprocess
import sys
import time
import venv as _venv
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import fcntl  # type: ignore[import-not-found]
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

from .fileset import FileEntry, index_of, index_to_json, scan_tree, tree_bytes
from .gitignore import DEFAULT_EXCLUDES, IgnoreMatcher
from .workspace import CloneMeta, Workspace, new_id, parse_ttl, rmtree_force, write_json_atomic

FICLONE = 0x40049409
LINK_MODES = ("auto", "copy", "hardlink", "reflink")
STRATEGIES = ("copy", "hardlink", "auto", "reflink")

_CLONEFILE_FN: Any = None
_CLONEFILE_CHECKED = False


class CloneError(RuntimeError):
    pass


@dataclass
class MaterializeStats:
    linked: int = 0
    copied: int = 0
    reflinked: int = 0
    clone_strategy: str = "copy"
    counts: dict[str, int] = field(default_factory=dict)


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


def _reflink_linux(src: Path, dst: Path) -> bool:
    """Attempt Linux CoW reflink via ``fcntl.ioctl(dst_fd, FICLONE, src_fd)`` with strict fd cleanup."""
    if fcntl is None or not hasattr(fcntl, "ioctl"):
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_fd = -1
    dst_fd = -1
    succeeded = False
    o_bin = getattr(os, "O_BINARY", 0)
    try:
        src_fd = os.open(src, os.O_RDONLY | o_bin)
        dst_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | o_bin, 0o666)
        fcntl.ioctl(dst_fd, FICLONE, src_fd)
        succeeded = True
    except (OSError, AttributeError, ValueError, TypeError):
        succeeded = False
    finally:
        if dst_fd >= 0:
            try:
                os.close(dst_fd)
            except OSError:
                pass
        if src_fd >= 0:
            try:
                os.close(src_fd)
            except OSError:
                pass
    if succeeded:
        try:
            shutil.copystat(src, dst)
        except OSError:
            pass
        return True
    try:
        dst.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def _load_macos_clonefile() -> Any:
    global _CLONEFILE_FN, _CLONEFILE_CHECKED
    if _CLONEFILE_CHECKED:
        return _CLONEFILE_FN
    _CLONEFILE_CHECKED = True
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = getattr(libc, "clonefile", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
            fn.restype = ctypes.c_int
            _CLONEFILE_FN = fn
    except (OSError, AttributeError, ValueError):
        _CLONEFILE_FN = None
    return _CLONEFILE_FN


def _clonefile_macos(src: Path, dst: Path) -> bool:
    """Attempt macOS APFS CoW ``clonefile(2)`` via ``ctypes``."""
    fn = _load_macos_clonefile()
    if fn is None:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        dst.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        rc = int(fn(os.fsencode(src), os.fsencode(dst), 0))
    except (OSError, ValueError, TypeError):
        rc = -1
    if rc == 0:
        return True
    try:
        dst.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def _try_cow_clone(src: Path, dst: Path) -> str | None:
    """Attempt platform CoW cloning; returns ``'reflink'``, ``'clonefile'``, or ``None``."""
    if sys.platform.startswith("linux"):
        if _reflink_linux(src, dst):
            return "reflink"
    elif sys.platform == "darwin":
        if _clonefile_macos(src, dst):
            return "clonefile"
    return None


def clone_file(src: Path, dst: Path, link_mode: str = "auto", *, allow_hardlink: bool = True) -> str:
    """Clone one file according to *link_mode*, returning the actual strategy used.

    - ``auto`` / ``reflink``: prefer CoW reflink (Linux) / clonefile (macOS), falling back
      cleanly to ``shutil.copy2`` so clones remain isolated and safely mutable.
    - ``hardlink``: use ``os.link`` when *allow_hardlink* is True, falling back to ``shutil.copy2``.
    - ``copy``: force full byte copy via ``shutil.copy2``.
    """
    if link_mode not in LINK_MODES:
        raise CloneError(f"unknown link_mode {link_mode!r}; use one of {LINK_MODES}")
    if link_mode == "copy":
        _copy_file(src, dst)
        return "copy"
    if link_mode == "hardlink":
        if allow_hardlink and _link_file(src, dst):
            return "hardlink"
        _copy_file(src, dst)
        return "copy"
    # link_mode in ("auto", "reflink"): CoW first, then isolated copy fallback
    cow = _try_cow_clone(src, dst)
    if cow is not None:
        return cow
    _copy_file(src, dst)
    return "copy"


def _dominant_strategy(counts: Mapping[str, int]) -> str:
    for strat in ("reflink", "clonefile", "hardlink", "copy"):
        if counts.get(strat, 0) > 0:
            return strat
    return "copy"


def materialize_tree_stats(
    source: Path,
    dest: Path,
    entries: Iterable[FileEntry],
    link_mode: str = "auto",
    link_globs: Iterable[str] = (),
) -> MaterializeStats:
    """Materialize *entries* from *source* into *dest* and return detailed :class:`MaterializeStats`."""
    if link_mode not in LINK_MODES:
        raise CloneError(f"unknown strategy {link_mode!r}; use one of {LINK_MODES}")
    globs = list(link_globs)
    counts: dict[str, int] = {"reflink": 0, "clonefile": 0, "hardlink": 0, "copy": 0}
    for e in entries:
        src, dst = source / e.path, dest / e.path
        allow_hl = (not globs) or any(fnmatch.fnmatch(e.path, g) for g in globs)
        used = clone_file(src, dst, link_mode, allow_hardlink=allow_hl)
        counts[used] = counts.get(used, 0) + 1
    linked = counts["hardlink"]
    reflinked = counts["reflink"] + counts["clonefile"]
    # CoW reflinks/clonefiles are isolated copies (mutating dst never mutates src)
    copied = reflinked + counts["copy"]
    return MaterializeStats(
        linked=linked,
        copied=copied,
        reflinked=reflinked,
        clone_strategy=_dominant_strategy(counts),
        counts=counts,
    )


def materialize_tree(
    source: Path,
    dest: Path,
    entries: Iterable[FileEntry],
    strategy: str = "copy",
    link_globs: Iterable[str] = (),
) -> tuple[int, int]:
    """Copy/link *entries* from *source* into *dest*. Returns ``(linked, copied)``."""
    st = materialize_tree_stats(source, dest, entries, link_mode=strategy, link_globs=link_globs)
    return st.linked, st.copied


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


def _find_site_packages(env_dir: Path) -> Path | None:
    win = env_dir / "Lib" / "site-packages"
    if win.is_dir():
        return win
    lib_dir = env_dir / "lib"
    if lib_dir.is_dir():
        for cand in sorted(lib_dir.glob("python*/site-packages")):
            if cand.is_dir():
                return cand
    return None


def _attach_readonly_base_venv(clone_env_dir: Path, base_venv: Path) -> Path:
    """Link a clone's own thin venv to *base_venv*'s site-packages via a ``.pth`` file.

    Packages installed in *base_venv* become importable immediately while any writes or new
    installs target the clone's own site-packages, keeping *base_venv* untouched.
    """
    base_resolved = base_venv.expanduser().resolve()
    if not base_resolved.is_dir():
        raise CloneError(f"base venv directory not found: {base_resolved}")
    base_sp = _find_site_packages(base_resolved)
    if base_sp is None:
        raise CloneError(f"base venv has no site-packages directory: {base_resolved}")
    clone_sp = _find_site_packages(clone_env_dir)
    if clone_sp is None:
        raise CloneError(f"clone venv has no site-packages directory: {clone_env_dir}")
    pth_file = clone_sp / "_irontools_base_venv.pth"
    pth_file.write_text(str(base_sp) + "\n", encoding="utf-8")
    return base_resolved


def install_requirements(
    python: Path,
    requirements: Path,
    timeout: float = 1800,
    extra_args: Iterable[str] = (),
    pip_cache_dir: str | os.PathLike[str] | None = None,
) -> subprocess.CompletedProcess:
    """``python -m pip install -r requirements`` (network access is up to the caller)."""
    env = dict(os.environ)
    if pip_cache_dir is not None:
        cache_path = Path(pip_cache_dir)
        cache_path.mkdir(parents=True, exist_ok=True)
        env["PIP_CACHE_DIR"] = str(cache_path)
    return subprocess.run(
        [str(python), "-m", "pip", "install", "-r", str(requirements), *extra_args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )


def create_clone(
    source: str | os.PathLike[str],
    ws: Workspace,
    *,
    name: str | None = None,
    ttl: str | float | None = None,
    labels: Mapping[str, str] | None = None,
    strategy: str | None = None,
    link_mode: str | None = None,
    link_globs: Iterable[str] = (),
    use_gitignore: bool = True,
    defaults: Iterable[str] = DEFAULT_EXCLUDES,
    extra_excludes: Iterable[str] = (),
    venv: bool = False,
    venv_with_pip: bool = True,
    install: bool = False,
    requirements: str | None = None,
    share_pip_cache: bool = True,
    reuse_venv: str | os.PathLike[str] | None = None,
    clone_id: str | None = None,
) -> CloneMeta:
    """Create a disposable copy of *source* inside the workspace."""
    if link_mode is not None and strategy is not None and link_mode != strategy:
        raise CloneError(f"conflicting link_mode={link_mode!r} and strategy={strategy!r}")
    eff_mode = link_mode if link_mode is not None else (strategy if strategy is not None else "auto")
    if eff_mode not in LINK_MODES:
        raise CloneError(f"unknown link_mode {eff_mode!r}; use one of {LINK_MODES}")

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

    pip_cache: str | None = None
    if share_pip_cache:
        ws.pip_cache_dir.mkdir(parents=True, exist_ok=True)
        pip_cache = str(ws.pip_cache_dir)

    try:
        mat = materialize_tree_stats(src, tree, entries, link_mode=eff_mode, link_globs=link_globs)
        meta = CloneMeta(
            id=cid,
            name=name or src.name,
            source=str(src),
            created=round(now, 3),
            strategy=eff_mode,
            link_mode=eff_mode,
            clone_strategy=mat.clone_strategy,
            ttl=seconds,
            expires=round(now + seconds, 3) if seconds else None,
            labels=dict(labels or {}),
            share_pip_cache=share_pip_cache,
            pip_cache_dir=pip_cache,
            excludes=excludes,
            file_count=len(entries),
            bytes=tree_bytes(entries),
            linked_files=mat.linked,
            copied_files=mat.copied,
            reflinked_files=mat.reflinked,
        )
        _store_baseline(ws, cid, tree, entries, f"baseline of {src}")
        if venv or reuse_venv is not None:
            env_dir = cdir / "venv"
            py = create_venv(env_dir, with_pip=venv_with_pip or install)
            meta.venv = str(env_dir)
            if reuse_venv is not None:
                meta.base_venv = str(_attach_readonly_base_venv(env_dir, Path(reuse_venv)))
            if install:
                req = tree / (requirements or "requirements.txt")
                if requirements is not None and not req.is_file():
                    raise CloneError(f"requirements file not found: {requirements}")
                if req.is_file():
                    r = install_requirements(py, req, pip_cache_dir=pip_cache)
                    (cdir / "venv-install.log").write_text(r.stdout + "\n" + r.stderr, encoding="utf-8")
                    if r.returncode != 0:
                        raise CloneError(f"pip install failed (see {cdir / 'venv-install.log'})")
        ws.save_meta(meta)
        ws.register(meta)
    except BaseException:
        rmtree_force(cdir)
        raise
    return meta


def _copy_tree_exact(src: Path, dst: Path, link_mode: str = "auto") -> tuple[str, int]:
    counts: dict[str, int] = {"reflink": 0, "clonefile": 0, "copy": 0}

    def copy_fn(s: str, d: str) -> None:
        used = clone_file(Path(s), Path(d), link_mode=link_mode if link_mode in ("auto", "reflink", "copy") else "auto")
        counts[used] = counts.get(used, 0) + 1

    shutil.copytree(src, dst, symlinks=True, copy_function=copy_fn)
    return _dominant_strategy(counts), counts["reflink"] + counts["clonefile"]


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
            used_strat, reflinked_count = _copy_tree_exact(parent_tree, cdir / "tree")
            pcp = ws.checkpoints_dir(parent.id)
            if pcp.is_dir():
                shutil.copytree(pcp, cdir / "checkpoints")
            now = time.time()
            matcher = clone_matcher(cdir / "tree", parent.excludes)
            entries = scan_tree(cdir / "tree", matcher)
            meta = CloneMeta(
                id=cid,
                name=base_name,
                source=parent.source,
                created=round(now, 3),
                strategy="fork",
                link_mode="auto",
                clone_strategy=used_strat,
                ttl=seconds,
                expires=round(now + seconds, 3) if seconds else None,
                labels={**parent.labels, **dict(labels or {}), "fork_of": parent.id},
                parent=parent.id,
                share_pip_cache=parent.share_pip_cache,
                pip_cache_dir=parent.pip_cache_dir,
                excludes=parent.excludes,
                file_count=len(entries),
                bytes=tree_bytes(entries),
                copied_files=len(entries),
                reflinked_files=reflinked_count,
            )
            _store_baseline(ws, cid, cdir / "tree", entries, f"fork point of {parent.id}", cp_id="fork-point")
            if parent.venv:
                # venvs are not relocatable: create a fresh one for the fork
                py_dir = cdir / "venv"
                create_venv(py_dir, with_pip=False)
                meta.venv = str(py_dir)
                if parent.base_venv and Path(parent.base_venv).is_dir():
                    meta.base_venv = str(_attach_readonly_base_venv(py_dir, Path(parent.base_venv)))
            ws.save_meta(meta)
            ws.register(meta)
            return meta
        except BaseException:
            rmtree_force(cdir)
            raise

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, n))) as pool:
        return list(pool.map(make, range(n)))

