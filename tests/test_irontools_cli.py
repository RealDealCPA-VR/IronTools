"""Tests for the unified IronTools CLI, registry, config (including Python 3.10 TOML fallback), and demo."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from irontools import __version__
from irontools.cli import generate_completions, main as cli_main
from irontools.config import (
    CONFIG_FILENAME,
    WORKSPACE_DIRNAME,
    ConfigError,
    discover_config,
    init_workspace,
    load_config,
    loads_toml,
    parse_toml_fallback,
    render_starter_config,
)
from irontools.registry import (
    STAGES,
    TOOLS,
    ToolUnavailableError,
    check_tool_health,
    ensure_tool_paths,
    find_repo_root,
    get_tool,
    import_tool,
    list_tools,
    normalize_tool_name,
)


# ---------------------------------------------------------------------------
# Registry tests
# ---------------------------------------------------------------------------

def test_registry_has_all_15_tools_and_stages() -> None:
    assert len(TOOLS) == 15
    assert STAGES == ("observe", "prepare", "test", "learn")
    counts = {s: len(list_tools(s)) for s in STAGES}
    assert counts == {"observe": 4, "prepare": 3, "test": 4, "learn": 4}
    assert len({t.name for t in TOOLS}) == 15
    assert len({t.package for t in TOOLS}) == 15
    assert len({t.cli_name for t in TOOLS}) == 15


def test_registry_lookup_and_normalization() -> None:
    assert normalize_tool_name("flight_recorder") == "flight-recorder"
    assert normalize_tool_name("irontools-code-indexer") == "code-indexer"
    assert get_tool("flight-recorder") is not None
    assert get_tool("flight_recorder") is get_tool("flight-recorder")
    assert get_tool("irontools-flight-recorder") is get_tool("flight-recorder")
    assert get_tool("does-not-exist") is None

    with pytest.raises(ValueError, match="unknown stage"):
        list_tools("invalid-stage")


def test_registry_discovery_and_health(irontools_repo_root: Path) -> None:
    root = find_repo_root()
    assert root is not None
    assert root.resolve() == irontools_repo_root.resolve()
    ensure_tool_paths(root)

    for spec in TOOLS:
        health = check_tool_health(spec)
        assert health["status"] == "ok", f"tool {spec.name} unhealthy: {health}"
        assert health["has_cli"] is True
        assert health["version"] == "0.1.0"

    fr = import_tool("flight-recorder")
    assert hasattr(fr, "Recorder")

    with pytest.raises(ToolUnavailableError):
        import_tool("definitely_nonexistent_irontools_pkg_xyz")


# ---------------------------------------------------------------------------
# Config & Python 3.10 TOML fallback tests
# ---------------------------------------------------------------------------

def test_toml_fallback_parses_all_supported_types() -> None:
    sample = """\ufeff
# Full feature test for Python 3.10 fallback TOML parser
title = "IronTools\\nSuite"
literal = 'C:\\Users\\demo\\path'
escaped = "quote=\\"ok\\" tab=\\t unicode=\\u0041"
multi_basic = \"\"\"
line one
line two\"\"\"
multi_lit = '''
raw \\n line'''

[numbers]
pos = 42
neg = -1_024
hex_val = 0x1F
oct_val = 0o755
bin_val = 0b1010
flt = 3.141_59
sci = 1.5e-3
flag_t = true
flag_f = false

[collections]
tags = ["observe", "prepare", "test", "learn"] # inline comment
multiline = [
  1,
  2, # trailing comment
  3,
]
nested = [[1, 2], ["a", "b"]]
inline = { host = "127.0.0.1", port = 8765, nested.ok = true }

