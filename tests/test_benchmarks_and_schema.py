"""Validation tests for IronTrace JSON Schema, GitHub Actions/Workflows, release scripts, docs, and benchmarks."""
from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import io
import json
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "docs" / "irontrace.v1.schema.json"
BENCHMARK_SCRIPT = ROOT / "benchmarks" / "run_benchmarks.py"
VERIFY_VERSIONS_SCRIPT = ROOT / "scripts" / "verify_versions.py"
BUILD_DISTS_SCRIPT = ROOT / "scripts" / "build_dists.py"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
VERIFY_ACTION = ROOT / ".github" / "actions" / "verify" / "action.yml"
BUG_TEMPLATE = ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"
FEATURE_TEMPLATE = ROOT / ".github" / "ISSUE_TEMPLATE" / "feature_request.yml"
PR_TEMPLATE = ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md"


def _load_yaml_if_available(text: str) -> Any | None:
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return None
    return yaml.safe_load(text)


def _import_script(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. Canonical IronTrace JSON Schema structural checks
# ---------------------------------------------------------------------------
def test_irontrace_schema_structure() -> None:
    assert SCHEMA_PATH.is_file(), f"missing {SCHEMA_PATH}"
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert schema.get("$schema") == "https://json-schema.org/draft/2020-12/schema"
    assert isinstance(schema.get("$id"), str) and schema["$id"].endswith("irontrace.v1.schema.json")
    assert schema.get("type") == "object"
    assert schema.get("additionalProperties") is True
    assert set(schema.get("required", [])) == {"v", "run_id", "seq", "ts", "type", "data"}

    props = schema["properties"]
    assert props["v"].get("const") == 1
    assert props["seq"].get("minimum") == 0
    assert props["ts"].get("type") == "number"
    assert props["data"].get("additionalProperties") is True

    # Confirm every core + standard extension event type is conditioned in allOf and resolves in $defs
    expected_types = {
        "run_start",
        "decision",
        "llm_call",
        "tool_call",
        "tool_result",
        "state_change",
        "observation",
        "error",
        "run_end",
        "span_start",
        "span_end",
    }
    defs = schema.get("$defs", {})
    seen_types: set[str] = set()
    for rule in schema.get("allOf", []):
        const_type = rule["if"]["properties"]["type"]["const"]
        seen_types.add(const_type)
        ref = rule["then"]["properties"]["data"]["$ref"]
        assert ref.startswith("#/$defs/")
        def_name = ref.split("/", 2)[2]
        assert def_name in defs, f"dangling $ref: {ref}"
        assert defs[def_name].get("additionalProperties") is True, f"{def_name} must allow additionalProperties"

    assert seen_types == expected_types
    # tool_result.data.output must be required and accept null (no restrictive type)
    tr_def = defs["toolResultData"]
    assert "output" in tr_def["required"]
    assert "type" not in tr_def["properties"]["output"]


# ---------------------------------------------------------------------------
# 2. GitHub workflows, composite action, and issue/PR templates
# ---------------------------------------------------------------------------
def _assert_clean_yaml_file(path: Path) -> str:
    assert path.is_file(), f"missing YAML file: {path}"
    raw = path.read_bytes()
    assert b"\r\n" not in raw, f"{path} contains CRLF line endings"
    text = raw.decode("utf-8")
    for lineno, line in enumerate(text.splitlines(), start=1):
        assert not line.startswith("\t"), f"{path}:{lineno} uses tab indentation"
    parsed = _load_yaml_if_available(text)
    if parsed is not None:
        assert isinstance(parsed, dict), f"{path} did not parse as a YAML mapping"
    return text


def _assert_clean_text_file(path: Path) -> str:
    assert path.is_file(), f"missing file: {path}"
    raw = path.read_bytes()
    assert b"\r\n" not in raw, f"{path} contains CRLF line endings"
    return raw.decode("utf-8")


def _assert_no_unsafe_run_interpolation(text: str, parsed: dict[str, Any] | None, label: str) -> None:
    """Ensure workflow/action ``run:`` shells never directly interpolate ``${{ inputs.* }}`` or ``${{ github.* }}``."""
    if parsed is not None:
        steps: list[tuple[str, dict[str, Any]]] = []
        if isinstance(parsed.get("jobs"), dict):
            for job_name, job in parsed["jobs"].items():
                if isinstance(job, dict):
                    for step in job.get("steps", []):
                        if isinstance(step, dict):
                            steps.append((f"{label}:{job_name}:{step.get('name', '<step>')}", step))
        elif isinstance(parsed.get("runs"), dict):
            for step in parsed["runs"].get("steps", []):
                if isinstance(step, dict):
                    steps.append((f"{label}:{step.get('name', '<step>')}", step))
        for ctx, step in steps:
            run_body = str(step.get("run", ""))
            assert "${{ inputs." not in run_body, f"unsafe inputs interpolation inside run: {ctx}"
            assert "${{ github." not in run_body, f"unsafe github.* interpolation inside run: {ctx}"
        return

    # Pure-stdlib indentation-aware fallback when PyYAML is not installed
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)run:\s*(.*)$", lines[i])
        if m:
            indent = len(m.group(1))
            rest = m.group(2).strip()
            if rest in ("|", ">", "|-", ">-"):
                block_lines: list[str] = []
                i += 1
                while i < len(lines):
                    ln = lines[i]
                    if ln.strip() == "" or (len(ln) - len(ln.lstrip(" "))) > indent:
                        block_lines.append(ln)
                        i += 1
                    else:
                        break
                body = "\n".join(block_lines)
            else:
                body = rest
                i += 1
            assert "${{ inputs." not in body, f"unsafe inputs interpolation in {label}"
            assert "${{ github." not in body, f"unsafe github.* interpolation in {label}"
            continue
        i += 1


