"""End-to-end tests: drive the real CLI through ``python -m environment_cloner``."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def cli(tmp_path):
    ws = tmp_path / "ws"

    def run(*args: str, check: bool = True, json_out: bool = False):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONIOENCODING"] = "utf-8"
        argv = [sys.executable, "-m", "environment_cloner", args[0], "--workspace", str(ws), *args[1:]]
        if json_out:
            argv.insert(4, "--json")
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        if check and proc.returncode != 0:
            raise AssertionError(f"{args} -> {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}")
        if json_out and proc.stdout.strip():
            return proc, json.loads(proc.stdout)
        return proc

    run.ws = ws
    return run


def test_version_and_help(cli):
    env = dict(os.environ, PYTHONPATH=str(SRC))
    out = subprocess.run([sys.executable, "-m", "environment_cloner", "--version"], capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "0.1.0" in out.stdout
    out = subprocess.run([sys.executable, "-m", "environment_cloner", "--help"], capture_output=True, text=True, env=env)
    for cmd in ("capture", "drift", "clone", "fork", "run", "checkpoint", "restore", "diff", "patch", "apply", "list", "inspect", "destroy", "gc", "dockerfile"):
        assert cmd in out.stdout


def test_full_workflow(cli, project, tmp_path):
    _, meta = cli("clone", str(project), "--name", "exp", "--ttl", "1h", "--label", "task=t1", json_out=True)
    cid = meta["id"]
    assert meta["file_count"] == 8 and Path(meta["tree"]).is_dir()

    proc = cli("run", cid, "--env", "GREETING=hi", "--", sys.executable, "-c",
               "import os,pathlib; p=pathlib.Path('src/pkg/core.py'); p.write_text(p.read_text()+'\\n\\ndef mul(a, b):\\n    return a * b\\n'); print(os.environ['GREETING'])")
    assert "hi" in proc.stdout and "[run-0001] exit 0" in proc.stderr
    proc = cli("run", cid, "--", sys.executable, "-c", "import sys; sys.exit(4)", check=False)
    assert proc.returncode == 4
    _, runs = cli("runs", cid, json_out=True)
    assert [r["exit_code"] for r in runs] == [0, 4]

    _, cp = cli("checkpoint", cid, "-m", "added mul", json_out=True)
    assert cp["id"] == "cp-0001"
    assert "cp-0001" in cli("checkpoints", cid).stdout

    proc = cli("diff", cid)
    assert "+def mul(a, b):" in proc.stdout and "1 file(s) changed" in proc.stderr
    assert "M src/pkg/core.py" in cli("diff", cid, "--stat").stdout

    patch_file = tmp_path / "change.patch"
    cli("patch", cid, "-o", str(patch_file))
    assert "+def mul" in patch_file.read_text()
    json_patch = tmp_path / "change.json"
    cli("patch", cid, "--format", "json", "-o", str(json_patch))
    assert json.loads(json_patch.read_text())["changes"][0]["path"] == "src/pkg/core.py"

    # apply back to the source: dry run first, then for real, then undo
    proc = cli("apply", cid)
    assert "[dry-run] would apply 1 change(s)" in proc.stdout
    assert "def mul" not in (project / "src" / "pkg" / "core.py").read_text()
    proc, res = cli("apply", cid, "--yes", json_out=True)
    assert res["ok"] and res["applied"] == ["src/pkg/core.py"]
    assert "def mul" in (project / "src" / "pkg" / "core.py").read_text()
    cli("apply", res["undo_patch"], "--to", str(project), "--yes")
    assert "def mul" not in (project / "src" / "pkg" / "core.py").read_text()

    # a unified patch file can be applied to any directory
    other = tmp_path / "other"
    (other / "src" / "pkg").mkdir(parents=True)
    (other / "src" / "pkg" / "core.py").write_text((project / "src" / "pkg" / "core.py").read_text())
    cli("apply", str(patch_file), "--to", str(other), "--yes")
    assert "def mul" in (other / "src" / "pkg" / "core.py").read_text()

    # conflicts block the apply
    (project / "src" / "pkg" / "core.py").write_text("# rewritten upstream\n")
    proc = cli("apply", cid, check=False)
    assert proc.returncode == 1 and "CONFLICT src/pkg/core.py" in proc.stdout

    cli("restore", cid, "base")
    assert cli("diff", cid, "--stat").stdout.startswith(" 0 file(s)")

    _, forks = cli("fork", cid, "-n", "2", json_out=True)
    assert len(forks) == 2 and all(f["parent"] == cid for f in forks)
    _, rows = cli("list", json_out=True)
    assert len(rows) == 3
    _, rows = cli("list", "--label", "task=t1", json_out=True)
    assert len(rows) == 3  # labels are inherited by forks
    assert "exp" in cli("inspect", cid).stdout
    _, du = cli("du", json_out=True)
    assert len(du["clones"]) == 3
    cli("destroy", forks[0]["id"], forks[1]["id"])
    _, rows = cli("list", json_out=True)
    assert [r["id"] for r in rows] == [cid]
    _, rep = cli("gc", "--dry-run", json_out=True)
    assert rep["expired"] == []


def test_errors(cli, project):
    proc = cli("inspect", "nope", check=False)
    assert proc.returncode == 2 and "error:" in proc.stderr
    proc = cli("clone", str(project), "--ttl", "whenever", check=False)
    assert proc.returncode == 2
    _, meta = cli("clone", str(project), json_out=True)
    proc = cli("run", meta["id"], check=False)
    assert proc.returncode == 2
    proc = cli("run", meta["id"], "--", "no-such-binary-xyz", check=False)
    assert proc.returncode == 127
    proc = cli("run", meta["id"], "--timeout", "0.5", "--", sys.executable, "-c", "import time; time.sleep(20)", check=False)
    assert proc.returncode == 124
    proc = cli("restore", meta["id"], "cp-9999", check=False)
    assert proc.returncode == 2


def test_capture_drift_dockerfile(cli, project, tmp_path):
    m1 = tmp_path / "m1.json"
    cli("capture", str(project), "-o", str(m1))
    doc = json.loads(m1.read_text())
    assert doc["totals"]["files"] == 8
    (project / "README.md").write_text("changed\n")
    m2 = tmp_path / "m2.json"
    cli("capture", str(project), "-o", str(m2))
    proc = cli("drift", str(m1), str(m2))
    assert "~ file README.md" in proc.stdout
    assert cli("drift", str(m1), str(m2), "--fail", check=False).returncode == 1
    assert cli("drift", str(m1), str(m1), "--fail").returncode == 0
    out = tmp_path / "docker"
    cli("dockerfile", str(m1), "-o", str(out), "--devcontainer")
    assert "pip install -r requirements.txt" in (out / "Dockerfile").read_text()
    assert (out / ".devcontainer" / "devcontainer.json").is_file()
    proc = cli("dockerfile", str(project), "-o", str(tmp_path / "d2"), "--print")
    assert proc.stdout.startswith("# syntax") or "FROM python:" in proc.stdout


def test_check_ignore(cli, project):
    proc = cli("check-ignore", str(project), "build/out.bin", "app.log", check=False)
    assert proc.returncode == 0 and proc.stdout.count("IGNORED") == 2
    proc = cli("check-ignore", str(project), "keep.log", check=False)
    assert proc.returncode == 1 and "kept" in proc.stdout


def test_example_manifests_drift(cli):
    a, b = EXAMPLES / "manifests" / "laptop.json", EXAMPLES / "manifests" / "ci.json"
    _, rep = cli("drift", str(a), str(b), json_out=True)
    assert not rep["identical"]
    assert rep["python"]["version"] == {"from": "3.12.4", "to": "3.11.9"}
    assert "rich" in rep["packages"]["added"] or "rich" in rep["packages"]["removed"]


def test_example_manifests_are_up_to_date(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("ec_make_manifests", EXAMPLES / "manifests" / "make_manifests.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert json.loads((EXAMPLES / "manifests" / "laptop.json").read_text()) == json.loads(json.dumps(mod.LAPTOP))
    assert json.loads((EXAMPLES / "manifests" / "ci.json").read_text()) == json.loads(json.dumps(mod.CI))


def test_walkthrough_example_runs():
    proc = subprocess.run([sys.executable, str(EXAMPLES / "walkthrough.py")], capture_output=True, text=True, encoding="utf-8", timeout=120,
                          env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"))
    assert proc.returncode == 0, proc.stderr
    assert "+    def total(self) -> int:" in proc.stdout
    assert "would_apply=['inventory/stock.py'] conflicts=[]" in proc.stdout
    assert "def total" not in (EXAMPLES / "sample-project" / "inventory" / "stock.py").read_text()


def test_cli_patch_json_bad_kv_and_unique_undo(cli, project):
    # malformed KEY=VALUE exits with code 2 (not 1)
    bad = cli("clone", str(project), "--label", "noequals", check=False)
    assert bad.returncode == 2 and "KEY=VALUE" in bad.stderr
    _, meta = cli("clone", str(project), "--name", "pjson", json_out=True)
    cid = meta["id"]
    (Path(meta["tree"]) / "README.md").write_text("v2\n", encoding="utf-8")
    # `patch --json` outputs JSON patch even without `--format json`
    _, jpatch = cli("patch", cid, json_out=True)
    assert jpatch["schema"] == "irontools.environment-cloner/patch"
    # two rapid applies produce distinct undo patch paths
    _, r1 = cli("apply", cid, "--yes", json_out=True)
    (Path(meta["tree"]) / "README.md").write_text("v3\n", encoding="utf-8")
    _, r2 = cli("apply", cid, "--against", "source", "--yes", json_out=True)
    assert r1["undo_patch"] != r2["undo_patch"]
    assert Path(r1["undo_patch"]).is_file() and Path(r2["undo_patch"]).is_file()
