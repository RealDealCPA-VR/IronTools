"""End-to-end CLI tests: ``python -m skill_compiler`` in a subprocess."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, "-m", "skill_compiler", *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=ROOT, env=env, timeout=180)


def test_compile_publish_list_show_diff(examples_dir: Path, tmp_path: Path) -> None:
    out, lib = tmp_path / "skills", tmp_path / "lib"
    single = cli("compile", str(examples_dir / "traces" / "triage" / "triage-web.jsonl"), "-o", str(out / "a"),
                 "--publish", str(lib))
    assert single.returncode == 0, single.stdout + single.stderr
    assert "publish: published 1.0.0" in single.stdout
    proc = cli("compile", str(examples_dir / "traces" / "triage"), "-o", str(out / "b"), "--json")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] and data["name"] == "label-open-issues-by-type-post"
    assert "triage-web-failed" in data["rejected"]
    pkg = Path(data["package"])
    assert (pkg / "skill.py").exists() and (pkg / "SKILL.md").exists()

    test = cli("test", str(pkg))
    assert test.returncode == 0 and "PASS" in test.stdout
    assert "pytest" in cli("test", str(pkg), "--dry-run").stdout

    pub = cli("publish", str(pkg), "--library", str(lib), "--json")
    assert pub.returncode == 0, pub.stdout
    pubd = json.loads(pub.stdout)
    assert pubd["status"] == "published" and pubd["version"] == "1.0.1" and pubd["bump"] == "patch"

    listing = cli("list", "--library", str(lib), "--json")
    assert json.loads(listing.stdout)[0]["versions"] == ["1.0.0", "1.0.1"]
    show = cli("show", "label-open-issues-by-type-post@1.0.0", "--library", str(lib))
    assert show.returncode == 0 and "for item in s1" in show.stdout
    md = cli("show", str(pkg), "--markdown")
    assert md.stdout.startswith("---")
    diff = cli("diff", "label-open-issues-by-type-post@1.0.0", "label-open-issues-by-type-post@1.0.1",
               "--library", str(lib), "--json")
    assert json.loads(diff.stdout)["bump"] == "patch"


def test_compile_rejection_exit_code(examples_dir: Path, tmp_path: Path) -> None:
    proc = cli("compile", str(examples_dir / "traces" / "invoice" / "demo-invoice-failure.jsonl"), "-o", str(tmp_path))
    assert proc.returncode == 1 and "REJECTED" in proc.stdout
    assert not any(tmp_path.iterdir())


def test_errors(examples_dir: Path, tmp_path: Path) -> None:
    assert cli("show", str(tmp_path)).returncode == 2
    assert cli("show", "nope", "--library", str(tmp_path)).returncode == 2
    assert cli("test", str(tmp_path)).returncode == 1
    bad_name = cli("compile", str(examples_dir / "traces" / "backup" / "backup-app-notify.jsonl"),
                   "--name", "../../escape", "-o", str(tmp_path))
    assert bad_name.returncode == 2 and "invalid skill name" in bad_name.stderr