def test_ci_workflow_valid() -> None:
    text = _assert_clean_yaml_file(CI_WORKFLOW)
    assert "permissions:" in text and "contents: read" in text
    assert "python scripts/test_all.py" in text
    assert "pytest tools tests" in text
    assert "pip install --upgrade setuptools wheel" in text
    assert 'Path("pyproject.toml").is_file()' in text
    assert "irontools" in text
    assert "docs/irontrace.v1.schema.json" in text
    assert ".github/actions/verify/action.yml" in text
    assert ".github/workflows/release.yml" in text
    assert "benchmarks/run_benchmarks.py" in text
    assert "scripts/verify_versions.py" in text
    assert "scripts/build_dists.py" in text
    assert "twine check --strict" in text
    assert "uses: ./.github/actions/verify" in text
    assert "ruff check src tools tests scripts benchmarks" in text
    assert "--select E9,F63,F7,F82" in text

    parsed = _load_yaml_if_available(text)
    if parsed is not None:
        assert {"test", "packaging", "repo-checks", "dist-check", "dogfood-action", "lint"} <= set(parsed["jobs"])
    _assert_no_unsafe_run_interpolation(text, parsed, "ci.yml")


def test_release_workflow_valid() -> None:
    text = _assert_clean_yaml_file(RELEASE_WORKFLOW)
    assert '"v*"' in text or "'v*'" in text or "- v*" in text
    assert "workflow_dispatch:" in text
    assert "dry_run:" in text
    assert "default: true" in text
    assert "scripts/verify_versions.py" in text
    assert "scripts/build_dists.py" in text
    assert "twine check --strict" in text
    assert "doctor" in text and "--strict" in text
    assert "cwd=tmp" in text
    assert "gh release create" in text
    assert "gh release view" in text
    assert "CHANGELOG.md" in text
    assert "SHA256SUMS.txt" in text
    assert "ENABLE_PYPI_PUBLISH" in text
    assert "id-token: write" in text
    assert "pypa/gh-action-pypi-publish@release/v1" in text
    assert "dist-tools/" in text and "dist-root/" in text

    parsed = _load_yaml_if_available(text)
    if parsed is not None:
        assert {"build", "github-release", "publish-pypi"} <= set(parsed["jobs"])
        assert parsed["jobs"]["github-release"]["permissions"]["contents"] == "write"
        assert parsed["jobs"]["publish-pypi"]["permissions"]["id-token"] == "write"
        assert parsed["jobs"]["github-release"]["needs"] == "build"
        assert parsed["jobs"]["publish-pypi"]["needs"] == "build"
        pub_steps = parsed["jobs"]["publish-pypi"]["steps"]
        publish_dirs = [
            s.get("with", {}).get("packages-dir")
            for s in pub_steps
            if s.get("uses") == "pypa/gh-action-pypi-publish@release/v1"
        ]
        assert publish_dirs == ["dist-tools/", "dist-root/"], (
            f"expected sub-packages published before root irontools, got {publish_dirs}"
        )
    _assert_no_unsafe_run_interpolation(text, parsed, "release.yml")


