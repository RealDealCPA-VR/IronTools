"""Environment manifests: capture what a project environment looks like, compare two of them."""

from __future__ import annotations

import json
import os
import platform
import socket
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .fileset import scan_tree, tree_bytes
from .gitignore import DEFAULT_EXCLUDES, IgnoreMatcher
from .masking import DEFAULT_ENV_ALLOW, mask_url, select_env

SCHEMA = "irontools.environment-cloner/manifest"
VERSION = 1

_DIST_SCRIPT = (
    "import json, sys, platform, importlib.metadata as m\n"
    "d = {}\n"
    "for x in m.distributions():\n"
    "    n = x.metadata.get('Name') if x.metadata else None\n"
    "    if n and n.lower() not in d: d[n.lower()] = [n, x.version]\n"
    "print(json.dumps({'dists': sorted(d.values()), 'version': platform.python_version(),\n"
    "  'implementation': platform.python_implementation(), 'executable': sys.executable,\n"
    "  'prefix': sys.prefix, 'base_prefix': sys.base_prefix}))\n"
)


class ManifestError(ValueError):
    pass


def _run(argv: list[str], cwd: str | None = None, timeout: float = 15.0) -> subprocess.CompletedProcess | None:
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, **kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return None


def find_project_python(root: Path) -> str | None:
    for d in (".venv", "venv", "env"):
        for rel in ("Scripts/python.exe", "bin/python3", "bin/python"):
            p = root / d / rel
            if p.is_file():
                return str(p)
    return None


def python_info(python: str | None = None) -> dict[str, Any]:
    """Interpreter facts + installed distributions, for the current or a given interpreter."""
    if python is None or os.path.abspath(python) == os.path.abspath(sys.executable):
        import importlib.metadata as md

        seen: dict[str, list[str]] = {}
        for dist in md.distributions():
            name = dist.metadata.get("Name") if dist.metadata else None
            if name and name.lower() not in seen:
                seen[name.lower()] = [name, dist.version]
        info = {"dists": sorted(seen.values()), "version": platform.python_version(),
                "implementation": platform.python_implementation(), "executable": sys.executable,
                "prefix": sys.prefix, "base_prefix": sys.base_prefix}
    else:
        r = _run([python, "-I", "-c", _DIST_SCRIPT], timeout=60)
        if r is None or r.returncode != 0:
            raise ManifestError(f"cannot query interpreter {python}: {(r.stderr if r else 'not runnable').strip()[:300]}")
        info = json.loads(r.stdout.strip().splitlines()[-1])
    return {
        "version": info["version"],
        "implementation": info["implementation"],
        "executable": info["executable"],
        "is_venv": info["prefix"] != info["base_prefix"],
        "distributions": [{"name": n, "version": v} for n, v in sorted(info["dists"], key=lambda x: x[0].lower())],
    }


def git_info(root: Path, *, mask_secrets: bool = True) -> dict[str, Any]:
    r = _run(["git", "-C", str(root), "rev-parse", "--show-toplevel"])
    if r is None or r.returncode != 0:
        return {"is_repo": False}
    out: dict[str, Any] = {"is_repo": True, "toplevel": r.stdout.strip()}
    r = _run(["git", "-C", str(root), "rev-parse", "HEAD"])
    out["head"] = r.stdout.strip() if r is not None and r.returncode == 0 else None
    r = _run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"])
    branch = r.stdout.strip() if r is not None and r.returncode == 0 else None
    out["branch"] = None if branch == "HEAD" else branch
    r = _run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=normal"])
    changes = [ln for ln in (r.stdout.splitlines() if r is not None and r.returncode == 0 else []) if ln.strip()]
    out["dirty"] = bool(changes)
    out["changed_files"] = [ln[3:] for ln in changes][:200]
    r = _run(["git", "-C", str(root), "remote", "get-url", "origin"])
    remote = r.stdout.strip() if r is not None and r.returncode == 0 else None
    out["remote"] = mask_url(remote) if (remote and mask_secrets) else remote
    return out


def os_info() -> dict[str, Any]:
    return {
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "platform": sys.platform,
        "hostname": socket.gethostname(),
    }


def capture_manifest(
    source: str | os.PathLike[str],
    *,
    include_files: bool = True,
    env_allow: Iterable[str] = DEFAULT_ENV_ALLOW,
    environ: Mapping[str, str] | None = None,
    python: str | None = None,
    detect_venv: bool = True,
    use_gitignore: bool = True,
    defaults: tuple[str, ...] = DEFAULT_EXCLUDES,
    extra_excludes: Iterable[str] = (),
    mask_secrets: bool = True,
) -> dict[str, Any]:
    """Capture a manifest describing the environment of the project at *source*."""
    root = Path(source).resolve()
    if not root.is_dir():
        raise ManifestError(f"{root} is not a directory")
    if python is None and detect_venv:
        python = find_project_python(root)
    matcher = IgnoreMatcher(root, use_gitignore=use_gitignore, defaults=tuple(defaults), extra=tuple(extra_excludes))
    files = scan_tree(root, matcher) if include_files else []
    try:
        py = python_info(python)
    except ManifestError as exc:
        py = {"error": str(exc)}
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "created": round(time.time(), 3),
        "source": str(root),
        "os": os_info(),
        "python": {k: v for k, v in py.items() if k != "distributions"},
        "distributions": py.get("distributions", []),
        "env": select_env(environ if environ is not None else os.environ, env_allow, mask_secrets),
        "git": git_info(root, mask_secrets=mask_secrets),
        "excludes": {"gitignore": use_gitignore, "defaults": list(defaults), "extra": list(extra_excludes)},
        "files": [e.to_dict() for e in files],
        "totals": {"files": len(files), "bytes": tree_bytes(files)},
    }