[nested.section]
dotted.key = "deep"
"""
    parsed_fb = parse_toml_fallback(sample)
    parsed_std = loads_toml(sample, force_fallback=False)
    assert parsed_fb == parsed_std
    assert parsed_fb["title"] == "IronTools\nSuite"
    assert parsed_fb["literal"] == "C:\\Users\\demo\\path"
    assert parsed_fb["escaped"] == 'quote="ok" tab=\t unicode=A'
    assert parsed_fb["multi_basic"] == "line one\nline two"
    assert parsed_fb["multi_lit"] == "raw \\n line"
    assert parsed_fb["numbers"]["hex_val"] == 31
    assert parsed_fb["numbers"]["oct_val"] == 0o755
    assert parsed_fb["numbers"]["bin_val"] == 10
    assert parsed_fb["numbers"]["neg"] == -1024
    assert parsed_fb["numbers"]["sci"] == pytest.approx(0.0015)
    assert parsed_fb["collections"]["inline"] == {"host": "127.0.0.1", "port": 8765, "nested": {"ok": True}}
    assert parsed_fb["nested"]["section"]["dotted"]["key"] == "deep"


def test_toml_fallback_starter_config_parity() -> None:
    starter = render_starter_config("forge-demo")
    fb = loads_toml(starter, force_fallback=True)
    native = loads_toml(starter, force_fallback=False)
    assert fb == native
    assert fb["workspace"]["name"] == "forge-demo"
    assert fb["ui"]["port"] == 8765
    assert fb["verify"]["fail_on_warnings"] is False


@pytest.mark.parametrize(
    "bad_toml",
    [
        'key = "unterminated\n',
        "key = 'unterminated\n",
        "arr = [1, 2\n",
        "[a]\nx = 1\nx = 2\n",
        "[a]\nx = 1\n[a]\ny = 2\n",
        "bad = not_a_value\n",
        "no_equals_sign\n",
        's = "\\U99999999"\n',
        's = "\\uD800"\n',
    ],
)
def test_toml_fallback_rejects_malformed_input(bad_toml: str) -> None:
    with pytest.raises(ConfigError):
        parse_toml_fallback(bad_toml)


def test_starter_config_escapes_control_chars() -> None:
    weird_name = 'ws\r\t\b\f\x07"name\\'
    starter = render_starter_config(weird_name)
    fb = loads_toml(starter, force_fallback=True)
    native = loads_toml(starter, force_fallback=False)
    assert fb == native
    assert fb["workspace"]["name"] == weird_name


def test_cli_handles_broken_config_and_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken_cfg = tmp_path / CONFIG_FILENAME
    broken_cfg.write_text("not = [valid toml\n", encoding="utf-8", newline="\n")
    monkeypatch.chdir(tmp_path)

    # doctor reports config error cleanly instead of crashing before doctor runs
    assert cli_main(["doctor", "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["config"]["status"] == "error"
    assert doc["config"]["error"]

    # list and completions still work even with broken irontools.toml in CWD
    assert cli_main(["list", "--stage", "observe", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 4
    assert cli_main(["completions", "bash"]) == 0
    assert "_irontools_completions" in capsys.readouterr().out

    # init --force repairs the broken irontools.toml
    assert cli_main(["init", "--dir", str(tmp_path), "--force", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["config_status"] == "overwritten"
    assert cli_main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["config"]["status"] == "ok"

    # init --dir <existing_file> returns exit 2 cleanly without traceback
    existing_file = tmp_path / "already_a_file.txt"
    existing_file.write_text("hello\n", encoding="utf-8")
    assert cli_main(["init", "--dir", str(existing_file)]) == 2
    assert "error:" in capsys.readouterr().err.lower()


def test_config_discover_merge_and_init_workspace(tmp_path: Path) -> None:
    res1 = init_workspace(tmp_path)
    assert res1["config_status"] == "created"
    assert (tmp_path / WORKSPACE_DIRNAME / "traces").is_dir()
    assert (tmp_path / CONFIG_FILENAME).is_file()

    # Modify config and verify idempotent init does not overwrite
    cfg_file = tmp_path / CONFIG_FILENAME
    cfg_file.write_text('[ui]\nport = 9999\n', encoding="utf-8", newline="\n")
    res2 = init_workspace(tmp_path, force=False)
    assert res2["config_status"] == "exists"

    # Discover upwards from nested child dir
    nested = tmp_path / "a" / "b" / "c"
    nested.mkdir(parents=True)
    found = discover_config(nested)
    assert found == cfg_file.resolve()

    merged, loaded_path = load_config(start_dir=nested)
    assert loaded_path == cfg_file.resolve()
    assert merged["ui"]["port"] == 9999
    assert merged["ui"]["host"] == "127.0.0.1"  # preserved from defaults
    assert merged["context"]["default_budget"] == 4000

    # Force overwrites back to starter
    res3 = init_workspace(tmp_path, force=True)
    assert res3["config_status"] == "overwritten"
    reloaded, _ = load_config(cfg_file)
    assert reloaded["ui"]["port"] == 8765

    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.toml")


# ---------------------------------------------------------------------------
# Unified CLI tests
# ---------------------------------------------------------------------------

def test_cli_version_and_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["--version"]) == 0
    out = capsys.readouterr().out
    assert __version__ in out

    assert cli_main(["list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 15
    assert len(data["tools"]) == 15

    assert cli_main(["list", "--stage", "test", "--json"]) == 0
    data_test = json.loads(capsys.readouterr().out)
    assert data_test["count"] == 4
    assert all(t["stage"] == "test" for t in data_test["tools"])

    assert cli_main(["list"]) == 0
    txt = capsys.readouterr().out
    txt.encode("cp1252")  # Must be Windows CP1252-safe
    assert "flight-recorder" in txt
    assert "decision-distiller" in txt


def test_cli_doctor(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["doctor", "--json", "--strict"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] is True
    assert rep["python"]["ok"] is True
    assert rep["tools_summary"]["ok"] == 15
    assert rep["tools_summary"]["error"] == 0
    assert rep["irontrace_self_check"]["status"] == "ok"
    assert set(rep["optional_extras"]) == {"psutil", "tiktoken", "tree_sitter"}

    assert cli_main(["doctor"]) == 0
    txt = capsys.readouterr().out
    txt.encode("cp1252")
    assert "15/15 ready" in txt


def test_cli_init(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["init", "--dir", str(tmp_path), "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["config_status"] == "created"
    assert (tmp_path / ".irontools").is_dir()
    assert (tmp_path / "irontools.toml").is_file()

    assert cli_main(["init", "--dir", str(tmp_path), "--force"]) == 0
    txt = capsys.readouterr().out
    txt.encode("cp1252")
    assert "overwritten" in txt


def test_cli_demo_and_keep_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    keep = tmp_path / "demo_artifacts"
    assert cli_main(["demo", "--json", "--keep-dir", str(keep)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["kept_dir"] == str(keep.resolve())
    assert data["steps"]["1_flight_recorder"]["all_valid_irontrace"] is True
    assert data["steps"]["1_flight_recorder"]["runs_recorded"] == 4
    assert data["steps"]["2_objective_verifier"]["discrepancy_caught"] is True
    assert data["steps"]["3_skill_compiler"]["compiled"] is True
    assert data["steps"]["3_skill_compiler"]["quality"]["grade"] == "A"
    assert data["steps"]["4_workflow_distiller"]["replaceable_sites"] == 2
    assert data["steps"]["4_workflow_distiller"]["calls_saved"] > 0
    assert data["steps"]["4_workflow_distiller"]["cost_saved_usd"] > 0
    assert data["steps"]["4_workflow_distiller"]["latency_saved_ms"] > 0
    assert (keep / "compiled_skill").is_dir()
    assert (keep / "distilled" / "distilled_workflow.py").is_file()

    # Text demo output should also succeed and be CP1252-safe
    assert cli_main(["demo"]) == 0
    txt = capsys.readouterr().out
    txt.encode("cp1252")
    assert "Flight Recorder" in txt
    assert "Workflow Distiller" in txt


@pytest.mark.parametrize("shell", ["bash", "zsh", "powershell"])
def test_cli_completions(shell: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["completions", shell]) == 0
    script = capsys.readouterr().out
    assert script == generate_completions(shell)
    for cmd in ("list", "doctor", "init", "demo", "verify-run", "optimize-traces", "context-pack", "ui", "mcp"):
        assert cmd in script
    for spec in TOOLS:
        assert spec.name in script


def test_cli_tool_dispatch_hyphen_and_underscore(
    irontools_repo_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = irontools_repo_root / "tools" / "flight-recorder" / "examples" / "runs" / "demo-invoice-failure.jsonl"

    # Hyphenated name
    assert cli_main(["flight-recorder", "validate", str(trace), "--json"]) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1[0]["ok"] is True

    # Underscored name
    assert cli_main(["flight_recorder", "validate", str(trace), "--json"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2[0]["ok"] is True

    # Sub-tool --help must reach the tool, not root irontools argparse
    assert cli_main(["objective-verifier", "--help"]) == 0
    help_text = capsys.readouterr().out
    assert "check-trace" in help_text


def test_cli_subprocess_entrypoint(irontools_repo_root: Path) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(irontools_repo_root / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "irontools", "list", "--stage", "observe", "--json"],
        cwd=str(irontools_repo_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["count"] == 4


# ---------------------------------------------------------------------------
# PEP 639 / PEP 561 packaging & wheel-installed (no repo checkout) safety
# ---------------------------------------------------------------------------

def _can_build_pep639_wheel() -> bool:
    """Return True when ``python -m build --no-isolation`` can build PEP 639 wheels."""
    if importlib.util.find_spec("build") is None:
        return False
    try:
        setuptools_ver = importlib.metadata.version("setuptools")
    except importlib.metadata.PackageNotFoundError:
        return False
    match = re.match(r"(\d+)", setuptools_ver)
    return match is not None and int(match.group(1)) >= 77


def test_pep639_and_pep561_wheel_contents(irontools_repo_root: Path, tmp_path: Path) -> None:
    import shutil
    import zipfile

    py_typed = irontools_repo_root / "src" / "irontools" / "py.typed"
    assert py_typed.is_file()
    license_file = irontools_repo_root / "LICENSE"
    assert license_file.is_file()

    pyproject_text = (irontools_repo_root / "pyproject.toml").read_text(encoding="utf-8")
    parsed = loads_toml(pyproject_text)
    assert parsed["build-system"]["requires"] == ["setuptools>=77"]
    assert parsed["project"]["version"] == __version__
    assert parsed["project"]["license"] == "MIT"
    assert parsed["project"]["license-files"] == ["LICENSE"]
    assert parsed["project"]["dependencies"] == []
    assert parsed["project"]["requires-python"] == ">=3.10"
    assert not any(c.startswith("License ::") for c in parsed["project"]["classifiers"])
    assert parsed["tool"]["setuptools"]["package-data"]["irontools"] == ["py.typed"]

    if not _can_build_pep639_wheel():
        # Pytest-only environments (e.g. the zero-dep CI test job) do not install `build`
        # or `setuptools>=77`; full wheel/sdist builds are verified in `dist-check`.
        return

    # Stage an isolated copy in tmp_path so building never leaves build/ or *.egg-info in the repo
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir()
    for fname in ("pyproject.toml", "LICENSE", "README.md"):
        shutil.copy2(irontools_repo_root / fname, pkg_dir / fname)
    shutil.copytree(
        irontools_repo_root / "src" / "irontools",
        pkg_dir / "src" / "irontools",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )

    out_dir = tmp_path / "dist"
    proc = subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir", str(out_dir)],
        cwd=str(pkg_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    wheels = list(out_dir.glob("irontools-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())
        assert "irontools/py.typed" in names
        assert f"irontools-{__version__}.dist-info/licenses/LICENSE" in names
        metadata = zf.read(f"irontools-{__version__}.dist-info/METADATA").decode("utf-8")
        assert "License-Expression: MIT" in metadata
        assert "License-File: LICENSE" in metadata


def test_wheel_installed_no_repo_root_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import irontools.cli as cli_mod
    import irontools.registry as reg_mod

    monkeypatch.setattr(reg_mod, "find_repo_root", lambda start=None: None)
    monkeypatch.setattr(cli_mod, "find_repo_root", lambda start=None: None)
    monkeypatch.chdir(tmp_path)

    assert reg_mod.ensure_tool_paths() == []
    assert cli_main(["list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 15

    assert cli_main(["init", "--dir", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["config_status"] == "created"

    assert cli_main(["doctor", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["repo_root"] is None
    assert doc["ok"] is True

    assert cli_main(["completions", "bash"]) == 0
    assert "_irontools_completions" in capsys.readouterr().out
