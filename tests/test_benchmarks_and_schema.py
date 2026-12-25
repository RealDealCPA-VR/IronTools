"""Validation tests for IronTrace JSON Schema, GitHub Actions/Workflows, docs links, and scale benchmarks."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "docs" / "irontrace.v1.schema.json"
BENCHMARK_SCRIPT = ROOT / "benchmarks" / "run_benchmarks.py"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
VERIFY_ACTION = ROOT / ".github" / "actions" / "verify" / "action.yml"


def _load_yaml_if_available(text: str) -> Any | None:
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError:
        return None
    return yaml.safe_load(text)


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
# 2. GitHub workflows & reusable composite action structural + security checks
# ---------------------------------------------------------------------------
def _assert_clean_yaml_file(path: Path) -> str:
    raw = path.read_bytes()
    assert b"\r\n" not in raw, f"{path} contains CRLF line endings"
    text = raw.decode("utf-8")
    for lineno, line in enumerate(text.splitlines(), start=1):
        assert not line.startswith("\t"), f"{path}:{lineno} uses tab indentation"
    parsed = _load_yaml_if_available(text)
    if parsed is not None:
        assert isinstance(parsed, dict), f"{path} did not parse as a YAML mapping"
    return text


def test_ci_workflow_valid() -> None:
    text = _assert_clean_yaml_file(CI_WORKFLOW)
    assert "permissions:" in text and "contents: read" in text
    assert "python scripts/test_all.py" in text
    assert "pytest tools tests" in text
    assert 'Path("pyproject.toml").is_file()' in text
    assert "irontools" in text
    assert "docs/irontrace.v1.schema.json" in text
    assert ".github/actions/verify/action.yml" in text
    assert ".github/workflows/release.yml" in text
    assert "benchmarks/run_benchmarks.py" in text

    parsed = _load_yaml_if_available(text)
    if parsed is not None:
        assert {"test", "packaging", "repo-checks"} <= set(parsed["jobs"])


def test_release_workflow_valid() -> None:
    text = _assert_clean_yaml_file(RELEASE_WORKFLOW)
    assert '"v*"' in text or "'v*'" in text or "- v*" in text
    assert "workflow_dispatch:" in text
    assert "dry_run:" in text
    assert "default: true" in text
    assert "id-token: write" in text
    assert "python -m build" in text or '"-m", "build"' in text
    assert "twine check" in text
    assert "pypa/gh-action-pypi-publish@release/v1" in text
    # Security: never interpolate ${{ inputs.* }} inside a run: shell body
    assert not re.search(r"run:\s*\|[\s\S]*?\$\{\{\s*inputs\.", text)

    parsed = _load_yaml_if_available(text)
    if parsed is not None:
        assert {"build", "publish"} <= set(parsed["jobs"])
        assert parsed["jobs"]["publish"]["permissions"]["id-token"] == "write"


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
        for step in parsed["runs"]["steps"]:
            run_body = step.get("run", "")
            assert "${{ inputs." not in run_body, f"unsafe inputs interpolation inside run: {step.get('name')}"
            assert "${{ github." not in run_body, f"unsafe github.* interpolation inside run: {step.get('name')}"
    else:
        for block in re.findall(r"run:\s*\|\n((?:[ \t]+.*\n?)*)", text):
            assert "${{ inputs." not in block
            assert "${{ github." not in block


# ---------------------------------------------------------------------------
# 3. Reproducible scale benchmarks CLI test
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
# 4. Docs links & README SVG integrity
# ---------------------------------------------------------------------------
def test_docs_local_links_and_readme_svgs() -> None:
    md_files = [
        ROOT / "README.md",
        ROOT / "CONVENTIONS.md",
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