def test_verify_composite_action_valid() -> None:
    text = _assert_clean_yaml_file(VERIFY_ACTION)
    assert 'using: "composite"' in text or "using: composite" in text
    for inp in ("mode", "target", "root", "format", "sarif-file", "python-version", "irontools-ref"):
        assert f"  {inp}:" in text, f"missing action input {inp!r}"
    for out_name in ("status", "report-path"):
        assert f"  {out_name}:" in text, f"missing action output {out_name!r}"
    for mode in ("verify-run", "check-trace", "verify-spec", "code-cycles", "experiment-gate"):
        assert mode in text, f"missing verify action mode {mode!r}"
    assert "GITHUB_STEP_SUMMARY" in text
    assert "GITHUB_OUTPUT" in text

    # Security: ensure inputs are passed via env:, NEVER interpolated inside run: blocks
    parsed = _load_yaml_if_available(text)
    if parsed is not None:
        assert parsed["runs"]["using"] == "composite"
    _assert_no_unsafe_run_interpolation(text, parsed, "action.yml")


def test_community_governance_files_and_templates() -> None:
    # Issue templates (YAML forms)
    for tpl in (BUG_TEMPLATE, FEATURE_TEMPLATE):
        text = _assert_clean_yaml_file(tpl)
        assert "name:" in text and "description:" in text and "body:" in text
        parsed = _load_yaml_if_available(text)
        if parsed is not None:
            assert isinstance(parsed.get("name"), str) and parsed["name"]
            assert isinstance(parsed.get("description"), str) and parsed["description"]
            assert isinstance(parsed.get("body"), list) and len(parsed["body"]) >= 3

    # PR template
    pr_text = _assert_clean_text_file(PR_TEMPLATE)
    assert "scripts/test_all.py" in pr_text
    assert "ruff check" in pr_text
    assert "scripts/verify_versions.py" in pr_text

    # CHANGELOG.md
    changelog = _assert_clean_text_file(ROOT / "CHANGELOG.md")
    assert re.search(r"(?m)^##\s+\[v?0\.1\.0\]", changelog)
    assert "C/C++" not in changelog
    assert "C#" in changelog
    assert "20 MCP tools" in changelog
    assert "irontools://irontrace-schema" in changelog
    assert "Pareto" in changelog
    assert "PEP 639" in changelog and "py.typed" in changelog
    for tool_pkg in (
        "irontools-flight-recorder",
        "irontools-objective-verifier",
        "irontools-workflow-distiller",
        "irontools-code-indexer",
        "irontools-gui-mapper",
        "irontools-environment-cloner",
    ):
        assert tool_pkg in changelog

    # SECURITY.md
    security = _assert_clean_text_file(ROOT / "SECURITY.md")
    assert "_NoRedirect" in security
    assert "is_relative_to" in security
    assert "Redactor" in security
    assert "security/advisories/new" in security

    # CONTRIBUTING.md
    contributing = _assert_clean_text_file(ROOT / "CONTRIBUTING.md")
    assert "scripts/test_all.py" in contributing
    assert "py.typed" in contributing
    assert "ruff check" in contributing
    assert "scripts/verify_versions.py" in contributing
    assert "scripts/build_dists.py" in contributing
    assert "ENABLE_PYPI_PUBLISH" in contributing

    # README.md links to community files
    readme = _assert_clean_text_file(ROOT / "README.md")
    for doc in ("CHANGELOG.md", "SECURITY.md", "CONTRIBUTING.md"):
        assert f"({doc})" in readme, f"README.md missing link to {doc}"


# ---------------------------------------------------------------------------
# 3. Release scripts: verify_versions.py & build_dists.py
# ---------------------------------------------------------------------------
def _make_synthetic_repo(
    base: Path,
    *,
    root_ver: str = "0.1.0",
    root_init_ver: str = "0.1.0",
    tool_ver: str = "0.1.0",
    tool_init_ver: str = "0.1.0",
    dep_spec: str = ">=0.1.0",
    changelog_ver: str | None = "0.1.0",
    include_py_typed: bool = True,
    include_license: bool = True,
) -> Path:
    repo = base / "repo"
    (repo / "src" / "irontools").mkdir(parents=True)
    (repo / "tools" / "alpha-tool" / "src" / "alpha_tool").mkdir(parents=True)

    (repo / "pyproject.toml").write_text(
        f"""[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "irontools"
version = "{root_ver}"
readme = "README.md"
requires-python = ">=3.10"
dependencies = []

[project.optional-dependencies]
all = [
    "irontools-alpha-tool{dep_spec}",
]

[tool.setuptools.packages.find]
where = ["src"]
""",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "src" / "irontools" / "__init__.py").write_text(
        f'__version__ = "{root_init_ver}"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "README.md").write_text(
        '<img src="assets/hero.svg" alt="Hero"/>\nSee [Alpha](tools/alpha-tool).\n',
        encoding="utf-8",
        newline="\n",
    )
    if include_license:
        (repo / "LICENSE").write_text("MIT License\n", encoding="utf-8", newline="\n")
    if include_py_typed:
        (repo / "src" / "irontools" / "py.typed").write_text("", encoding="utf-8", newline="\n")

    (repo / "tools" / "alpha-tool" / "pyproject.toml").write_text(
        f"""[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "irontools-alpha-tool"
version = "{tool_ver}"
readme = "README.md"
requires-python = ">=3.10"
dependencies = []

[tool.setuptools.packages.find]
where = ["src"]
""",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tools" / "alpha-tool" / "src" / "alpha_tool" / "__init__.py").write_text(
        f'__version__ = "{tool_init_ver}"\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tools" / "alpha-tool" / "README.md").write_text(
        "See [IronTrace](../../docs/IRONTRACE.md#events) and [sample](examples/run.jsonl).\n",
        encoding="utf-8",
        newline="\n",
    )
    if include_license:
        (repo / "tools" / "alpha-tool" / "LICENSE").write_text("MIT License\n", encoding="utf-8", newline="\n")
    if include_py_typed:
        (repo / "tools" / "alpha-tool" / "src" / "alpha_tool" / "py.typed").write_text(
            "", encoding="utf-8", newline="\n"
        )

    if changelog_ver is not None:
        (repo / "CHANGELOG.md").write_text(
            f"# Changelog\n\n## [{changelog_ver}] - 2026-12-25\n\n- Initial release.\n",
            encoding="utf-8",
            newline="\n",
        )
    return repo


