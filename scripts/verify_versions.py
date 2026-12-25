"""Verify cross-package version parity across IronTools.

Pure-stdlib Python 3.10+ checker validating:
1. Root ``pyproject.toml`` ``project.version`` == ``src/irontools/__init__.py`` ``__version__``.
2. Every ``tools/*/pyproject.toml`` ``project.version`` == ``tools/*/src/<pkg>/__init__.py``
   ``__version__`` == root version.
3. Every ``irontools-*`` constraint in root ``[project.optional-dependencies]`` is consistent
   with the root version and references a real tool package.
4. ``CHANGELOG.md`` contains a heading for ``## [<ver>]`` or ``## [v<ver>]``.
5. When ``--tag <tag>`` is passed, ``<tag> == f"v{version}"``.

Exit codes:
  0  all checks passed
  1  parity or validation mismatch
  2  usage or invocation error
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

try:
    import tomllib as _tomllib
except ModuleNotFoundError:  # Python 3.10
    _tomllib = None  # type: ignore[assignment]

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_DEFAULT_TOOL_COUNT = 15

_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(.*)$")
_SPEC_CLAUSE_RE = re.compile(r"(===|==|~=|!=|<=|>=|<|>)\s*([A-Za-z0-9._+-]+)")
_SECTION_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
_KV_STR_RE = re.compile(r"""^\s*([A-Za-z0-9_.-]+)\s*=\s*(?:"([^"\\]*(?:\\.[^"\\]*)*)"|'([^']*)')\s*(?:#.*)?$""")
_KV_ARR_START_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=\s*\[(.*)$")
_QUOTED_STR_RE = re.compile(r""""([^"\\]*(?:\\.[^"\\]*)*)"|'([^']*)'""")


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def _strip_toml_comment(line: str) -> str:
    """Strip an unquoted ``# ...`` comment from a single TOML line."""
    in_double = False
    in_single = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_double:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == "#":
                return line[:idx]
    return line


def _find_unquoted_char(text: str, target: str) -> int:
    """Return index of first unquoted occurrence of ``target`` in ``text``, or -1."""
    in_double = False
    in_single = False
    escaped = False
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if in_double:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == target:
                return idx
    return -1


def _parse_toml_minimal_fallback(text: str) -> dict[str, Any]:
    """Minimal stdlib-only fallback parser extracting [project] and [project.optional-dependencies]."""
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n")
    data: dict[str, Any] = {}
    current_section: tuple[str, ...] = ()
    lines = cleaned.splitlines()
    i = 0

    def _ensure_section(path: tuple[str, ...]) -> dict[str, Any]:
        node = data
        for part in path:
            nxt = node.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                node[part] = nxt
            node = nxt
        return node

    while i < len(lines):
        raw = lines[i]
        stripped = _strip_toml_comment(raw).strip()
        i += 1
        if not stripped:
            continue
        m_sec = _SECTION_RE.match(stripped)
        if m_sec:
            current_section = tuple(p.strip().strip('"').strip("'") for p in m_sec.group(1).split("."))
            _ensure_section(current_section)
            continue

        m_str = _KV_STR_RE.match(stripped)
        if m_str:
            key = m_str.group(1)
            val = m_str.group(2) if m_str.group(2) is not None else (m_str.group(3) or "")
            _ensure_section(current_section)[key] = val
            continue

        m_arr = _KV_ARR_START_RE.match(stripped)
        if m_arr:
            key = m_arr.group(1)
            buf = m_arr.group(2)
            close_idx = _find_unquoted_char(buf, "]")
            while close_idx == -1 and i < len(lines):
                buf += "\n" + _strip_toml_comment(lines[i])
                i += 1
                close_idx = _find_unquoted_char(buf, "]")
            body = buf[:close_idx] if close_idx != -1 else buf
            items = [
                (m.group(1) if m.group(1) is not None else (m.group(2) or ""))
                for m in _QUOTED_STR_RE.finditer(body)
            ]
            _ensure_section(current_section)[key] = items
            continue

    return data


def load_toml_text(text: str, *, repo_root: Path | None = None, force_fallback: bool = False) -> dict[str, Any]:
    """Parse TOML using stdlib ``tomllib`` (3.11+), ``irontools.config``, or stdlib fallback (3.10)."""
    cleaned = text.lstrip("\ufeff")
    if _tomllib is not None and not force_fallback:
        parsed = _tomllib.loads(cleaned)
        if not isinstance(parsed, dict):
            raise ValueError("TOML root must be a table")
        return parsed

    if not force_fallback:
        src_dir = (repo_root or DEFAULT_REPO_ROOT) / "src"
        if src_dir.is_dir():
            src_str = str(src_dir.resolve())
            if src_str not in sys.path:
                sys.path.insert(0, src_str)
        try:
            from irontools.config import loads_toml as _irontools_loads_toml

            return _irontools_loads_toml(cleaned)
        except Exception:  # noqa: BLE001
            pass

    return _parse_toml_minimal_fallback(cleaned)


def extract_init_version(init_path: Path) -> str | None:
    """Safely extract string literal ``__version__`` from an ``__init__.py`` via ``ast.parse``."""
    if not init_path.is_file():
        return None
    text = init_path.read_text(encoding="utf-8-sig")
    try:
        tree = ast.parse(text, filename=str(init_path))
    except SyntaxError:
        return None

    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__version__":
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        return node.value.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "__version__":
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    return node.value.value
    return None


def _check_changelog(changelog_path: Path, version: str) -> tuple[bool, str | None, str | None]:
    """Return ``(ok, matched_heading, error_message)`` for ``CHANGELOG.md``."""
    if not changelog_path.is_file():
        return False, None, f"missing changelog: {changelog_path.name}"
    text = changelog_path.read_text(encoding="utf-8-sig")
    pattern = re.compile(rf"^##\s+\[v?{re.escape(version)}\](?:\s|$|-)")
    for line in text.splitlines():
        if pattern.match(line.strip()):
            return True, line.strip(), None
    return (
        False,
        None,
        f"CHANGELOG.md is missing a heading for '## [{version}]' or '## [v{version}]'",
    )


def verify_versions(
    root: Path,
    *,
    tag: str | None = None,
    expected_tools: int | None = None,
) -> dict[str, Any]:
    """Verify version parity across root package, all tools, optional deps, changelog, and optional tag."""
    repo_root = root.resolve()
    errors: list[str] = []

    root_pyproject_path = repo_root / "pyproject.toml"
    if not root_pyproject_path.is_file():
        errors.append(f"missing root pyproject.toml at {root_pyproject_path}")
        return {
            "ok": False,
            "root": str(repo_root),
            "version": None,
            "tag": tag,
            "root_package": None,
            "tools": [],
            "optional_dependencies": [],
            "changelog": {"path": "CHANGELOG.md", "found": False, "matched_heading": None},
            "errors": errors,
        }

    try:
        root_toml = load_toml_text(root_pyproject_path.read_text(encoding="utf-8-sig"), repo_root=repo_root)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"failed to parse root pyproject.toml: {exc}")
        return {
            "ok": False,
            "root": str(repo_root),
            "version": None,
            "tag": tag,
            "root_package": None,
            "tools": [],
            "optional_dependencies": [],
            "changelog": {"path": "CHANGELOG.md", "found": False, "matched_heading": None},
            "errors": errors,
        }

    project = root_toml.get("project") if isinstance(root_toml.get("project"), dict) else {}
    root_name = project.get("name")
    root_version = project.get("version")
    if not isinstance(root_version, str) or not root_version.strip():
        errors.append("root pyproject.toml is missing a non-empty [project].version")
        root_version = ""
    else:
        root_version = root_version.strip()

    root_init_path = repo_root / "src" / "irontools" / "__init__.py"
    root_init_version = extract_init_version(root_init_path)
    root_ok = bool(root_version) and root_init_version == root_version
    if root_init_version is None:
        errors.append(f"missing or unparseable __version__ in {root_init_path.relative_to(repo_root).as_posix()}")
    elif root_version and root_init_version != root_version:
        errors.append(
            f"root version mismatch: pyproject.toml={root_version!r} != "
            f"src/irontools/__init__.py={root_init_version!r}"
        )

    root_pkg_info = {
        "name": root_name or "irontools",
        "pyproject_version": root_version or None,
        "init_version": root_init_version,
        "ok": root_ok,
    }

    # Discover and check all tools/*/pyproject.toml
    tools_dir = repo_root / "tools"
    tool_dirs = (
        sorted(p for p in tools_dir.iterdir() if p.is_dir() and (p / "pyproject.toml").is_file())
        if tools_dir.is_dir()
        else []
    )
    if expected_tools is not None and len(tool_dirs) != expected_tools:
        errors.append(f"expected {expected_tools} tool packages under tools/, found {len(tool_dirs)}")
    elif not tool_dirs:
        errors.append("no tool packages found under tools/")

    tool_reports: list[dict[str, Any]] = []
    discovered_dist_names: set[str] = set()

    for tdir in tool_dirs:
        t_pyproject_path = tdir / "pyproject.toml"
        pkg_name = tdir.name.replace("-", "_")
        t_init_path = tdir / "src" / pkg_name / "__init__.py"

        try:
            t_toml = load_toml_text(t_pyproject_path.read_text(encoding="utf-8-sig"), repo_root=repo_root)
            t_proj = t_toml.get("project") if isinstance(t_toml.get("project"), dict) else {}
            t_dist_name = str(t_proj.get("name") or f"irontools-{tdir.name}")
            t_ver = t_proj.get("version")
            t_ver_str = t_ver.strip() if isinstance(t_ver, str) else None
        except Exception as exc:  # noqa: BLE001
            t_dist_name = f"irontools-{tdir.name}"
            t_ver_str = None
            errors.append(f"failed to parse tools/{tdir.name}/pyproject.toml: {exc}")

        discovered_dist_names.add(_normalize_dist_name(t_dist_name))
        t_init_ver = extract_init_version(t_init_path)

        t_ok = True
        if not t_ver_str:
            t_ok = False
            errors.append(f"tools/{tdir.name}/pyproject.toml is missing [project].version")
        elif root_version and t_ver_str != root_version:
            t_ok = False
            errors.append(
                f"tools/{tdir.name}/pyproject.toml version {t_ver_str!r} != root version {root_version!r}"
            )

        if t_init_ver is None:
            t_ok = False
            errors.append(f"missing or unparseable __version__ in tools/{tdir.name}/src/{pkg_name}/__init__.py")
        else:
            if t_ver_str and t_init_ver != t_ver_str:
                t_ok = False
                errors.append(
                    f"tools/{tdir.name} mismatch: pyproject.toml={t_ver_str!r} != "
                    f"src/{pkg_name}/__init__.py={t_init_ver!r}"
                )
            elif root_version and t_init_ver != root_version:
                t_ok = False
                errors.append(
                    f"tools/{tdir.name}/src/{pkg_name}/__init__.py version {t_init_ver!r} != "
                    f"root version {root_version!r}"
                )

        tool_reports.append(
            {
                "dir": tdir.name,
                "name": t_dist_name,
                "package": pkg_name,
                "pyproject_version": t_ver_str,
                "init_version": t_init_ver,
                "ok": t_ok,
            }
        )

    # Check [project.optional-dependencies] irontools-* constraints and require `all` extra
    opt_deps = project.get("optional-dependencies")
    opt_dep_reports: list[dict[str, Any]] = []
    has_all_extra = isinstance(opt_deps, dict) and isinstance(opt_deps.get("all"), list)
    if discovered_dist_names and not has_all_extra:
        errors.append(
            "root pyproject.toml is missing [project.optional-dependencies].all covering all discovered tools"
        )
    if isinstance(opt_deps, dict):
        for extra_name, reqs in sorted(opt_deps.items()):
            if not isinstance(reqs, list):
                continue
            seen_in_extra: set[str] = set()
            for req in reqs:
                if not isinstance(req, str):
                    continue
                req_no_marker = req.split(";", 1)[0].strip()
                m_req = _REQ_NAME_RE.match(req_no_marker)
                if not m_req:
                    continue
                dep_name = _normalize_dist_name(m_req.group(1))
                spec_str = m_req.group(2).strip()
                if not dep_name.startswith("irontools-"):
                    continue
                seen_in_extra.add(dep_name)
                dep_ok = True
                dep_reason: str | None = None

                if discovered_dist_names and dep_name not in discovered_dist_names:
                    dep_ok = False
                    dep_reason = f"unknown tool dependency {dep_name!r} in extra [{extra_name}]"
                    errors.append(dep_reason)
                else:
                    clauses = _SPEC_CLAUSE_RE.findall(spec_str)
                    bound_clauses = [(op, ver) for op, ver in clauses if op in (">=", "==", "===", "~=")]
                    if not bound_clauses:
                        dep_ok = False
                        dep_reason = (
                            f"optional dependency {req!r} in extra [{extra_name}] is missing a "
                            f"version bound matching {root_version!r}"
                        )
                        errors.append(dep_reason)
                    elif root_version and not any(ver == root_version for _, ver in bound_clauses):
                        dep_ok = False
                        dep_reason = (
                            f"optional dependency {req!r} in extra [{extra_name}] does not match "
                            f"root version {root_version!r}"
                        )
                        errors.append(dep_reason)

                opt_dep_reports.append(
                    {
                        "extra": extra_name,
                        "requirement": req,
                        "package": dep_name,
                        "specifier": spec_str,
                        "ok": dep_ok,
                        "error": dep_reason,
                    }
                )

            if extra_name == "all" and discovered_dist_names:
                missing_from_all = sorted(discovered_dist_names - seen_in_extra)
                if missing_from_all:
                    errors.append(
                        f"root [project.optional-dependencies].all is missing tool(s): "
                        + ", ".join(missing_from_all)
                    )

    # Check CHANGELOG.md
    changelog_path = repo_root / "CHANGELOG.md"
    if root_version:
        cl_ok, cl_heading, cl_err = _check_changelog(changelog_path, root_version)
        if cl_err:
            errors.append(cl_err)
    else:
        cl_ok, cl_heading = False, None

    # Check --tag parity if requested
    tag_ok: bool | None = None
    if tag is not None:
        expected_tag = f"v{root_version}" if root_version else ""
        tag_ok = bool(root_version) and tag == expected_tag
        if not tag_ok:
            errors.append(f"tag mismatch: expected {expected_tag!r} for version {root_version!r}, got {tag!r}")

    return {
        "ok": len(errors) == 0,
        "root": str(repo_root),
        "version": root_version or None,
        "tag": tag,
        "tag_ok": tag_ok,
        "root_package": root_pkg_info,
        "tools": tool_reports,
        "optional_dependencies": opt_dep_reports,
        "changelog": {
            "path": "CHANGELOG.md",
            "found": cl_ok,
            "matched_heading": cl_heading,
        },
        "errors": errors,
    }


