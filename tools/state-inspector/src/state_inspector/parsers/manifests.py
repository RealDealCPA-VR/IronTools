"""Dependency manifest and lock file parsers.

Supported: ``requirements*.txt`` (with ``-r`` includes), ``pyproject.toml`` (PEP 621, PEP 735
dependency groups, Poetry), ``setup.cfg``, ``Pipfile``, ``package.json``,
``package-lock.json`` (v1-v3), ``poetry.lock``, ``uv.lock``, ``go.mod``, ``Cargo.toml``,
``Cargo.lock``.
"""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path
from typing import Any

from ..models import Dependency
from . import toml

MANIFEST_PATTERNS = [
    "requirements*.txt",
    "requirements/*.txt",
    "pyproject.toml",
    "setup.cfg",
    "Pipfile",
    "package.json",
    "go.mod",
    "Cargo.toml",
]
LOCK_FILES = ["package-lock.json", "poetry.lock", "uv.lock", "Cargo.lock", "go.sum"]


def normalize_name(name: str) -> str:
    """PEP 503 normalisation (also fine for npm/cargo where it is a no-op for most names)."""
    return re.sub(r"[-_.]+", "-", name).lower()


_REQ_RE = re.compile(
    r"""^\s*
    (?P<name>[A-Za-z0-9][A-Za-z0-9._\-]*)
    \s*(?:\[(?P<extras>[^\]]*)\])?
    \s*(?P<rest>.*?)\s*$""",
    re.VERBOSE,
)