def test_verify_versions_real_repo_and_cli_exit_codes() -> None:
    assert VERIFY_VERSIONS_SCRIPT.is_file()
    vv = _import_script("irontools_test_verify_versions", VERIFY_VERSIONS_SCRIPT)

    # 1. Real repo parity with --tag v0.1.0 --json -> exit 0
    proc = subprocess.run(
        [sys.executable, str(VERIFY_VERSIONS_SCRIPT), "--tag", "v0.1.0", "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["ok"] is True
    assert report["version"] == "0.1.0"
    assert report["tag_ok"] is True
    assert len(report["tools"]) == 15
    assert all(t["ok"] for t in report["tools"])
    assert report["changelog"]["found"] is True
    assert report["errors"] == []

    # 2. Wrong --tag -> exit 1
    bad_tag = subprocess.run(
        [sys.executable, str(VERIFY_VERSIONS_SCRIPT), "--tag", "v9.9.9", "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert bad_tag.returncode == 1
    bad_rep = json.loads(bad_tag.stdout)
    assert bad_rep["ok"] is False
    assert bad_rep["tag_ok"] is False
    assert any("tag mismatch" in e for e in bad_rep["errors"])

    # 3. Empty --tag -> exit 2 (usage error)
    empty_tag = subprocess.run(
        [sys.executable, str(VERIFY_VERSIONS_SCRIPT), "--tag", ""],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert empty_tag.returncode == 2

    # 4. Python 3.10 minimal fallback TOML parser handles real root pyproject.toml and quoted ']' extras
    parsed_fallback = vv.load_toml_text(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8"),
        force_fallback=True,
    )
    assert parsed_fallback["project"]["name"] == "irontools"
    assert parsed_fallback["project"]["version"] == "0.1.0"
    assert len(parsed_fallback["project"]["optional-dependencies"]["all"]) == 15

    quoted_bracket_toml = """[project]
name = "irontools"
version = "0.1.0"

[project.optional-dependencies]
all = [
    "irontools-flight-recorder>=0.1.0",
    "irontools-code-indexer[treesitter]>=0.1.0",
    'irontools-gui-mapper[cdp]>=0.1.0',
]
"""
    parsed_brackets = vv.load_toml_text(quoted_bracket_toml, force_fallback=True)
    assert parsed_brackets["project"]["optional-dependencies"]["all"] == [
        "irontools-flight-recorder>=0.1.0",
        "irontools-code-indexer[treesitter]>=0.1.0",
        "irontools-gui-mapper[cdp]>=0.1.0",
    ]


def test_verify_versions_detects_all_mismatch_kinds(tmp_path: Path) -> None:
    vv = _import_script("irontools_test_verify_versions_mismatches", VERIFY_VERSIONS_SCRIPT)

    # Clean synthetic repo passes
    clean_repo = _make_synthetic_repo(tmp_path / "clean")
    rep_ok = vv.verify_versions(clean_repo, tag="v0.1.0", expected_tools=1)
    assert rep_ok["ok"] is True, rep_ok["errors"]

    # Root __init__ mismatch
    r1 = _make_synthetic_repo(tmp_path / "root_init", root_init_ver="0.2.0")
    rep1 = vv.verify_versions(r1, expected_tools=1)
    assert rep1["ok"] is False and any("src/irontools/__init__.py" in e for e in rep1["errors"])

    # Tool pyproject mismatch
    r2 = _make_synthetic_repo(tmp_path / "tool_pp", tool_ver="0.2.0", tool_init_ver="0.2.0")
    rep2 = vv.verify_versions(r2, expected_tools=1)
    assert rep2["ok"] is False and any("tools/alpha-tool/pyproject.toml" in e for e in rep2["errors"])

    # Tool __init__ mismatch
    r3 = _make_synthetic_repo(tmp_path / "tool_init", tool_init_ver="0.9.9")
    rep3 = vv.verify_versions(r3, expected_tools=1)
    assert rep3["ok"] is False and any("alpha_tool/__init__.py" in e for e in rep3["errors"])

    # Optional dependency constraint mismatch
    r4 = _make_synthetic_repo(tmp_path / "dep_mismatch", dep_spec=">=0.2.0")
    rep4 = vv.verify_versions(r4, expected_tools=1)
    assert rep4["ok"] is False and any("optional dependency" in e for e in rep4["errors"])

    # Missing CHANGELOG heading
    r5 = _make_synthetic_repo(tmp_path / "changelog_missing", changelog_ver="0.0.1")
    rep5 = vv.verify_versions(r5, expected_tools=1)
    assert rep5["ok"] is False and any("CHANGELOG.md" in e for e in rep5["errors"])

    # Missing [project.optional-dependencies] completely must fail
    r6 = _make_synthetic_repo(tmp_path / "missing_opt_deps")
    (r6 / "pyproject.toml").write_text(
        '[project]\nname = "irontools"\nversion = "0.1.0"\n',
        encoding="utf-8",
        newline="\n",
    )
    rep6 = vv.verify_versions(r6, expected_tools=1)
    assert rep6["ok"] is False and any("optional-dependencies" in e and ".all" in e for e in rep6["errors"])

    # [project.optional-dependencies] present without `all` extra must also fail
    r7 = _make_synthetic_repo(tmp_path / "missing_all_extra")
    (r7 / "pyproject.toml").write_text(
        '[project]\nname = "irontools"\nversion = "0.1.0"\n\n[project.optional-dependencies]\ndev = ["pytest>=7"]\n',
        encoding="utf-8",
        newline="\n",
    )
    rep7 = vv.verify_versions(r7, expected_tools=1)
    assert rep7["ok"] is False and any("optional-dependencies" in e and ".all" in e for e in rep7["errors"])

    # Python 3.10 fallback path on external synthetic repo must not inject target repo onto sys.path
    orig_tomllib = vv._tomllib
    try:
        vv._tomllib = None
        rep_py310 = vv.verify_versions(clean_repo, tag="v0.1.0", expected_tools=1)
    finally:
        vv._tomllib = orig_tomllib
    assert rep_py310["ok"] is True, rep_py310["errors"]
    assert str((clean_repo / "src").resolve()) not in sys.path


def test_build_dists_readme_rewriting_and_staging_preserves_worktree(tmp_path: Path) -> None:
    assert BUILD_DISTS_SCRIPT.is_file()
    bd = _import_script("irontools_test_build_dists", BUILD_DISTS_SCRIPT)

    sample = """<p align="center">
  <img src="assets/hero.svg" alt="Hero" width="100%"/>
  <a href="tools/flight-recorder"><img src='assets/cards/flight-recorder.svg'/></a>
  <a href=".github/workflows/ci.yml">CI</a>
  <a href="#-the-arsenal">Anchor</a>
  <a href="https://example.com/keep">External</a>
  <a href="mailto:hi@example.com">Mail</a>
</p>

See [IronTrace](docs/IRONTRACE.md#event-envelope), [`conformance`](tests/test_irontrace_conformance.py),
[Changelog](CHANGELOG.md), [Security](SECURITY.md), [Contributing](CONTRIBUTING.md), [MIT](LICENSE),
![loop](assets/loop.svg), and [![card](assets/cards/code-indexer.svg)](tools/code-indexer).

Inline code untouched: `<img src="assets/hero.svg">` and `[x](docs/IRONTRACE.md)`.

```html
<img src="assets/hero.svg"/>
<a href="tools/flight-recorder">do not rewrite</a>
```
"""
    rewritten = bd.rewrite_readme_links(sample, base_rel_dir=".", ref="v0.1.0")

    raw_base = "https://raw.githubusercontent.com/RealDealCPA-VR/IronTools/v0.1.0"
    blob_base = "https://github.com/RealDealCPA-VR/IronTools/blob/v0.1.0"

    assert f'src="{raw_base}/assets/hero.svg"' in rewritten
    assert f"src='{raw_base}/assets/cards/flight-recorder.svg'" in rewritten
    assert f'href="{blob_base}/tools/flight-recorder"' in rewritten
    assert f'href="{blob_base}/.github/workflows/ci.yml"' in rewritten
    assert 'href="#-the-arsenal"' in rewritten
    assert 'href="https://example.com/keep"' in rewritten
    assert 'href="mailto:hi@example.com"' in rewritten
    assert f"[IronTrace]({blob_base}/docs/IRONTRACE.md#event-envelope)" in rewritten
    assert f"[`conformance`]({blob_base}/tests/test_irontrace_conformance.py)" in rewritten
    assert f"[Changelog]({blob_base}/CHANGELOG.md)" in rewritten
    assert f"[Security]({blob_base}/SECURITY.md)" in rewritten
    assert f"[Contributing]({blob_base}/CONTRIBUTING.md)" in rewritten
    assert f"[MIT]({blob_base}/LICENSE)" in rewritten
    assert f"![loop]({raw_base}/assets/loop.svg)" in rewritten
    assert f"[![card]({raw_base}/assets/cards/code-indexer.svg)]({blob_base}/tools/code-indexer)" in rewritten
    # Inline code and fenced code blocks MUST remain untouched
    assert '`<img src="assets/hero.svg">`' in rewritten
    assert "`[x](docs/IRONTRACE.md)`" in rewritten
    assert '```html\n<img src="assets/hero.svg"/>\n<a href="tools/flight-recorder">do not rewrite</a>\n```' in rewritten

    # Per-tool relative path resolution (../../docs/IRONTRACE.md and examples/...)
    tool_md = "Spec: [IronTrace](../../docs/IRONTRACE.md#events) and [Demo](examples/runs/demo.jsonl).\n"
    tool_rewritten = bd.rewrite_readme_links(tool_md, base_rel_dir="tools/flight-recorder", ref="v0.1.0")
    assert f"[IronTrace]({blob_base}/docs/IRONTRACE.md#events)" in tool_rewritten
    assert f"[Demo]({blob_base}/tools/flight-recorder/examples/runs/demo.jsonl)" in tool_rewritten

    # Real root README.md rewrites cleanly without modifying source file
    orig_bytes = (ROOT / "README.md").read_bytes()
    pkgs = bd.discover_packages(ROOT, ["irontools"])
    assert len(pkgs) == 1 and pkgs[0].is_root
    stage_dir = bd.stage_package(pkgs[0], tmp_path / "stage", ref="v0.1.0")
    staged_readme = (stage_dir / "README.md").read_text(encoding="utf-8")
    assert f"{raw_base}/assets/hero.svg" in staged_readme
    assert 'src="assets/' not in bd._strip_code_for_verify(staged_readme)
    assert (ROOT / "README.md").read_bytes() == orig_bytes


def test_build_dists_verify_contents_and_sha256_pure_stdlib(tmp_path: Path) -> None:
    bd = _import_script("irontools_test_build_dists_verify", BUILD_DISTS_SCRIPT)
    ref = "v0.1.0"
    raw_base = f"https://raw.githubusercontent.com/RealDealCPA-VR/IronTools/{ref}"

    whl = tmp_path / "irontools-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as zf:
        zf.writestr("irontools/__init__.py", '__version__ = "0.1.0"\n')
        zf.writestr("irontools/py.typed", "")
        zf.writestr("irontools-0.1.0.dist-info/licenses/LICENSE", "MIT\n")
        zf.writestr(
            "irontools-0.1.0.dist-info/METADATA",
            f"Metadata-Version: 2.4\nName: irontools\nVersion: 0.1.0\n\n<img src=\"{raw_base}/assets/hero.svg\"/>\n",
        )

    sdist = tmp_path / "irontools-0.1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as tf:
        for arcname, content in (
            ("irontools-0.1.0/LICENSE", b"MIT\n"),
            ("irontools-0.1.0/src/irontools/py.typed", b""),
            ("irontools-0.1.0/README.md", f'<img src="{raw_base}/assets/hero.svg"/>\n'.encode("utf-8")),
        ):
            info = tarfile.TarInfo(arcname)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))

    errs = bd.verify_artifact_contents(
        whl, sdist, is_root=True, ref=ref, require_py_typed=True, require_license=True
    )
    assert errs == []

    # Missing py.typed must fail when require_py_typed=True
    whl_no_typed = tmp_path / "irontools_alpha-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(whl_no_typed, "w") as zf:
        zf.writestr("alpha/__init__.py", '__version__ = "0.1.0"\n')
        zf.writestr("irontools_alpha-0.1.0.dist-info/METADATA", "Metadata-Version: 2.4\nName: irontools-alpha\n\nOK\n")

    errs_missing = bd.verify_artifact_contents(
        whl_no_typed, sdist, is_root=False, ref=ref, require_py_typed=True, require_license=True
    )
    assert any("py.typed" in e for e in errs_missing)
    assert any("LICENSE" in e for e in errs_missing)

    # sdist missing README.md must fail verification
    sdist_no_readme = tmp_path / "irontools_alpha-0.1.0.tar.gz"
    with tarfile.open(sdist_no_readme, "w:gz") as tf:
        info = tarfile.TarInfo("irontools_alpha-0.1.0/LICENSE")
        info.size = 4
        tf.addfile(info, io.BytesIO(b"MIT\n"))
    errs_no_readme = bd.verify_artifact_contents(
        whl, sdist_no_readme, is_root=False, ref=ref, require_py_typed=False, require_license=False
    )
    assert any("missing README.md in sdist" in e for e in errs_no_readme)

    # Unrewritten tool-local examples/ and PLAN.md links must be caught
    whl_rel_local = tmp_path / "irontools_beta-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(whl_rel_local, "w") as zf:
        zf.writestr("beta/__init__.py", '__version__ = "0.1.0"\n')
        zf.writestr(
            "irontools_beta-0.1.0.dist-info/METADATA",
            "Metadata-Version: 2.4\nName: irontools-beta\n\nSee [sample](examples/run.jsonl) and [plan](PLAN.md).\n",
        )
    errs_local = bd.verify_artifact_contents(
        whl_rel_local, sdist, is_root=False, ref=ref, require_py_typed=False, require_license=False
    )
    assert any("unrewritten repo-relative link" in e for e in errs_local)

    # SHA256SUMS.txt formatting and digest accuracy
    sums_file = bd.write_sha256sums(tmp_path, [sdist, whl])
    lines = sums_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert lines[0].endswith(f"  {whl.name}")
    assert lines[1].endswith(f"  {sdist.name}")
    assert lines[0].split()[0] == hashlib.sha256(whl.read_bytes()).hexdigest()


def _has_pep639_build_toolchain() -> bool:
    """Return True when both ``build`` and ``setuptools>=77`` are installed."""
    if importlib.util.find_spec("build") is None:
        return False
    try:
        setuptools_ver = importlib.metadata.version("setuptools")
    except importlib.metadata.PackageNotFoundError:
        return False
    match = re.match(r"(\d+)", setuptools_ver)
    return match is not None and int(match.group(1)) >= 77


def test_build_dists_cli_smoke_single_package(tmp_path: Path) -> None:
    if not _has_pep639_build_toolchain():
        pytest.skip("python-build and setuptools>=77 are required for --no-isolation wheel/sdist smoke build")

    orig_readme = (ROOT / "README.md").read_bytes()
    outdir = tmp_path / "dist"
    proc = subprocess.run(
        [
            sys.executable,
            str(BUILD_DISTS_SCRIPT),
            "--packages",
            "irontools",
            "--ref",
            "v0.1.0",
            "--outdir",
            str(outdir),
            "--no-isolation",
            "--verify-contents",
            "--require-license",
            "--sha256",
            "--json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["ok"] is True
    assert report["packages_built"] == 1
    assert report["artifacts_built"] == 2
    assert (outdir / "SHA256SUMS.txt").is_file()
    assert (ROOT / "README.md").read_bytes() == orig_readme

    wheels = list(outdir.glob("*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as zf:
        meta_name = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        meta_text = zf.read(meta_name).decode("utf-8")
        assert "https://raw.githubusercontent.com/RealDealCPA-VR/IronTools/v0.1.0/assets/hero.svg" in meta_text
        assert 'src="assets/' not in meta_text


# ---------------------------------------------------------------------------
# 4. Reproducible scale benchmarks CLI test
# ---------------------------------------------------------------------------
def test_benchmarks_small_json_and_markdown(tmp_path: Path) -> None:
    before = set(p.relative_to(ROOT).as_posix() for p in ROOT.iterdir())

    proc_json = subprocess.run(
        [sys.executable, str(BENCHMARK_SCRIPT), "--scale", "small", "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    report = json.loads(proc_json.stdout)
    assert report["benchmark_version"] == 1
    assert report["scale"] == "small"
    assert report["total_elapsed_ms"] > 0

    b = report["benchmarks"]
    assert set(b) == {"code_indexer", "flight_recorder", "context_optimizer", "workflow_distiller"}

    ci = b["code_indexer"]
    assert ci["files"] >= 30 and ci["symbols"] > 0
    assert ci["files_per_sec"] > 0 and ci["avg_search_ms"] > 0 and ci["hits_found"] > 0

    fr = b["flight_recorder"]
    assert fr["events"] >= 500 and fr["valid"] is True
    assert fr["write_events_per_sec"] > 0 and fr["validate_events_per_sec"] > 0

    co = b["context_optimizer"]
    assert co["chunks"] > 0 and co["pool_tokens"] > 0
    assert co["avg_pack_ms"] > 0 and co["tokens_per_sec"] > 0
    assert co["avg_tokens_used"] <= co["budget_tokens"]

    wd = b["workflow_distiller"]
    assert wd["llm_calls"] > 0 and wd["replaceable_sites"] >= 4
    assert wd["analyze_ms"] > 0 and wd["calls_per_sec"] > 0 and wd["codegen_bytes"] > 0

    md_out = tmp_path / "bench.md"
    subprocess.run(
        [sys.executable, str(BENCHMARK_SCRIPT), "--scale", "small", "--markdown", "--out", str(md_out)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    md = md_out.read_text(encoding="utf-8")
    assert "| Benchmark |" in md
    for name in ("code-indexer", "flight-recorder", "context-optimizer", "workflow-distiller"):
        assert name in md

    after = set(p.relative_to(ROOT).as_posix() for p in ROOT.iterdir())
    assert after == before, f"benchmark left stray root entries: {after - before}"


# ---------------------------------------------------------------------------
# 5. Docs links & README SVG integrity
# ---------------------------------------------------------------------------
def test_docs_local_links_and_readme_svgs() -> None:
    md_files = [
        ROOT / "README.md",
        ROOT / "CONVENTIONS.md",
        ROOT / "CHANGELOG.md",
        ROOT / "SECURITY.md",
        ROOT / "CONTRIBUTING.md",
        ROOT / "docs" / "IRONTRACE.md",
        ROOT / "docs" / "CLI_STANDARD.md",
        ROOT / "benchmarks" / "README.md",
        ROOT / "docs" / "recipes" / "claude-code.md",
        ROOT / "docs" / "recipes" / "openai-agents.md",
        ROOT / "docs" / "recipes" / "github-actions.md",
        ROOT / "docs" / "recipes" / "cost-optimization.md",
    ]
    md_link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
    html_link_re = re.compile(r"""(?:href|src)=["']([^"']+)["']""")

    broken: list[str] = []
    for md in md_files:
        assert md.is_file(), f"missing documentation file: {md}"
        text = md.read_text(encoding="utf-8")
        stripped = re.sub(r"```.*?```", "", text, flags=re.S)
        stripped = re.sub(r"`[^`\n]+`", "", stripped)
        targets = md_link_re.findall(stripped) + html_link_re.findall(stripped)
        for raw_target in targets:
            target = raw_target.strip().split()[0]
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target_path = target.split("#", 1)[0]
            if not target_path:
                continue
            resolved = (md.parent / target_path).resolve()
            if not resolved.exists():
                broken.append(f"{md.relative_to(ROOT).as_posix()} -> {raw_target}")

    assert not broken, "broken local links:\n" + "\n".join(broken)

    # All 19 SVG assets must remain referenced in README.md
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    svgs = sorted((ROOT / "assets").rglob("*.svg"))
    assert len(svgs) == 19
    for svg in svgs:
        rel = svg.relative_to(ROOT).as_posix()
        assert rel in readme, f"SVG missing from README.md: {rel}"
