"""Checkpoints: content-addressed snapshots of a clone's file state, and restore."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from .clone import clone_matcher
from .fileset import FileEntry, index_from_json, index_of, index_to_json, scan_tree, tree_bytes
from .locking import FileLock
from .workspace import CloneMeta, Workspace, read_json, write_json_atomic


class CheckpointError(KeyError):
    pass


def _clone_lock(ws: Workspace, clone_id: str) -> FileLock:
    return FileLock(ws.clone_dir(clone_id) / "clone.lock")


def current_index(ws: Workspace, meta: CloneMeta) -> dict[str, FileEntry]:
    tree = ws.tree_dir(meta.id)
    return index_of(scan_tree(tree, clone_matcher(tree, meta.excludes)))


def create_checkpoint(ws: Workspace, ref: str, message: str = "", cp_id: str | None = None) -> dict[str, Any]:
    """Snapshot the clone's current files into the blob store; returns the checkpoint summary."""
    meta = ws.resolve(ref)
    tree = ws.tree_dir(meta.id)
    with _clone_lock(ws, meta.id):
        entries = scan_tree(tree, clone_matcher(tree, meta.excludes))
        new_blobs = new_bytes = 0
        for idx, e in enumerate(entries):
            sha, new = ws.store.put_file(tree / e.path, e.sha256)
            if sha != e.sha256:  # changed while checkpointing; record what was stored
                sz = ws.store.path_for(sha).stat().st_size
                entries[idx] = FileEntry(path=e.path, size=sz, sha256=sha, mode=e.mode)
            else:
                sz = e.size
            if new:
                new_blobs += 1
                new_bytes += sz
        cdir = ws.checkpoints_dir(meta.id)
        if cp_id is None:
            nums = [int(m.group(1)) for p in cdir.glob("cp-*.json") if (m := re.match(r"cp-(\d+)$", p.stem))]
            cp_id = f"cp-{(max(nums) + 1) if nums else 1:04d}"
        elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", cp_id):
            raise CheckpointError(f"invalid checkpoint id {cp_id!r}")
        cp = {"id": cp_id, "message": message, "created": round(time.time(), 3), "files": index_to_json(index_of(entries)),
              "file_count": len(entries), "bytes": tree_bytes(entries), "new_blobs": new_blobs, "new_bytes": new_bytes}
        write_json_atomic(cdir / f"{cp_id}.json", cp)
    return {k: v for k, v in cp.items() if k != "files"}


def list_checkpoints(ws: Workspace, ref: str) -> list[dict[str, Any]]:
    meta = ws.resolve(ref)
    out = []
    for p in ws.checkpoints_dir(meta.id).glob("*.json"):
        d = read_json(p, {})
        if d:
            out.append({k: v for k, v in d.items() if k != "files"})
    out.sort(key=lambda d: (d.get("created", 0), d.get("id", "")))
    return out


def load_checkpoint(ws: Workspace, clone_id: str, cp_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", cp_id):
        raise CheckpointError(f"invalid checkpoint id {cp_id!r}")
    d = read_json(ws.checkpoints_dir(clone_id) / f"{cp_id}.json")
    if d is None:
        raise CheckpointError(f"clone {clone_id} has no checkpoint {cp_id!r}")
    return d


def checkpoint_index(ws: Workspace, clone_id: str, cp_id: str) -> dict[str, FileEntry]:
    return index_from_json(load_checkpoint(ws, clone_id, cp_id)["files"])


def restore_checkpoint(ws: Workspace, ref: str, cp_id: str, dry_run: bool = False) -> dict[str, Any]:
    """Make the clone's tree match checkpoint *cp_id*.

    Files not in the checkpoint are deleted (ignored files such as build outputs are left alone),
    files whose content differs are rewritten from the blob store.
    """
    meta = ws.resolve(ref)
    tree = ws.tree_dir(meta.id)
    with _clone_lock(ws, meta.id):
        target = checkpoint_index(ws, meta.id, cp_id)
        current = current_index(ws, meta)
        write = sorted(p for p, e in target.items() if p not in current or current[p].sha256 != e.sha256)
        mode_only = sorted(p for p, e in target.items() if p in current and current[p].sha256 == e.sha256 and current[p].mode != e.mode)
        delete = sorted(p for p in current if p not in target)
        missing_blobs = [p for p in write if not ws.store.has(target[p].sha256)]
        if missing_blobs:
            raise CheckpointError(f"blob store is missing content for: {', '.join(missing_blobs[:5])}")
        if not dry_run:
            for p in write:
                ws.store.materialize(target[p].sha256, tree / p, target[p].mode)
            for p in mode_only:
                try:
                    (tree / p).chmod(target[p].mode)
                except OSError:
                    pass
            for p in delete:
                f = tree / p
                try:
                    f.chmod(0o666)
                except OSError:
                    pass
                f.unlink(missing_ok=True)
                _prune_empty_dirs(f.parent, tree)
    return {"clone": meta.id, "checkpoint": cp_id, "dry_run": dry_run, "written": write, "deleted": delete, "mode_changed": mode_only}


def _prune_empty_dirs(d: Path, stop: Path) -> None:
    d, stop = d.resolve(), stop.resolve()
    while d != stop and stop in d.parents:
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent
