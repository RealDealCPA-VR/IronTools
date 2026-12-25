"""Dependency collector: declared (manifests + locks) vs installed, with issue detection."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from ..models import Dependency, DependencyIssue, DependencyReport, InstalledPackage
from ..parsers.manifests import (
    find_manifests,
    normalize_name,
    parse_manifest_file,
    parse_package_lock,
    parse_toml_lock,
)
from ..parsers.versions import evaluate_marker, satisfies
from .base import CollectContext, Collected

_DIST_SCRIPT = (
    "import json, importlib.metadata as m\n"
    "out = []\n"
    "for d in m.distributions():\n"
    "    n = d.metadata.get('Name') if d.metadata else None\n"
    "    if n: out.append([n, d.version, str(getattr(d, '_path', '') or '')])\n"
    "print(json.dumps(out))\n"
)


def installed_python_packages(python: str | None = None, ctx: CollectContext | None = None) -> list[InstalledPackage]:
    """Installed distributions for the current interpreter, or for *python* via a subprocess."""
    rows: list[list[str]]
    if python is None or os.path.normcase(os.path.abspath(python)) == os.path.normcase(os.path.abspath(sys.executable)):
        import importlib.metadata as md

        rows = []
        for d in md.distributions():
            name = d.metadata.get("Name") if d.metadata else None
            if name:
                rows.append([name, d.version, str(getattr(d, "_path", "") or "")])
    else:
        from ..runner import run_command

        run = ctx.run if ctx else run_command
        r = run([python, "-I", "-c", _DIST_SCRIPT], timeout=30)
        if not r.ok:
            raise RuntimeError(f"cannot list packages of {python}: {r.error or r.stderr.strip()[:300]}")
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        if not lines:
            raise RuntimeError(f"cannot list packages of {python}: empty output")
        rows = json.loads(lines[-1])
    seen: dict[str, InstalledPackage] = {}
    for name, version, loc in rows:
        key = normalize_name(name)
        if key not in seen:  # first on sys.path wins, like the import system
            seen[key] = InstalledPackage(name=name, version=version, ecosystem="python", location=loc or None)
    return sorted(seen.values(), key=lambda p: normalize_name(p.name))


def detect_project_python(root: Path) -> str | None:
    """Find a project-local virtualenv interpreter (``.venv``, ``venv``, ``env``)."""
    for d in (".venv", "venv", "env"):
        for rel in ("Scripts/python.exe", "bin/python", "bin/python3"):
            p = root / d / rel
            if p.is_file():
                return str(p)
    return None


def installed_npm_packages(project_dir: Path) -> list[InstalledPackage] | None:
    nm = project_dir / "node_modules"
    if not nm.is_dir():
        return None
    out: list[InstalledPackage] = []
    try:
        entries = sorted(nm.iterdir(), key=lambda p: p.name)
    except OSError:
        return out
    for entry in entries:
        if entry.name.startswith("."):
            continue
        candidates = [entry]
        try:
            if entry.name.startswith("@") and entry.is_dir():
                candidates = sorted(entry.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for c in candidates:
            try:
                if not c.is_dir():
                    continue
                pj = c / "package.json"
                if pj.is_file():
                    data = json.loads(pj.read_text(encoding="utf-8-sig"))
                    if isinstance(data, dict) and "version" in data:
                        out.append(InstalledPackage(name=str(data.get("name") or c.name), version=str(data["version"]), ecosystem="npm", location=str(c)))
            except (OSError, ValueError):
                continue
    return out


def _severity(kind: str, problem: str) -> str:
    if kind == "runtime":
        return "error"
    if kind in ("dev", "peer", "workspace") or kind.startswith("group:"):
        return "warning"
    return "info"


def analyze_dependencies(
    root: Path,
    python: str | None = None,
    ctx: CollectContext | None = None,
    max_depth: int = 2,
    check_installed: bool = True,
    marker_env: dict[str, str] | None = None,
) -> DependencyReport:
    root = Path(root).resolve()
    report = DependencyReport(root=str(root))
    files = find_manifests(root, max_depth=max_depth)
    python_locks: dict[str, str] = {}
    npm_locks: dict[Path, dict[str, str]] = {}
    cargo_locks: dict[str, str] = {}
    declared: list[Dependency] = []
    for f in files:
        rel = str(f.relative_to(root)).replace("\\", "/")
        report.manifests.append(rel)
        try:
            if f.name == "package-lock.json":
                npm_locks[f.parent] = parse_package_lock(f.read_text(encoding="utf-8-sig"))
            elif f.name in ("poetry.lock", "uv.lock"):
                python_locks.update(parse_toml_lock(f.read_text(encoding="utf-8-sig")))
            elif f.name == "Cargo.lock":
                cargo_locks.update(parse_toml_lock(f.read_text(encoding="utf-8-sig")))
            elif f.name == "go.sum":
                continue
            else:
                deps, _meta = parse_manifest_file(f, root)
                for d in deps:
                    d.source = rel if d.source in (f.name, rel) else d.source
                declared.extend(deps)
        except Exception as exc:  # noqa: BLE001 - one bad manifest must not kill the report
            report.issues.append(DependencyIssue(name=rel, ecosystem="-", issue="parse_error", severity="warning", source=rel, message=str(exc)))

    # the same file may be reached twice (found on disk and via `-r` include): de-duplicate
    unique: dict[tuple, Dependency] = {}
    for d in declared:
        unique.setdefault((d.ecosystem, normalize_name(d.name), d.spec, d.kind, d.source, d.marker), d)
    declared = list(unique.values())

    # attach locked versions
    for d in declared:
        if d.ecosystem == "python":
            d.locked_version = python_locks.get(normalize_name(d.name))
        elif d.ecosystem == "npm":
            src_dir = (root / d.source).parent
            d.locked_version = npm_locks.get(src_dir, {}).get(d.name)
        elif d.ecosystem == "cargo":
            d.locked_version = cargo_locks.get(normalize_name(d.name))
    report.declared = declared

    sev_order = {"error": 0, "warning": 1, "info": 2}
    issues: list[DependencyIssue] = []
    seen_issue: dict[tuple[str, str, str], int] = {}

    def add(issue: DependencyIssue) -> None:
        k = (issue.ecosystem, normalize_name(issue.name), issue.issue)
        idx = seen_issue.get(k)
        if idx is None:
            seen_issue[k] = len(issues)
            issues.append(issue)
        elif sev_order.get(issue.severity, 3) < sev_order.get(issues[idx].severity, 3):
            # Keep the higher-severity occurrence (e.g. runtime error over dev warning)
            issues[idx] = issue

    # lock consistency (all ecosystems)
    for d in declared:
        if d.locked_version and d.spec and not d.spec.startswith("@"):
            ok = satisfies(d.locked_version, d.spec, d.ecosystem)
            if ok is False:
                add(DependencyIssue(name=d.name, ecosystem=d.ecosystem, issue="lock_mismatch", severity="warning", spec=d.spec,
                                    locked=d.locked_version, source=d.source, message=f"lock pins {d.locked_version} which does not satisfy {d.spec}"))

    py_decl = [d for d in declared if d.ecosystem == "python"]
    if check_installed and py_decl:
        python = python or detect_project_python(root)
        try:
            installed = installed_python_packages(python, ctx)
            report.python = python or sys.executable
            report.installed.extend(installed)
            report.checked_ecosystems.append("python")
            by_name = {normalize_name(p.name): p for p in installed}
            for d in py_decl:
                env = dict(marker_env or {})
                if d.kind.startswith("optional:"):
                    env["extra"] = d.kind.split(":", 1)[1]
                if d.marker:
                    try:
                        if not evaluate_marker(d.marker, env):
                            continue
                    except (ValueError, IndexError, KeyError):
                        pass
                inst = by_name.get(normalize_name(d.name))
                if inst is None:
                    add(DependencyIssue(name=d.name, ecosystem="python", issue="missing", severity=_severity(d.kind, "missing"),
                                        spec=d.spec or None, source=d.source, message=f"{d.name} is declared ({d.kind}) but not installed"))
                    continue
                if d.spec and not d.spec.startswith("@"):
                    ok = satisfies(inst.version, d.spec, "python")
                    if ok is False:
                        add(DependencyIssue(name=d.name, ecosystem="python", issue="version_mismatch", severity=_severity(d.kind, "mismatch"),
                                            spec=d.spec, installed=inst.version, source=d.source,
                                            message=f"installed {inst.version} does not satisfy {d.spec}"))
                if d.locked_version and parse_eq(inst.version, d.locked_version) is False:
                    add(DependencyIssue(name=d.name, ecosystem="python", issue="lock_drift", severity="warning", spec=d.spec or None,
                                        installed=inst.version, locked=d.locked_version, source=d.source,
                                        message=f"installed {inst.version} differs from locked {d.locked_version}"))
        except Exception as exc:  # noqa: BLE001
            add(DependencyIssue(name="python", ecosystem="python", issue="check_failed", severity="warning", message=str(exc)))

    npm_decl = [d for d in declared if d.ecosystem == "npm"]
    if check_installed and npm_decl:
        dirs = sorted({(root / d.source).parent for d in npm_decl})
        for pdir in dirs:
            inst_list = installed_npm_packages(pdir)
            rel = str(pdir.relative_to(root)).replace("\\", "/") or "."
            if inst_list is None:
                add(DependencyIssue(name=f"node_modules ({rel})", ecosystem="npm", issue="not_installed", severity="warning",
                                    source=rel, message="node_modules is missing; run npm install"))
                continue
            if "npm" not in report.checked_ecosystems:
                report.checked_ecosystems.append("npm")
            report.installed.extend(inst_list)
            by_name = {p.name: p for p in inst_list}
            for d in npm_decl:
                if (root / d.source).parent != pdir:
                    continue
                inst = by_name.get(d.name)
                if inst is None:
                    if d.kind in ("peer",) or d.kind.startswith("optional"):
                        continue
                    add(DependencyIssue(name=d.name, ecosystem="npm", issue="missing", severity=_severity(d.kind, "missing"),
                                        spec=d.spec, source=d.source, message=f"{d.name} is declared ({d.kind}) but not in node_modules"))
                    continue
                ok = satisfies(inst.version, d.spec, "npm")
                if ok is False:
                    add(DependencyIssue(name=d.name, ecosystem="npm", issue="version_mismatch", severity=_severity(d.kind, "mismatch"),
                                        spec=d.spec, installed=inst.version, source=d.source,
                                        message=f"installed {inst.version} does not satisfy {d.spec}"))
                if d.locked_version and parse_eq(inst.version, d.locked_version) is False:
                    add(DependencyIssue(name=d.name, ecosystem="npm", issue="lock_drift", severity="warning", spec=d.spec or None,
                                        installed=inst.version, locked=d.locked_version, source=d.source,
                                        message=f"installed {inst.version} differs from locked {d.locked_version}"))

    report.issues.extend(issues)
    report.issues.sort(key=lambda i: (sev_order.get(i.severity, 3), i.ecosystem, normalize_name(i.name)))
    report.installed.sort(key=lambda p: (p.ecosystem, normalize_name(p.name)))
    return report


def parse_eq(a: str, b: str) -> bool | None:
    from ..parsers.versions import parse_version

    va, vb = parse_version(a), parse_version(b)
    if va is None or vb is None:
        return None
    return va == vb


def collect_dependencies(ctx: CollectContext) -> Collected:
    report = analyze_dependencies(
        ctx.root,
        python=ctx.options.get("python"),
        ctx=ctx,
        max_depth=int(ctx.options.get("manifest_depth", 2)),
        check_installed=ctx.options.get("check_installed", True),
    )
    warnings = []
    if not report.manifests:
        warnings.append(f"no dependency manifests found under {report.root}")
    if not ctx.options.get("include_installed", True):
        report.installed = []
    return Collected(report, backend="manifests+importlib.metadata", warnings=warnings)
