"""Validation gate, library publishing and semantic versioning."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from skill_compiler import compile_traces
from skill_compiler.codegen import read_program
from skill_compiler.gate import parse_summary, run_tests
from skill_compiler.library import Library, bump, diff_programs


@pytest.fixture
def backup_pkg(examples_dir: Path, tmp_path: Path) -> Path:
    return compile_traces([examples_dir / "traces" / "backup"]).write(tmp_path / "build")


def test_gate_passes_generated_tests(backup_pkg: Path) -> None:
    res = run_tests(backup_pkg, timeout=120)
    assert res.ok, res.output
    assert res.passed >= 5 and res.failed == 0
    assert not list(backup_pkg.rglob("__pycache__")), "the gate must run in a copy"


def test_gate_dry_run_and_bad_package(backup_pkg: Path, tmp_path: Path) -> None:
    dry = run_tests(backup_pkg, dry_run=True)
    assert dry.dry_run and not dry.ok and dry.command[1:3] == ["-m", "pytest"]
    assert not run_tests(tmp_path).ok


def test_gate_catches_broken_skill(backup_pkg: Path, tmp_path: Path) -> None:
    code = (backup_pkg / "skill.py").read_text(encoding="utf-8")
    (backup_pkg / "skill.py").write_text(code.replace("'checksum', content=s1", "'checksum', content=s1 + 'x'"),
                                         encoding="utf-8")
    res = run_tests(backup_pkg)
    assert not res.ok and res.failed >= 1
    pub = Library(tmp_path / "lib").publish(backup_pkg)
    assert pub.status == "rejected" and "did not pass" in pub.reason
    assert not (tmp_path / "lib" / "index.json").exists()


def test_parse_summary() -> None:
    assert parse_summary("....\n3 passed, 1 skipped in 0.1s") == {"passed": 3, "failed": 0, "errors": 0, "skipped": 1}
    assert parse_summary("1 failed, 2 passed, 1 error in 2s")["errors"] == 1
    assert parse_summary("AssertionError: expected 1 passed\n1 failed in 0.12s") == {
        "passed": 0, "failed": 1, "errors": 0, "skipped": 0
    }


def test_gate_dry_run_points_to_existing_package(backup_pkg: Path) -> None:
    dry = run_tests(backup_pkg, dry_run=True)
    assert dry.dry_run
    assert Path(dry.command[-1]).exists()


def test_diff_programs_detects_loop_over_condition_and_bool_int() -> None:
    from skill_compiler.program import LoopSpec, Program, StepSpec

    p1 = Program("x", "d", "g", [], [LoopSpec("L1", {"ref": "s1"}, [StepSpec("s2", "t", {"k": {"const": True}})])])
    p2 = Program("x", "d", "g", [], [LoopSpec("L1", {"ref": "s9"}, [StepSpec("s2", "t", {"k": {"const": True}})])])
    level, changes = diff_programs(p1, p2)
    assert level == "patch" and any("loop over" in c for c in changes)

    p3 = Program("x", "d", "g", [], [LoopSpec("L1", {"ref": "s1"}, [StepSpec("s2", "t", {"k": {"const": 1}})])])
    level, changes = diff_programs(p1, p3)
    assert level == "patch" and any("t.k" in c for c in changes)

    c1 = Program("x", "d", "g", [], [StepSpec("s1", "t", {}, optional=True, condition={"ref": "params.a"})])
    c2 = Program("x", "d", "g", [], [StepSpec("s1", "t", {}, optional=True, condition={"ref": "params.b"})])
    level, changes = diff_programs(c1, c2)
    assert level == "patch" and any("condition" in c for c in changes)


def test_library_publish_rejects_unsafe_name(backup_pkg: Path, tmp_path: Path) -> None:
    spec_path = backup_pkg / "skill.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["name"] = "../../escape"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ValueError):
        Library(tmp_path / "lib").publish(backup_pkg, run_gate=False)


def test_gate_timeout_decodes_bytes_and_skill_md_escapes_pipes(backup_pkg: Path) -> None:
    from skill_compiler.codegen import render_skill_md
    from skill_compiler.gate import _decode_stream

    assert _decode_stream(b"hello \xff world") == "hello \ufffd world"
    assert _decode_stream(None) == ""
    prog = read_program(backup_pkg)
    prog.parameters[0].schema["description"] = "a | b\nc"
    md = render_skill_md(prog)
    assert r"a \| b c" in md


def test_bump() -> None:
    assert bump("1.2.3", "major") == "2.0.0"
    assert bump("1.2.3", "minor") == "1.3.0"
    assert bump("1.2.3", "patch") == "1.2.4"


def test_publish_versions_and_changes(examples_dir: Path, tmp_path: Path) -> None:
    traces = examples_dir / "traces" / "backup"
    lib = Library(tmp_path / "lib")
    one = compile_traces([traces / "backup-app-notify.jsonl"]).write(tmp_path / "v1")
    r1 = lib.publish(one)
    assert r1.status == "published" and r1.version == "1.0.0"
    again = lib.publish(one)
    assert again.status == "unchanged" and again.version == "1.0.0"
    forced = lib.publish(one, force=True)
    assert forced.status == "published" and forced.version == "1.0.1"

    allp = compile_traces([traces]).write(tmp_path / "v2")
    r2 = lib.publish(allp)
    assert r2.status == "published" and r2.version == "1.1.0" and r2.bump == "minor"
    assert any("channel is now optional" in c for c in r2.changes)
    assert any("new source traces" in c for c in r2.changes)

    entries = lib.entries()
    assert entries[0]["name"] == "back-up-configuration-file-notify-team"
    assert entries[0]["versions"] == ["1.0.0", "1.0.1", "1.1.0"] and entries[0]["latest"] == "1.1.0"
    published = lib.path_of(entries[0]["name"])
    assert json.loads((published / "skill.json").read_text(encoding="utf-8"))["version"] == "1.1.0"
    assert "VERSION = '1.1.0'" in (published / "skill.py").read_text(encoding="utf-8")
    assert "version: 1.1.0" in (published / "SKILL.md").read_text(encoding="utf-8")
    with pytest.raises(KeyError):
        lib.path_of("nope")
    with pytest.raises(KeyError):
        lib.path_of(entries[0]["name"], "9.9.9")


def test_diff_programs_major_changes(examples_dir: Path, tmp_path: Path) -> None:
    pkg = compile_traces([examples_dir / "traces" / "backup"]).write(tmp_path)
    old = read_program(pkg)
    new = read_program(pkg)
    assert diff_programs(old, new) == (None, [])
    new.parameters = [p for p in new.parameters if p.name != "channel"]
    level, changes = diff_programs(old, new)
    assert level == "major" and "parameter removed: channel" in changes
    new2 = read_program(pkg)
    new2.returns = {"object": {"backup": new2.returns["object"]["backup"]}}
    assert diff_programs(old, new2)[0] == "major"
    new3 = read_program(pkg)
    new3.steps[1].args["content"] = {"const": "x"}
    level, changes = diff_programs(old, new3)
    assert level == "patch" and any("checksum.content" in c for c in changes)


def test_example_library_is_consistent(examples_dir: Path) -> None:
    lib = Library(examples_dir / "library")
    entries = lib.entries()
    assert {e["name"] for e in entries} == {"total-invoices-directory-write-report",
                                            "back-up-configuration-file-notify-team",
                                            "label-open-issues-by-type-post"}
    pkg = lib.path_of("label-open-issues-by-type-post")
    assert run_tests(pkg).ok


def test_example_traces_are_reproducible(examples_dir: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("sc_make_traces", examples_dir / "make_traces.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    expected = mod.backup_run("backup-db-quiet", {"src": "/etc/db/postgres.conf", "dest_dir": "/backups/2026-12-02"},
                              1766700100.0)
    assert (examples_dir / "traces" / "backup" / "backup-db-quiet.jsonl").read_text(encoding="utf-8") == expected
    expected = mod.triage_run("triage-cli", "acme/cli", 1766800200.0)
    assert (examples_dir / "traces" / "triage" / "triage-cli.jsonl").read_text(encoding="utf-8") == expected