def validate_manifest(doc: Any) -> list[str]:
    errs = []
    if not isinstance(doc, dict):
        return ["manifest must be a JSON object"]
    if doc.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA!r}")
    ver = doc.get("version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1 or ver > VERSION:
        errs.append(f"unsupported version {ver!r}")
    for key, typ in (("files", list), ("distributions", list), ("env", dict), ("python", dict), ("os", dict)):
        if not isinstance(doc.get(key), typ):
            errs.append(f"{key} must be a {typ.__name__}")
    return errs


def save_manifest(doc: dict[str, Any], path: str | os.PathLike[str]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return p


def load_manifest(path: str | os.PathLike[str]) -> dict[str, Any]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"cannot read manifest {path}: {exc}") from exc
    errs = validate_manifest(doc)
    if errs:
        raise ManifestError(f"invalid manifest {path}: " + "; ".join(errs))
    return doc


# --------------------------------------------------------------------------- drift


def _dict_diff(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    added = {k: b[k] for k in sorted(set(b) - set(a))}
    removed = {k: a[k] for k in sorted(set(a) - set(b))}
    changed = {k: {"from": a[k], "to": b[k]} for k in sorted(set(a) & set(b)) if a[k] != b[k]}
    return {"added": added, "removed": removed, "changed": changed}


def drift(a: dict[str, Any], b: dict[str, Any], ignore_files: bool = False) -> dict[str, Any]:
    """Compare two manifests (``a`` = reference, ``b`` = other machine/time)."""
    report: dict[str, Any] = {"a": {"source": a.get("source"), "host": a.get("os", {}).get("hostname"), "created": a.get("created")},
                              "b": {"source": b.get("source"), "host": b.get("os", {}).get("hostname"), "created": b.get("created")}}
    os_keys = ("system", "release", "machine", "platform")
    report["os"] = {k: {"from": a.get("os", {}).get(k), "to": b.get("os", {}).get(k)} for k in os_keys
                    if a.get("os", {}).get(k) != b.get("os", {}).get(k)}
    py_keys = ("version", "implementation", "is_venv")
    report["python"] = {k: {"from": a.get("python", {}).get(k), "to": b.get("python", {}).get(k)} for k in py_keys
                        if a.get("python", {}).get(k) != b.get("python", {}).get(k)}
    pa = {d["name"].lower(): d["version"] for d in a.get("distributions", [])}
    pb = {d["name"].lower(): d["version"] for d in b.get("distributions", [])}
    report["packages"] = _dict_diff(pa, pb)
    report["env"] = _dict_diff(a.get("env", {}), b.get("env", {}))
    ga, gb = a.get("git", {}), b.get("git", {})
    report["git"] = {k: {"from": ga.get(k), "to": gb.get(k)} for k in ("is_repo", "head", "branch", "dirty") if ga.get(k) != gb.get(k)}
    if not ignore_files:
        fa = {f["path"]: f["sha256"] for f in a.get("files", [])}
        fb = {f["path"]: f["sha256"] for f in b.get("files", [])}
        report["files"] = {
            "added": sorted(set(fb) - set(fa)),
            "removed": sorted(set(fa) - set(fb)),
            "modified": sorted(p for p in set(fa) & set(fb) if fa[p] != fb[p]),
        }
    counts = {
        "os": len(report["os"]),
        "python": len(report["python"]),
        "packages": sum(len(report["packages"][k]) for k in ("added", "removed", "changed")),
        "env": sum(len(report["env"][k]) for k in ("added", "removed", "changed")),
        "git": len(report["git"]),
        "files": sum(len(v) for v in report.get("files", {}).values()),
    }
    report["summary"] = counts
    report["identical"] = not any(counts.values())
    return report


def render_drift(report: dict[str, Any]) -> str:
    if report["identical"]:
        return "no drift: environments are identical"
    lines = [f"drift {report['a'].get('host')}:{report['a'].get('source')}  ->  {report['b'].get('host')}:{report['b'].get('source')}"]
    for section in ("os", "python", "git"):
        for k, v in report[section].items():
            lines.append(f"  {section}.{k}: {v['from']!r} -> {v['to']!r}")
    for section in ("packages", "env"):
        d = report[section]
        for k, v in d["added"].items():
            lines.append(f"  + {section} {k} {v}")
        for k, v in d["removed"].items():
            lines.append(f"  - {section} {k} {v}")
        for k, v in d["changed"].items():
            lines.append(f"  ~ {section} {k} {v['from']} -> {v['to']}")
    files = report.get("files")
    if files:
        for p in files["added"]:
            lines.append(f"  + file {p}")
        for p in files["removed"]:
            lines.append(f"  - file {p}")
        for p in files["modified"]:
            lines.append(f"  ~ file {p}")
    s = report["summary"]
    lines.append("summary: " + ", ".join(f"{k}={v}" for k, v in s.items()))
    return "\n".join(lines)