def _render_text(report: dict[str, Any]) -> str:
    lines: list[str] = []
    status = "PASS" if report["ok"] else "FAIL"
    ver = report.get("version") or "<unknown>"
    n_tools = len(report.get("tools", []))
    n_deps = len(report.get("optional_dependencies", []))
    lines.append(f"[{status}] IronTools version parity check (v{ver})")
    lines.append(f"  root package : {report['root_package']['name']} == {ver}" if report.get("root_package") else "  root package : missing")
    lines.append(f"  tool packages: {sum(1 for t in report.get('tools', []) if t['ok'])}/{n_tools} matched")
    lines.append(f"  optional deps: {sum(1 for d in report.get('optional_dependencies', []) if d['ok'])}/{n_deps} consistent")
    cl = report.get("changelog", {})
    lines.append(
        f"  CHANGELOG.md : {'matched ' + repr(cl['matched_heading']) if cl.get('found') else 'MISSING'}"
    )
    if report.get("tag") is not None:
        lines.append(f"  release tag  : {report['tag']} ({'OK' if report.get('tag_ok') else 'MISMATCH'})")
    if report["errors"]:
        lines.append("Errors:")
        for err in report["errors"]:
            lines.append(f"  - {err}")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_versions.py",
        description="Verify version parity across root irontools, all 15 tools, optional dependencies, CHANGELOG.md, and git tag.",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="Repository root directory (default: IronTools repo root).",
    )
    parser.add_argument(
        "--tag",
        default=None,
        help="Optional release git tag to check (e.g. v0.1.0; must equal f'v{version}').",
    )
    parser.add_argument(
        "--expected-tools",
        type=int,
        default=None,
        help="Exact number of tool packages expected under tools/ (defaults to 15 on repo root, unconstrained when --root is custom).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON report to stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.tag is not None and not args.tag.strip():
        print("error: --tag must not be empty", file=sys.stderr)
        return 2

    if args.expected_tools is not None and args.expected_tools < 0:
        print("error: --expected-tools must be >= 0", file=sys.stderr)
        return 2

    if args.root is None:
        repo_root = DEFAULT_REPO_ROOT
        expected_tools = EXPECTED_DEFAULT_TOOL_COUNT if args.expected_tools is None else (
            None if args.expected_tools == 0 else args.expected_tools
        )
    else:
        repo_root = Path(args.root).expanduser().resolve()
        if not repo_root.is_dir():
            print(f"error: --root directory does not exist: {repo_root}", file=sys.stderr)
            return 2
        expected_tools = None if (args.expected_tools is None or args.expected_tools == 0) else args.expected_tools

    report = verify_versions(
        repo_root,
        tag=args.tag.strip() if args.tag is not None else None,
        expected_tools=expected_tools,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(_render_text(report), end="")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