def parse_requirement(line: str) -> dict[str, Any] | None:
    """Parse one PEP 508 requirement string. Returns ``None`` for unsupported forms."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    marker = None
    if ";" in line:
        line, marker = line.split(";", 1)
        marker = marker.strip() or None
        line = line.strip()
    m = _REQ_RE.match(line)
    if not m:
        return None
    rest = m.group("rest") or ""
    url = None
    if rest.startswith("@"):
        url = rest[1:].strip()
        spec = ""
    else:
        spec = rest.strip()
        if spec.startswith("(") and spec.endswith(")"):
            spec = spec[1:-1].strip()
        spec = re.sub(r"\s+", "", spec)
        if spec and not re.match(r"^(===|==|!=|~=|>=|<=|>|<)", spec):
            return None
    extras = [e.strip() for e in (m.group("extras") or "").split(",") if e.strip()]
    return {"name": m.group("name"), "spec": spec, "extras": extras, "marker": marker, "url": url}


def parse_requirements_txt(
    text: str, source: str = "requirements.txt", base_dir: Path | None = None, _seen: set[str] | None = None
) -> list[Dependency]:
    """Parse a pip requirements file, following ``-r``/``--requirement`` includes."""
    _seen = _seen if _seen is not None else set()
    deps: list[Dependency] = []
    kind = "dev" if re.search(r"(dev|test|lint|doc)", Path(source).name, re.I) else "runtime"
    # join line continuations and strip UTF-8 BOM if present
    text = re.sub(r"\\\r?\n", " ", text.lstrip("\ufeff"))
    for raw in text.splitlines():
        line = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-r ", "--requirement ", "--requirement=", "-r=", "-r", "-c ", "--constraint ", "--constraint=", "-c=")):
            if line.startswith(("-c", "--constraint")):
                continue
            if line.startswith("--requirement="):
                inc = line.split("=", 1)[1]
            elif line.startswith("-r="):
                inc = line[3:]
            elif " " in line or "\t" in line:
                inc = line.split(None, 1)[1]
            else:
                inc = line[2:]
            inc = inc.strip().strip('"').strip("'")
            if base_dir is not None and inc:
                path = (base_dir / inc).resolve()
                if str(path) not in _seen and path.is_file():
                    _seen.add(str(path))
                    deps.extend(
                        parse_requirements_txt(
                            path.read_text(encoding="utf-8-sig", errors="replace"),
                            source=str(path.name),
                            base_dir=path.parent,
                            _seen=_seen,
                        )
                    )
            continue
        if line.startswith("-"):
            # -e ./pkg, --index-url, --hash=... etc.
            m = re.search(r"#egg=([A-Za-z0-9._\-]+)", line)
            if line.startswith(("-e", "--editable")) and m:
                deps.append(Dependency(name=m.group(1), spec="", ecosystem="python", source=source, kind=kind))
            continue
        line = re.sub(r"\s--hash(?:=|\s+)\S+", "", line)
        req = parse_requirement(line)
        if req is None:
            continue
        deps.append(
            Dependency(
                name=req["name"],
                spec=req["spec"] if not req["url"] else f"@ {req['url']}",
                ecosystem="python",
                source=source,
                kind=kind,
                marker=req["marker"],
                extras=req["extras"],
            )
        )
    return deps


def _poetry_spec(value: Any) -> tuple[str, str | None, bool]:
    """Return ``(spec, marker, optional)`` for a Poetry dependency value."""
    if isinstance(value, str):
        return value, None, False
    if isinstance(value, dict):
        spec = str(value.get("version", "")) if "version" in value else ""
        if not spec and any(k in value for k in ("git", "path", "url")):
            spec = "@ " + str(value.get("git") or value.get("path") or value.get("url"))
        marker = value.get("markers")
        if "python" in value and not marker:
            marker = None
        return spec, marker, bool(value.get("optional"))
    if isinstance(value, list) and value:
        return _poetry_spec(value[0])
    return "", None, False


def parse_pyproject(text: str, source: str = "pyproject.toml") -> list[Dependency]:
    data = toml.loads(text)
    deps: list[Dependency] = []
    project = data.get("project") or {}
    for req_s in project.get("dependencies") or []:
        req = parse_requirement(str(req_s))
        if req:
            deps.append(_dep_from_req(req, source, "runtime"))
    for group, reqs in (project.get("optional-dependencies") or {}).items():
        for req_s in reqs or []:
            req = parse_requirement(str(req_s))
            if req:
                deps.append(_dep_from_req(req, source, f"optional:{group}"))
    for group, reqs in (data.get("dependency-groups") or {}).items():
        for req_s in reqs or []:
            if isinstance(req_s, str):
                req = parse_requirement(req_s)
                if req:
                    deps.append(_dep_from_req(req, source, "dev" if group in ("dev", "test") else f"group:{group}"))
    build = (data.get("build-system") or {}).get("requires") or []
    for req_s in build:
        req = parse_requirement(str(req_s))
        if req:
            deps.append(_dep_from_req(req, source, "build"))
    poetry = (data.get("tool") or {}).get("poetry") or {}
    if poetry:
        sections: list[tuple[str, dict]] = [("runtime", poetry.get("dependencies") or {})]
        sections.append(("dev", poetry.get("dev-dependencies") or {}))
        for gname, g in (poetry.get("group") or {}).items():
            sections.append(("dev" if gname in ("dev", "test") else f"group:{gname}", (g or {}).get("dependencies") or {}))
        for kind, table in sections:
            for name, value in table.items():
                if name.lower() == "python":
                    continue
                spec, marker, optional = _poetry_spec(value)
                extras = list(value.get("extras", [])) if isinstance(value, dict) else []
                deps.append(
                    Dependency(
                        name=name,
                        spec=spec if spec != "*" else "",
                        ecosystem="python",
                        source=source,
                        kind="optional:poetry" if optional else kind,
                        marker=marker,
                        extras=extras,
                    )
                )
    return deps


def _dep_from_req(req: dict[str, Any], source: str, kind: str) -> Dependency:
    return Dependency(
        name=req["name"],
        spec=req["spec"] if not req["url"] else f"@ {req['url']}",
        ecosystem="python",
        source=source,
        kind=kind,
        marker=req["marker"],
        extras=req["extras"],
    )


def parse_setup_cfg(text: str, source: str = "setup.cfg") -> list[Dependency]:
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(text)
    deps: list[Dependency] = []

    if cp.has_option("options", "install_requires"):
        for ln in _split_cfg_list(cp.get("options", "install_requires")):
            req = parse_requirement(ln)
            if req:
                deps.append(_dep_from_req(req, source, "runtime"))
    if cp.has_section("options.extras_require"):
        for group, value in cp.items("options.extras_require"):
            for ln in _split_cfg_list(value):
                req = parse_requirement(ln)
                if req:
                    deps.append(_dep_from_req(req, source, f"optional:{group}"))
    if cp.has_option("options", "setup_requires"):
        for ln in _split_cfg_list(cp.get("options", "setup_requires")):
            req = parse_requirement(ln)
            if req:
                deps.append(_dep_from_req(req, source, "build"))
    return deps


def _split_cfg_list(value: str) -> list[str]:
    out = []
    for ln in value.splitlines():
        ln = ln.split(" #", 1)[0].strip()
        if not ln or ln.startswith("#"):
            continue
        out.append(ln)
    return out


def parse_pipfile(text: str, source: str = "Pipfile") -> list[Dependency]:
    data = toml.loads(text)
    deps: list[Dependency] = []
    for section, kind in (("packages", "runtime"), ("dev-packages", "dev")):
        for name, value in (data.get(section) or {}).items():
            spec, marker, _ = _poetry_spec(value)
            deps.append(Dependency(name=name, spec="" if spec == "*" else spec, ecosystem="python", source=source, kind=kind, marker=marker))
    return deps


def parse_package_json(text: str, source: str = "package.json") -> list[Dependency]:
    data = json.loads(text.lstrip("\ufeff"))
    if not isinstance(data, dict):
        raise ValueError(f"{source} must be a JSON object")
    deps: list[Dependency] = []
    for section, kind in (
        ("dependencies", "runtime"),
        ("devDependencies", "dev"),
        ("optionalDependencies", "optional:npm"),
        ("peerDependencies", "peer"),
    ):
        table = data.get(section)
        if isinstance(table, dict):
            for name, spec in table.items():
                deps.append(Dependency(name=name, spec=str(spec), ecosystem="npm", source=source, kind=kind))
    return deps


def parse_package_lock(text: str) -> dict[str, str]:
    """Return ``{package name: locked version}`` from ``package-lock.json`` (v1, v2, v3)."""
    data = json.loads(text.lstrip("\ufeff"))
    if not isinstance(data, dict):
        raise ValueError("package-lock.json must be a JSON object")
    out: dict[str, str] = {}
    packages = data.get("packages")
    if isinstance(packages, dict):
        # Pass 1: root node_modules/<name>; Pass 2: workspace-scoped .../node_modules/<name>
        for pass_root in (True, False):
            for path, info in packages.items():
                if not path or not isinstance(info, dict) or "version" not in info:
                    continue
                marker = "node_modules/"
                if path.count(marker) != 1:
                    continue
                is_root = path.startswith(marker)
                if is_root != pass_root:
                    continue
                name = path[path.rfind(marker) + len(marker) :]
                if is_root:
                    out[name] = str(info["version"])
                else:
                    out.setdefault(name, str(info["version"]))
    deps = data.get("dependencies")
    if isinstance(deps, dict):
        for name, info in deps.items():
            if isinstance(info, dict) and "version" in info:
                out.setdefault(name, str(info["version"]))
    return out


def parse_toml_lock(text: str) -> dict[str, str]:
    """Return ``{normalized name: version}`` from ``poetry.lock``, ``uv.lock`` or ``Cargo.lock``."""
    data = toml.loads(text)
    out: dict[str, str] = {}
    for pkg in data.get("package") or []:
        if isinstance(pkg, dict) and "name" in pkg and "version" in pkg:
            out[normalize_name(str(pkg["name"]))] = str(pkg["version"])
    return out


def parse_go_mod(text: str, source: str = "go.mod") -> tuple[dict[str, str], list[Dependency]]:
    """Return ``({"module": ..., "go": ...}, deps)`` for a ``go.mod`` file."""
    meta: dict[str, str] = {}
    deps: list[Dependency] = []
    in_block = False
    block_kind = ""
    for raw in text.splitlines():
        line = raw.strip()
        indirect = "// indirect" in line
        line = line.split("//", 1)[0].strip()
        if not line:
            continue
        if in_block:
            if line == ")":
                in_block = False
                continue
            if block_kind == "require":
                parts = line.split()
                if len(parts) >= 2:
                    deps.append(
                        Dependency(name=parts[0], spec=parts[1], ecosystem="go", source=source, kind="indirect" if indirect else "runtime", locked_version=parts[1])
                    )
            continue
        if line.startswith("module "):
            meta["module"] = line.split(None, 1)[1].strip()
        elif line.startswith("go "):
            meta["go"] = line.split(None, 1)[1].strip()
        elif line.startswith("toolchain "):
            meta["toolchain"] = line.split(None, 1)[1].strip()
        elif re.match(r"^(require|replace|exclude|retract)\s*\($", line):
            in_block = True
            block_kind = line.split()[0].rstrip("(")
        elif line.startswith("require "):
            parts = line.split()[1:]
            if len(parts) >= 2:
                deps.append(Dependency(name=parts[0], spec=parts[1], ecosystem="go", source=source, kind="indirect" if indirect else "runtime", locked_version=parts[1]))
    return meta, deps


def parse_cargo_toml(text: str, source: str = "Cargo.toml") -> list[Dependency]:
    data = toml.loads(text)
    deps: list[Dependency] = []

    def add(table: dict, kind: str) -> None:
        for name, value in (table or {}).items():
            if isinstance(value, str):
                spec, optional = value, False
            elif isinstance(value, dict):
                spec = str(value.get("version", ""))
                if not spec and ("path" in value or "git" in value):
                    spec = "@ " + str(value.get("path") or value.get("git"))
                optional = bool(value.get("optional"))
                name = str(value.get("package", name))
            else:
                continue
            deps.append(Dependency(name=name, spec=spec, ecosystem="cargo", source=source, kind="optional:cargo" if optional else kind))

    add(data.get("dependencies") or {}, "runtime")
    add(data.get("dev-dependencies") or {}, "dev")
    add(data.get("build-dependencies") or {}, "build")
    for _target, tdata in (data.get("target") or {}).items():
        if isinstance(tdata, dict):
            add(tdata.get("dependencies") or {}, "runtime")
            add(tdata.get("dev-dependencies") or {}, "dev")
    ws = (data.get("workspace") or {}).get("dependencies") or {}
    add(ws, "workspace")
    return deps


def find_manifests(root: Path, max_depth: int = 2, exclude: tuple[str, ...] = ()) -> list[Path]:
    """Find manifest and lock files under *root* up to *max_depth* directory levels."""
    skip = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "target", "dist", "build", ".tox", ".mypy_cache", ".pytest_cache", "site-packages", *exclude}
    names = {"pyproject.toml", "setup.cfg", "Pipfile", "package.json", "go.mod", "Cargo.toml", *LOCK_FILES}
    found: list[Path] = []
    seen_dirs: set[Path] = set()

    def walk(d: Path, depth: int) -> None:
        try:
            real = d.resolve()
        except OSError:
            return
        if real in seen_dirs:
            return
        seen_dirs.add(real)
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for p in entries:
            try:
                is_dir = p.is_dir()
                is_file = p.is_file()
            except OSError:
                continue
            if is_dir:
                if p.name == "requirements":
                    try:
                        found.extend(sorted(q for q in p.glob("*.txt") if q.is_file()))
                    except OSError:
                        pass
                elif depth < max_depth and p.name not in skip and not p.name.startswith("."):
                    walk(p, depth + 1)
            elif is_file and (p.name in names or (p.name.startswith("requirements") and p.suffix == ".txt")):
                found.append(p)

    walk(root, 0)
    # de-duplicate while preserving order
    seen: set[Path] = set()
    out = []
    for p in found:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def parse_manifest_file(path: Path, root: Path | None = None) -> tuple[list[Dependency], dict[str, str]]:
    """Parse a manifest file. Returns ``(declared deps, metadata)``."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    source = str(path.relative_to(root)).replace("\\", "/") if root else path.name
    name = path.name
    if name.startswith("requirements") and name.endswith(".txt") or path.parent.name == "requirements":
        return parse_requirements_txt(text, source=source, base_dir=path.parent, _seen={str(path.resolve())}), {}
    if name == "pyproject.toml":
        return parse_pyproject(text, source), {}
    if name == "setup.cfg":
        return parse_setup_cfg(text, source), {}
    if name == "Pipfile":
        return parse_pipfile(text, source), {}
    if name == "package.json":
        return parse_package_json(text, source), {}
    if name == "go.mod":
        meta, deps = parse_go_mod(text, source)
        return deps, meta
    if name == "Cargo.toml":
        return parse_cargo_toml(text, source), {}
    return [], {}
