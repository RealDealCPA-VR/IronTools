"""Unified, versioned snapshot document: build, save, load, validate."""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

from .collectors import COLLECTORS, CollectContext, run_collector

SCHEMA = "irontools.state-inspector/snapshot"
VERSION = 1


class SnapshotError(ValueError):
    pass


def build_snapshot(
    collectors: list[str] | None = None,
    root: str | Path = ".",
    ctx: CollectContext | None = None,
    **options: Any,
) -> dict[str, Any]:
    """Run the requested collectors (default: all) and return a snapshot document."""
    names = list(collectors) if collectors else list(COLLECTORS)
    unknown = [n for n in names if n not in COLLECTORS]
    if unknown:
        raise SnapshotError(f"unknown collector(s): {', '.join(unknown)}; known: {', '.join(COLLECTORS)}")
    if ctx is None:
        ctx = CollectContext(root=Path(root).resolve(), options=dict(options))
    else:
        ctx.options.update(options)
    # run in registry order so later collectors can reuse cached data from earlier ones
    ordered = [n for n in COLLECTORS if n in names]
    started = time.time()
    results: dict[str, Any] = {}
    for name in ordered:
        results[name] = run_collector(name, COLLECTORS[name], ctx).to_dict()
        results[name].pop("name", None)
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "created": round(started, 3),
        "duration_ms": round((time.time() - started) * 1000, 1),
        "host": socket.gethostname(),
        "platform": ctx.platform,
        "python": sys.version.split()[0],
        "root": str(ctx.root),
        "collectors": results,
    }


def validate_snapshot(doc: Any) -> list[str]:
    """Return a list of structural problems (empty when the document is valid)."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["snapshot must be a JSON object"]
    if doc.get("schema") != SCHEMA:
        errors.append(f"schema must be {SCHEMA!r}")
    v = doc.get("version")
    if isinstance(v, bool) or not isinstance(v, int):
        errors.append("version must be an integer")
    elif v < 1:
        errors.append(f"snapshot version {v} must be >= 1")
    elif v > VERSION:
        errors.append(f"snapshot version {v} is newer than supported version {VERSION}")
    created = doc.get("created")
    if isinstance(created, bool) or not isinstance(created, (int, float)):
        errors.append("created must be a number")
    cols = doc.get("collectors")
    if not isinstance(cols, dict):
        errors.append("collectors must be an object")
    else:
        for name, res in cols.items():
            if not isinstance(res, dict) or "ok" not in res or "data" not in res:
                errors.append(f"collector {name!r} must have 'ok' and 'data'")
    return errors


def save_snapshot(doc: dict[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=False, default=str), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return p


def load_snapshot(path: str | Path) -> dict[str, Any]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SnapshotError(f"cannot read snapshot {path}: {exc}") from exc
    errors = validate_snapshot(doc)
    if errors:
        raise SnapshotError(f"invalid snapshot {path}: " + "; ".join(errors))
    return doc


def collector_data(doc: dict[str, Any], name: str) -> Any:
    """Return the ``data`` of collector *name* or ``None`` if missing/failed."""
    res = (doc.get("collectors") or {}).get(name)
    if not res or not res.get("ok"):
        return None
    return res.get("data")


def summarize(doc: dict[str, Any]) -> dict[str, Any]:
    """Compact per-collector summary used by ``show`` and the agent interface."""
    out: dict[str, Any] = {}
    for name, res in (doc.get("collectors") or {}).items():
        data = res.get("data")
        entry: dict[str, Any] = {"ok": res.get("ok"), "backend": res.get("backend"), "duration_ms": res.get("duration_ms")}
        if res.get("error"):
            entry["error"] = res["error"]
        if name in ("processes", "network", "services") and isinstance(data, list):
            entry["count"] = len(data)
            if name == "services":
                entry["running"] = sum(1 for s in data if s.get("status") == "running")
            if name == "network":
                entry["ports"] = sorted({d["port"] for d in data if isinstance(d, dict) and d.get("state") == "LISTEN" and d.get("port") is not None})[:50]
        elif name == "runtimes" and isinstance(data, list):
            entry["found"] = {r["name"]: r.get("version") for r in data if isinstance(r, dict) and r.get("found") and "name" in r}
        elif name == "environment" and isinstance(data, dict):
            entry["variables"] = len(data.get("variables", []))
            entry["masked"] = data.get("masked_count")
        elif name == "databases" and isinstance(data, dict):
            entry["sqlite"] = [d.get("path") for d in data.get("sqlite", []) if isinstance(d, dict)]
            entry["servers"] = [f"{s.get('engine')}:{s.get('port')}" for s in data.get("servers", []) if isinstance(s, dict)]
        elif name == "dependencies" and isinstance(data, dict):
            entry["manifests"] = data.get("manifests")
            entry["declared"] = len(data.get("declared", []))
            entry["issues"] = len(data.get("issues", []))
        elif name == "git" and isinstance(data, dict):
            entry.update({k: data.get(k) for k in ("is_repo", "branch", "dirty", "ahead", "behind")})
        elif name == "system" and isinstance(data, dict):
            entry.update({k: data.get(k) for k in ("hostname", "os", "os_release", "cpu_count", "memory_total", "uptime_seconds")})
        out[name] = entry
    return out
