"""Tests for Copy-on-Write (reflink/clonefile), link modes, isolation, pip cache, and venv reuse."""

from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import environment_cloner.clone as clone_mod
from environment_cloner import (
    LINK_MODES,
    Workspace,
    clone_file,
    create_clone,
    disk_usage,
    fork_clone,
    inspect_clone,
    list_clones,
    materialize_tree_stats,
    run_in_clone,
)
from environment_cloner.clone import FICLONE, CloneError, _find_site_packages, create_venv
from environment_cloner.fileset import scan_tree

SRC = Path(__file__).resolve().parents[1] / "src"
PY = sys.executable


def _run_cli(ws: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    argv = [PY, "-m", "environment_cloner", args[0], "--workspace", str(ws), *args[1:]]
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
    if check and proc.returncode != 0:
        raise AssertionError(f"{args} -> {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}")
    return proc


# ========================================================================================
# 1. Link modes & isolation
# ========================================================================================

@pytest.mark.parametrize("mode", ("auto", "copy", "reflink"))
def test_isolated_link_modes_never_mutate_source(project: Path, workspace: Workspace, mode: str):
    original = (project / "README.md").read_text(encoding="utf-8")
    meta = create_clone(project, workspace, name=f"iso-{mode}", link_mode=mode)
    assert meta.link_mode == mode
    assert meta.clone_strategy in ("reflink", "clonefile", "copy")
    assert meta.linked_files == 0
    assert meta.copied_files == meta.file_count

    cloned_readme = workspace.tree_dir(meta.id) / "README.md"
    cloned_readme.write_text("MUTATED IN CLONE\n", encoding="utf-8")
    assert (project / "README.md").read_text(encoding="utf-8") == original


def test_hardlink_mode_records_strategy_and_falls_back_on_error(project: Path, workspace: Workspace, monkeypatch):
    meta = create_clone(project, workspace, name="hl", link_mode="hardlink")
    if meta.linked_files > 0:
        assert meta.clone_strategy == "hardlink"
    else:
        assert meta.clone_strategy == "copy"

    # When os.link fails with EXDEV, falls back cleanly to copy
    def fail_link(src, dst):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(clone_mod.os, "link", fail_link)
    meta2 = create_clone(project, workspace, name="hl-fallback", link_mode="hardlink")
    assert meta2.linked_files == 0
    assert meta2.copied_files == meta2.file_count
    assert meta2.clone_strategy == "copy"


def test_invalid_link_mode_and_conflicting_strategy(project: Path, workspace: Workspace):
    assert set(LINK_MODES) == {"auto", "copy", "hardlink", "reflink"}
    with pytest.raises(CloneError):
        create_clone(project, workspace, link_mode="symlink-magic")
    with pytest.raises(CloneError, match="conflicting"):
        create_clone(project, workspace, link_mode="reflink", strategy="copy")
    with pytest.raises(CloneError):
        clone_file(project / "README.md", workspace.root / "x", link_mode="bogus")


# ========================================================================================
# 2. Mocked Linux FICLONE ioctl success, EXDEV/EOPNOTSUPP fallback & fd cleanup
# ========================================================================================

def test_linux_ficlone_reflink_success_and_fd_cleanup(project: Path, workspace: Workspace, monkeypatch):
    opened_fds: set[int] = set()
    real_open = os.open
    real_close = os.close

    def tracked_open(path, flags, mode=0o777):
        fd = real_open(path, flags, mode)
        opened_fds.add(fd)
        return fd

    def tracked_close(fd):
        opened_fds.discard(fd)
        return real_close(fd)

    calls: list[tuple[int, int, int]] = []

    def fake_ioctl(dst_fd: int, req: int, src_fd: int) -> int:
        assert req == FICLONE
        calls.append((dst_fd, req, src_fd))
        # Simulate kernel FICLONE copying bytes cleanly via the open fds
        os.lseek(src_fd, 0, os.SEEK_SET)
        data = os.read(src_fd, 1024 * 1024)
        os.write(dst_fd, data)
        return 0

    monkeypatch.setattr(clone_mod.sys, "platform", "linux")
    monkeypatch.setattr(clone_mod, "fcntl", SimpleNamespace(ioctl=fake_ioctl))
    monkeypatch.setattr(clone_mod.os, "open", tracked_open)
    monkeypatch.setattr(clone_mod.os, "close", tracked_close)

    meta = create_clone(project, workspace, name="linux-cow", link_mode="auto")
    assert meta.clone_strategy == "reflink"
    assert meta.reflinked_files == meta.file_count
    assert meta.copied_files == meta.file_count
    assert meta.linked_files == 0
    assert len(calls) == meta.file_count
    assert opened_fds == set()  # zero leaked fds!

    # Cloned bytes match & remain isolated from source
    assert (workspace.tree_dir(meta.id) / "data" / "blob.bin").read_bytes() == bytes(range(256))
    (workspace.tree_dir(meta.id) / "README.md").write_text("edited\n", encoding="utf-8")
    assert (project / "README.md").read_text(encoding="utf-8") == "# demo\n"

    # Persisted in meta.json & inspect_clone
    loaded = workspace.load_meta(meta.id)
    assert loaded.clone_strategy == "reflink" and loaded.reflinked_files == meta.file_count
    info = inspect_clone(workspace, meta.id)
    assert info["clone_strategy"] == "reflink"


@pytest.mark.parametrize("err_no", [errno.EXDEV, getattr(errno, "EOPNOTSUPP", errno.EINVAL)])
def test_linux_ficlone_error_fallback_closes_all_fds(project: Path, workspace: Workspace, monkeypatch, err_no: int):
    opened_fds: set[int] = set()
    real_open = os.open
    real_close = os.close

    def tracked_open(path, flags, mode=0o777):
        fd = real_open(path, flags, mode)
        opened_fds.add(fd)
        return fd

    def tracked_close(fd):
        opened_fds.discard(fd)
        return real_close(fd)

    def fail_ioctl(dst_fd: int, req: int, src_fd: int) -> int:
        raise OSError(err_no, "reflink unsupported")

    monkeypatch.setattr(clone_mod.sys, "platform", "linux")
    monkeypatch.setattr(clone_mod, "fcntl", SimpleNamespace(ioctl=fail_ioctl))
    monkeypatch.setattr(clone_mod.os, "open", tracked_open)
    monkeypatch.setattr(clone_mod.os, "close", tracked_close)

    meta = create_clone(project, workspace, name="linux-fb", link_mode="reflink")
    assert meta.clone_strategy == "copy"
    assert meta.reflinked_files == 0
    assert meta.copied_files == meta.file_count
    assert opened_fds == set()  # EVERY fd closed in try/finally on error path!
    assert (workspace.tree_dir(meta.id) / "README.md").read_text(encoding="utf-8") == "# demo\n"


def test_linux_ficlone_dst_open_failure_still_closes_src_fd(tmp_path: Path, monkeypatch):
    src = tmp_path / "src.txt"
    src.write_text("hello", encoding="utf-8")
    dst = tmp_path / "dst.txt"

    opened_fds: set[int] = set()
    real_open = os.open
    real_close = os.close
    open_calls = 0

    def tracked_open(path, flags, mode=0o777):
        nonlocal open_calls
        open_calls += 1
        if open_calls == 2:
            raise OSError(errno.EACCES, "cannot open dst")
        fd = real_open(path, flags, mode)
        opened_fds.add(fd)
        return fd

    def tracked_close(fd):
        opened_fds.discard(fd)
        return real_close(fd)

    monkeypatch.setattr(clone_mod.sys, "platform", "linux")
    monkeypatch.setattr(clone_mod, "fcntl", SimpleNamespace(ioctl=lambda *a: 0))
    monkeypatch.setattr(clone_mod.os, "open", tracked_open)
    monkeypatch.setattr(clone_mod.os, "close", tracked_close)

    assert clone_mod._reflink_linux(src, dst) is False
    assert opened_fds == set()


# ========================================================================================
# 3. Mocked macOS clonefile success & fallback + Windows fallback
# ========================================================================================

def test_macos_clonefile_success_and_fallback(project: Path, workspace: Workspace, monkeypatch):
    clone_calls: list[tuple[bytes, bytes, int]] = []

    def fake_clonefile_ok(src_b: bytes, dst_b: bytes, flags: int) -> int:
        clone_calls.append((src_b, dst_b, flags))
        shutil.copy2(os.fsdecode(src_b), os.fsdecode(dst_b))
        return 0

    monkeypatch.setattr(clone_mod.sys, "platform", "darwin")
    monkeypatch.setattr(clone_mod, "_load_macos_clonefile", lambda: fake_clonefile_ok)

    meta = create_clone(project, workspace, name="mac-cow", link_mode="auto")
    assert meta.clone_strategy == "clonefile"
    assert meta.reflinked_files == meta.file_count
    assert len(clone_calls) == meta.file_count
    assert all(flags == 0 for _, _, flags in clone_calls)

    # Error path (clonefile returns -1) -> clean fallback to copy
    monkeypatch.setattr(clone_mod, "_load_macos_clonefile", lambda: (lambda s, d, f: -1))
    meta_fb = create_clone(project, workspace, name="mac-fb", link_mode="reflink")
    assert meta_fb.clone_strategy == "copy"
    assert meta_fb.reflinked_files == 0
    assert (workspace.tree_dir(meta_fb.id) / "README.md").read_text(encoding="utf-8") == "# demo\n"


def test_windows_auto_and_reflink_fallback_to_copy(project: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(clone_mod.sys, "platform", "win32")
    entries = scan_tree(project)
    st_auto = materialize_tree_stats(project, tmp_path / "d-auto", entries, link_mode="auto")
    assert st_auto.clone_strategy == "copy" and st_auto.reflinked == 0 and st_auto.copied == len(entries)
    st_ref = materialize_tree_stats(project, tmp_path / "d-ref", entries, link_mode="reflink")
    assert st_ref.clone_strategy == "copy" and st_ref.reflinked == 0 and st_ref.copied == len(entries)


# ========================================================================================
# 4. Shared PIP_CACHE_DIR & Read-Only Base Venv Reuse
# ========================================================================================

def test_shared_pip_cache_and_isolation(project: Path, workspace: Workspace):
    c1 = create_clone(project, workspace, name="c1", share_pip_cache=True)
    c2 = create_clone(project, workspace, name="c2", share_pip_cache=True)
    c3 = create_clone(project, workspace, name="c3", share_pip_cache=False)

    assert c1.share_pip_cache is True
    assert c1.pip_cache_dir == str(workspace.pip_cache_dir)
    assert c2.pip_cache_dir == c1.pip_cache_dir
    assert workspace.pip_cache_dir.is_dir()
    assert c3.share_pip_cache is False and c3.pip_cache_dir is None

    # run_in_clone injects shared PIP_CACHE_DIR when share_pip_cache=True
    r1 = run_in_clone(workspace, c1.id, [PY, "-c", "import os; print(os.environ.get('PIP_CACHE_DIR', ''))"])
    assert r1.ok and r1.stdout_tail.strip() == str(workspace.pip_cache_dir)

    # Explicit env override still wins
    r_ov = run_in_clone(
        workspace,
        c1.id,
        [PY, "-c", "import os; print(os.environ.get('PIP_CACHE_DIR', ''))"],
        env={"PIP_CACHE_DIR": "/custom/pip"},
    )
    assert r_ov.ok and r_ov.stdout_tail.strip() == "/custom/pip"

    # share_pip_cache=False does NOT inject workspace pip cache
    r3 = run_in_clone(
        workspace,
        c3.id,
        [PY, "-c", "import os; print(os.environ.get('PIP_CACHE_DIR', ''))"],
        inherit_env=False,
    )
    assert r3.ok and r3.stdout_tail.strip() == ""

    # Mutating c1 never affects c2 or source even while sharing pip cache
    (workspace.tree_dir(c1.id) / "README.md").write_text("c1-only\n", encoding="utf-8")
    assert (workspace.tree_dir(c2.id) / "README.md").read_text(encoding="utf-8") == "# demo\n"
    assert (project / "README.md").read_text(encoding="utf-8") == "# demo\n"

    # disk_usage reports pip_cache_bytes
    (workspace.pip_cache_dir / "wheel.bin").write_bytes(b"0123456789")
    du = disk_usage(workspace)
    assert du["pip_cache_bytes"] == 10
    assert du["total_bytes"] == du["clones_bytes"] + du["store_bytes"] + du["pip_cache_bytes"]


def test_readonly_base_venv_reuse_via_pth(project: Path, workspace: Workspace, tmp_path: Path):
    base_venv = tmp_path / "base-venv"
    create_venv(base_venv, with_pip=False)
    base_sp = _find_site_packages(base_venv)
    assert base_sp is not None
    (base_sp / "shared_demo_pkg.py").write_text("VALUE = 'from-base-venv'\n", encoding="utf-8")

    meta = create_clone(project, workspace, name="reuse", reuse_venv=base_venv, venv_with_pip=False)
    assert meta.venv is not None
    assert meta.base_venv == str(base_venv.resolve())

    # Clone can import packages from base_venv immediately
    rec = run_in_clone(workspace, meta.id, ["python", "-c", "import shared_demo_pkg; print(shared_demo_pkg.VALUE)"])
    assert rec.ok and rec.stdout_tail.strip() == "from-base-venv"

    # Writing a package into the clone's venv NEVER mutates base_venv
    clone_sp = _find_site_packages(Path(meta.venv))
    assert clone_sp is not None and clone_sp != base_sp
    (clone_sp / "clone_only_pkg.py").write_text("OK = True\n", encoding="utf-8")
    assert not (base_sp / "clone_only_pkg.py").exists()

    # Fork inherits base_venv link safely too
    forked = fork_clone(workspace, meta.id, n=1)[0]
    assert forked.base_venv == meta.base_venv

    # Invalid base venv raises CloneError cleanly
    with pytest.raises(CloneError, match="base venv"):
        create_clone(project, workspace, name="bad-reuse", reuse_venv=tmp_path / "missing-venv", venv_with_pip=False)


# ========================================================================================
# 5. CLI tests for --link-mode, --no-pip-cache, and clone_strategy metadata
# ========================================================================================

def test_cli_link_mode_and_no_pip_cache(project: Path, tmp_path: Path):
    ws = tmp_path / "cli-ws"
    for mode in ("auto", "copy", "reflink", "hardlink"):
        proc = _run_cli(ws, "clone", str(project), "--name", f"m-{mode}", "--link-mode", mode, "--json")
        doc = json.loads(proc.stdout)
        assert doc["link_mode"] == mode
        assert doc["clone_strategy"] in ("reflink", "clonefile", "hardlink", "copy")
        assert doc["share_pip_cache"] is True

    proc_np = _run_cli(ws, "clone", str(project), "--name", "nopip", "--no-pip-cache", "--json")
    doc_np = json.loads(proc_np.stdout)
    assert doc_np["share_pip_cache"] is False and doc_np["pip_cache_dir"] is None

    # Conflicting --link-mode and --strategy returns exit 2 cleanly
    bad = _run_cli(ws, "clone", str(project), "--link-mode", "copy", "--strategy", "hardlink", check=False)
    assert bad.returncode == 2 and "conflicting" in bad.stderr

    # list & inspect expose clone_strategy
    rows = json.loads(_run_cli(ws, "list", "--json").stdout)
    assert all("clone_strategy" in r for r in rows)
    insp = _run_cli(ws, "inspect", "m-auto").stdout
    assert "strategy auto (" in insp

    # du text output includes (pip cache) when pip-cache is non-empty
    (ws / "pip-cache" / "cached.whl").write_bytes(b"x" * 2048)
    du_out = _run_cli(ws, "du").stdout
    assert "(pip cache)" in du_out


def test_fork_clone_partial_reflink_count_is_exact(project: Path, workspace: Workspace, monkeypatch):
    parent = create_clone(project, workspace, name="parent", link_mode="copy")
    assert parent.file_count == 8

    n_calls = 0

    def partial_ioctl(dst_fd: int, req: int, src_fd: int) -> int:
        nonlocal n_calls
        n_calls += 1
        if n_calls <= 3:
            os.lseek(src_fd, 0, os.SEEK_SET)
            os.write(dst_fd, os.read(src_fd, 1024 * 1024))
            return 0
        raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(clone_mod.sys, "platform", "linux")
    monkeypatch.setattr(clone_mod, "fcntl", SimpleNamespace(ioctl=partial_ioctl))

    forked = fork_clone(workspace, parent.id, n=1)[0]
    assert forked.clone_strategy == "reflink"
    assert forked.reflinked_files == 3
    assert forked.copied_files == parent.file_count
