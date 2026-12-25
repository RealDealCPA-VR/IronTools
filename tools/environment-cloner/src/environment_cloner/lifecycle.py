"""Clone lifecycle: list, inspect, destroy, garbage collection and disk usage."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .checkpoint import list_checkpoints
from .diffing import diff_clone
from .fileset import dir_size
from .runner import list_runs
from .workspace import CloneMeta, CloneNotFound, Workspace, read_json, rmtree_force


def _human_age(seconds: float) -> str:
    seconds = abs(seconds)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds / size:.1f}{unit}"
    return f"{seconds:.0f}s"


def summarize(meta: CloneMeta, now: float | None = None) -> dict[str, Any]:
    now = now if now is not None else time.time()
    return {
        "id": meta.id,
        "name": meta.name,
        "source": meta.source,
        "created": meta.created,
        "age": _human_age(now - meta.created),
        "expires": meta.expires,
        "expires_in": None if meta.expires is None else (_human_age(meta.expires - now) if meta.expires > now else "expired"),
        "expired": meta.expired(now),
        "labels": meta.labels,
        "parent": meta.parent,
        "strategy": meta.strategy,
        "link_mode": meta.link_mode,
        "clone_strategy": meta.clone_strategy,
        "reflinked_files": meta.reflinked_files,
        "share_pip_cache": meta.share_pip_cache,
        "files": meta.file_count,
        "venv": bool(meta.venv),
    }


def list_clones(ws: Workspace, label: dict[str, str] | None = None) -> list[dict[str, Any]]:
    now = time.time()
    out = []
    for m in ws.list_meta():
        if label and any(m.labels.get(k) != v for k, v in label.items()):
            continue
        out.append(summarize(m, now))
    return out


def inspect_clone(ws: Workspace, ref: str, with_diff: bool = True) -> dict[str, Any]:
    meta = ws.resolve(ref)
    cdir = ws.clone_dir(meta.id)
    runs = list_runs(ws, meta.id)
    info: dict[str, Any] = {
        **summarize(meta),
        "meta": meta.to_dict(),
        "path": str(cdir),
        "tree": str(ws.tree_dir(meta.id)),
        "disk": {"tree": dir_size(ws.tree_dir(meta.id)), "venv": dir_size(meta.venv) if meta.venv and Path(meta.venv).exists() else 0},
        "checkpoints": list_checkpoints(ws, meta.id),
        "runs": {"count": len(runs), "last": runs[-1] if runs else None},
    }
    if with_diff:
        try:
            d = diff_clone(ws, meta.id, "base", include_text=False)
            info["changes_since_base"] = {k: d[k] for k in ("added", "removed", "modified", "insertions", "deletions")}
        except Exception as exc:  # noqa: BLE001
            info["changes_since_base"] = {"error": str(exc)}
    return info


def destroy_clone(ws: Workspace, ref: str) -> dict[str, Any]:
    meta = ws.resolve(ref)
    cdir = ws.clone_dir(meta.id)
    size = dir_size(cdir)
    rmtree_force(cdir)
    ws.unregister(meta.id)
    return {"destroyed": meta.id, "freed_bytes": size}


def referenced_blobs(ws: Workspace, exclude: set[str] | None = None) -> set[str]:
    keep: set[str] = set()
    if not ws.clones_dir.is_dir():
        return keep
    for cdir in ws.clones_dir.iterdir():
        if exclude and cdir.name in exclude:
            continue
        cp = cdir / "checkpoints"
        if not cp.is_dir():
            continue
        for f in cp.glob("*.json"):
            d = read_json(f, {}) or {}
            for v in (d.get("files") or {}).values():
                keep.add(v["sha256"])
    return keep


def gc(ws: Workspace, dry_run: bool = False, now: float | None = None, blob_grace: float = 600.0, include_blobs: bool = True) -> dict[str, Any]:
    """Destroy expired clones, remove orphaned clone dirs / registry entries and unreferenced blobs."""
    now = now if now is not None else time.time()
    report: dict[str, Any] = {"dry_run": dry_run, "expired": [], "orphans": [], "stale_registry": [], "blobs_removed": 0, "bytes_freed": 0}
    for m in ws.list_meta():
        if m.expired(now):
            report["expired"].append(m.id)
            report["bytes_freed"] += dir_size(ws.clone_dir(m.id))
            if not dry_run:
                rmtree_force(ws.clone_dir(m.id))
                ws.unregister(m.id)
    if ws.clones_dir.is_dir():
        for cdir in ws.clones_dir.iterdir():
            if cdir.is_dir() and not (cdir / "meta.json").exists():
                # half-created clones older than the grace period
                if now - cdir.stat().st_mtime >= blob_grace:
                    report["orphans"].append(cdir.name)
                    report["bytes_freed"] += dir_size(cdir)
                    if not dry_run:
                        rmtree_force(cdir)
    for cid in list(ws.registry()):
        if not (ws.clones_dir / cid / "meta.json").exists() and cid not in report["expired"]:
            report["stale_registry"].append(cid)
            if not dry_run:
                ws.unregister(cid)
    if include_blobs:
        with ws.lock:
            # in a dry run the expired clones still exist: don't count their blobs as kept
            keep = referenced_blobs(ws, exclude=set(report["expired"]) | set(report["orphans"]))
            removed, freed = ws.store.gc(keep, dry_run=dry_run, min_age=blob_grace, now=now)
        report["blobs_removed"] = removed
        report["bytes_freed"] += freed
    return report


def disk_usage(ws: Workspace) -> dict[str, Any]:
    clones = []
    total = 0
    for m in ws.list_meta():
        try:
            size = dir_size(ws.clone_dir(m.id))
        except CloneNotFound:
            continue
        clones.append({"id": m.id, "name": m.name, "bytes": size})
        total += size
    store = ws.store.size()
    pip_cache = dir_size(ws.pip_cache_dir) if ws.pip_cache_dir.is_dir() else 0
    return {
        "workspace": str(ws.root),
        "clones": clones,
        "clones_bytes": total,
        "store_bytes": store,
        "pip_cache_bytes": pip_cache,
        "total_bytes": total + store + pip_cache,
    }
