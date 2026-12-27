from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from environment_cloner import (
    apply_patch,
    create_checkpoint,
    create_clone,
    destroy_clone,
    diff_clone,
    disk_usage,
    fork_clone,
    gc,
    inspect_clone,
    list_checkpoints,
    list_clones,
    list_runs,
    make_patch,
    restore_checkpoint,
    run_in_clone,
)
from environment_cloner.checkpoint import CheckpointError
from environment_cloner.clone import CloneError, materialize_tree
from environment_cloner.diffing import PatchError, diff_indexes, is_binary, unified_text
from environment_cloner.fileset import FileEntry, scan_tree
from environment_cloner.locking import FileLock, LockTimeout
from environment_cloner.runner import RunError, read_run_output
from environment_cloner.store import BlobNotFound, BlobStore
from environment_cloner.workspace import CloneMeta, CloneNotFound, Workspace, parse_ttl

PY = sys.executable


def tree_files(ws: Workspace, cid: str) -> list[str]:
    root = ws.tree_dir(cid)
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ----------------------------------------------------------------------------- basics


@pytest.mark.parametrize(
    "value,expected",
    [("90", 90), ("30m", 1800), ("2h", 7200), ("1.5d", 129600), ("1w", 604800), (None, None), ("never", None), (0, None), (5, 5)],
)
def test_parse_ttl(value, expected):
    assert parse_ttl(value) == expected


def test_parse_ttl_invalid():
    with pytest.raises(ValueError):
        parse_ttl("soon")


def test_blob_store(tmp_path):
    store = BlobStore(tmp_path / "objects")
    sha = store.put_bytes(b"hello")
    assert store.has(sha) and store.get_bytes(sha) == b"hello"
    assert store.put_bytes(b"hello") == sha  # dedup
    f = tmp_path / "f.txt"
    f.write_bytes(b"hello")
    assert store.put_file(f) == (sha, False)
    store.materialize(sha, tmp_path / "out" / "x.txt")
    assert (tmp_path / "out" / "x.txt").read_bytes() == b"hello"
    other = store.put_bytes(b"other")
    assert sorted(store.iter_blobs()) == sorted([sha, other])
    assert store.gc([sha], dry_run=True) == (1, 5)
    assert store.gc([sha], dry_run=True, min_age=0.0, now=0.0) == (1, 5)  # min_age=0 ignores NTFS mtime skew
    assert store.gc([sha], min_age=3600) == (0, 0)  # grace period protects fresh blobs
    assert store.gc([sha]) == (1, 5)
    assert list(store.iter_blobs()) == [sha]
    with pytest.raises(BlobNotFound):
        store.get_bytes("0" * 64)
    with pytest.raises(ValueError):
        store.path_for("../etc")


def test_file_lock_reentrant_and_timeout(tmp_path):
    lock = FileLock(tmp_path / "l.lock", timeout=0.2)
    with lock:
        with lock:
            assert lock.held
        assert lock.owner()["pid"] == os.getpid()
        other = FileLock(tmp_path / "l.lock", timeout=0.2)
        with pytest.raises(LockTimeout):
            other.acquire()
    assert not lock.held
    with FileLock(tmp_path / "l.lock", timeout=0.2):  # free again after release
        pass


def test_file_lock_leftover_file_does_not_block(tmp_path):
    # a lock file left behind by a crashed holder is not a held lock: only the OS lock counts
    p = tmp_path / "stale.lock"
    p.write_text(json.dumps({"pid": 999999999, "host": socket.gethostname(), "time": 0}))
    with FileLock(p, timeout=1) as lock:
        assert lock.owner()["pid"] == os.getpid()


def test_file_lock_across_processes_released_on_death(tmp_path):
    p = tmp_path / "x.lock"
    src = Path(__file__).resolve().parents[1] / "src"
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]);"
            "from environment_cloner.locking import FileLock;"
            "l = FileLock(sys.argv[2]); l.acquire(); print('locked', flush=True); time.sleep(60)")
    holder = subprocess.Popen([PY, "-c", code, str(src), str(p)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(LockTimeout):
            FileLock(p, timeout=0.3).acquire()
    finally:
        holder.kill()  # our own child process; the OS drops its lock
        holder.wait(timeout=30)
        holder.stdout.close()
    with FileLock(p, timeout=5):
        pass


def test_scan_tree_respects_ignores(project):
    paths = [e.path for e in scan_tree(project)]
    assert paths == [".gitignore", "README.md", "data/blob.bin", "keep.log", "requirements.txt", "src/.gitignore",
                     "src/pkg/__init__.py", "src/pkg/core.py"]


# ----------------------------------------------------------------------------- clone


def test_create_clone_copy(project, workspace):
    meta = create_clone(project, workspace, name="exp", ttl="1h", labels={"task": "t1"})
    assert meta.file_count == 8 and meta.copied_files == 8 and meta.linked_files == 0
    assert meta.expires and meta.expires - meta.created == pytest.approx(3600, abs=1)
    files = tree_files(workspace, meta.id)
    assert "build/out.bin" not in files and "secret.txt" not in files and "keep.log" in files
    assert (workspace.tree_dir(meta.id) / "data" / "blob.bin").read_bytes() == bytes(range(256))
    assert workspace.registry()[meta.id]["labels"] == {"task": "t1"}
    assert [c["id"] for c in list_checkpoints(workspace, meta.id)] == ["base"]
    # editing the clone never touches the source
    (workspace.tree_dir(meta.id) / "README.md").write_text("changed")
    assert (project / "README.md").read_text() == "# demo\n"


def test_create_clone_hardlink_and_globs(project, workspace):
    meta = create_clone(project, workspace, strategy="hardlink", link_globs=["data/*"])
    assert meta.linked_files + meta.copied_files == meta.file_count
    if meta.linked_files:  # filesystem supports hardlinks
        assert meta.linked_files == 1
        assert os.stat(workspace.tree_dir(meta.id) / "data" / "blob.bin").st_nlink >= 2
    full = create_clone(project, workspace, strategy="hardlink")
    assert full.linked_files in (0, full.file_count)


def test_hardlink_fallback_to_copy(project, tmp_path, monkeypatch):
    import environment_cloner.clone as clone_mod

    def no_link(src, dst):
        raise OSError("cross-device link")

    monkeypatch.setattr(clone_mod.os, "link", no_link)
    entries = scan_tree(project)
    linked, copied = materialize_tree(project, tmp_path / "dest", entries, "hardlink")
    assert linked == 0 and copied == len(entries)
    with pytest.raises(CloneError):
        materialize_tree(project, tmp_path / "d2", entries, "teleport")


def test_clone_errors_and_workspace_inside_source(project, tmp_path):
    ws = Workspace(project / ".scratch-ws")
    meta = create_clone(project, ws, clone_id="inner-clone")
    assert not any(f.startswith(".scratch-ws") for f in tree_files(ws, meta.id))
    with pytest.raises(CloneError):
        create_clone(project, ws, clone_id="inner-clone")
    with pytest.raises(CloneError):
        create_clone(tmp_path / "missing", ws)


def test_resolve_by_prefix_and_name(project, workspace):
    a = create_clone(project, workspace, name="alpha", clone_id="alpha-1")
    create_clone(project, workspace, name="beta", clone_id="beta-1")
    create_clone(project, workspace, name="beta", clone_id="beta-2")
    assert workspace.resolve("alpha").id == a.id
    assert workspace.resolve("alph").id == a.id
    with pytest.raises(CloneNotFound):
        workspace.resolve("beta")
    with pytest.raises(CloneNotFound):
        workspace.resolve("zzz")
    with pytest.raises(ValueError):
        workspace.clone_dir("../evil")


def test_clone_with_venv_no_pip(project, workspace):
    meta = create_clone(project, workspace, venv=True, venv_with_pip=False)
    assert meta.venv and Path(meta.venv).is_dir()
    rec = run_in_clone(workspace, meta.id, ["python", "-c", "import sys, os; print(sys.prefix); print(os.environ['VIRTUAL_ENV'])"])
    assert rec.ok, rec.stderr_tail
    lines = rec.stdout_tail.strip().splitlines()
    assert Path(lines[0]).resolve() == Path(meta.venv).resolve()
    assert lines[1] == meta.venv


# ----------------------------------------------------------------------------- run


def test_run_in_clone_basics(project, workspace):
    meta = create_clone(project, workspace)
    code = "import os,sys; print(os.getcwd()); print(os.environ['MODE']); sys.stderr.write('warn\\n'); sys.exit(3)"
    rec = run_in_clone(workspace, meta.id, [PY, "-c", code], env={"MODE": "test", "API_TOKEN": "supersecret"})
    assert rec.exit_code == 3 and not rec.ok
    out_lines = rec.stdout_tail.splitlines()
    assert Path(out_lines[0]).resolve() == workspace.tree_dir(meta.id).resolve()
    assert out_lines[1] == "test"
    assert rec.stderr_tail.strip() == "warn"
    assert rec.env_overrides["API_TOKEN"] != "supersecret"
    out, err = read_run_output(workspace, meta.id, rec.run_id)
    assert "test" in out and "warn" in err
    rec2 = run_in_clone(workspace, meta.id, [PY, "-c", "print('IRONTOOLS', __import__('os').environ['IRONTOOLS_CLONE_ID'])"], subdir="src")
    assert rec2.ok and meta.id in rec2.stdout_tail
    runs = list_runs(workspace, meta.id)
    assert [r["run_id"] for r in runs] == ["run-0001", "run-0002"]
    assert runs[0]["exit_code"] == 3


def test_run_timeout_dry_run_and_errors(project, workspace):
    meta = create_clone(project, workspace)
    rec = run_in_clone(workspace, meta.id, [PY, "-c", "import time; time.sleep(30)"], timeout=0.5)
    assert rec.timed_out and not rec.ok and rec.duration_s < 15
    rec = run_in_clone(workspace, meta.id, ["some-tool", "--do-something"], dry_run=True)
    assert rec.dry_run and rec.exit_code is None
    rec = run_in_clone(workspace, meta.id, ["definitely-not-a-command-xyz"])
    assert rec.error and not rec.ok
    with pytest.raises(RunError):
        run_in_clone(workspace, meta.id, [])
    with pytest.raises(RunError):
        run_in_clone(workspace, meta.id, [PY, "-V"], subdir="../..")
    with pytest.raises(RunError):
        read_run_output(workspace, meta.id, "../meta")


# ----------------------------------------------------------------------------- checkpoints


def test_checkpoint_dedup_and_restore(project, workspace):
    meta = create_clone(project, workspace)
    tree = workspace.tree_dir(meta.id)
    cp1 = create_checkpoint(workspace, meta.id, "unchanged")
    assert cp1["id"] == "cp-0001" and cp1["new_blobs"] == 0  # everything deduped against base
    (tree / "src" / "pkg" / "core.py").write_text("def add(a, b):\n    return a - b\n")
    (tree / "NEW.txt").write_text("new")
    (tree / "README.md").unlink()
    os.makedirs(tree / "build", exist_ok=True)
    (tree / "build" / "artifact.o").write_text("ignored build output")
    cp2 = create_checkpoint(workspace, meta.id, "experiment")
    assert cp2["id"] == "cp-0002" and cp2["new_blobs"] == 2
    res = restore_checkpoint(workspace, meta.id, "base", dry_run=True)
    assert res["written"] == ["README.md", "src/pkg/core.py"] and res["deleted"] == ["NEW.txt"]
    assert (tree / "NEW.txt").exists()
    restore_checkpoint(workspace, meta.id, "base")
    assert not (tree / "NEW.txt").exists() and (tree / "README.md").read_text() == "# demo\n"
    assert "return a + b" in (tree / "src" / "pkg" / "core.py").read_text()
    assert (tree / "build" / "artifact.o").exists()  # ignored files are left alone
    restore_checkpoint(workspace, meta.id, "cp-0002")
    assert (tree / "NEW.txt").read_text() == "new" and not (tree / "README.md").exists()
    assert [c["id"] for c in list_checkpoints(workspace, meta.id)] == ["base", "cp-0001", "cp-0002"]
    named = create_checkpoint(workspace, meta.id, "named", cp_id="before-upgrade")
    assert named["id"] == "before-upgrade"
    with pytest.raises(CheckpointError):
        restore_checkpoint(workspace, meta.id, "nope")
    with pytest.raises(CheckpointError):
        create_checkpoint(workspace, meta.id, cp_id="../bad")


def test_restore_prunes_empty_dirs(project, workspace):
    meta = create_clone(project, workspace)
    tree = workspace.tree_dir(meta.id)
    (tree / "a" / "b").mkdir(parents=True)
    (tree / "a" / "b" / "c.txt").write_text("x")
    restore_checkpoint(workspace, meta.id, "base")
    assert not (tree / "a").exists()


# ----------------------------------------------------------------------------- diff / patch / apply


def mutate(tree: Path) -> None:
    (tree / "src" / "pkg" / "core.py").write_text("def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n")
    (tree / "docs.md").write_text("docs\n")
    (tree / "requirements.txt").unlink()
    (tree / "data" / "blob.bin").write_bytes(bytes(reversed(range(256))))


def test_diff_against_base_source_and_checkpoint(project, workspace):
    meta = create_clone(project, workspace)
    tree = workspace.tree_dir(meta.id)
    assert diff_clone(workspace, meta.id)["files"] == []
    mutate(tree)
    d = diff_clone(workspace, meta.id)
    assert d["added"] == ["docs.md"] and d["removed"] == ["requirements.txt"]
    assert d["modified"] == ["data/blob.bin", "src/pkg/core.py"]
    core = next(f for f in d["files"] if f["path"] == "src/pkg/core.py")
    assert core["insertions"] == 4 and core["deletions"] == 0
    assert next(f for f in d["files"] if f["path"] == "data/blob.bin")["binary"]
    assert "+def sub(a, b):" in d["patch"] and "Binary files a/data/blob.bin and b/data/blob.bin differ" in d["patch"]
    (project / "README.md").write_text("# source moved on\n")
    ds = diff_clone(workspace, meta.id, "source")
    assert "README.md" in ds["modified"] and ds["against"] == "source"
    create_checkpoint(workspace, meta.id)
    assert diff_clone(workspace, meta.id, "cp-0001")["files"] == []


def test_patch_apply_roundtrip(project, workspace):
    meta = create_clone(project, workspace)
    mutate(workspace.tree_dir(meta.id))
    patch = make_patch(workspace, meta.id)
    ops = {c["path"]: c["op"] for c in patch["changes"]}
    assert ops == {"data/blob.bin": "modify", "docs.md": "add", "requirements.txt": "delete", "src/pkg/core.py": "modify"}
    assert "+def sub" in patch["unified"]
    dry = apply_patch(patch, project)
    assert dry["dry_run"] and dry["ok"] and sorted(dry["would_apply"]) == sorted(ops)
    assert (project / "requirements.txt").exists()  # dry run wrote nothing
    res = apply_patch(patch, project, dry_run=False)
    assert res["ok"] and sorted(res["applied"]) == sorted(ops)
    assert (project / "docs.md").read_text() == "docs\n" and not (project / "requirements.txt").exists()
    assert (project / "data" / "blob.bin").read_bytes() == bytes(reversed(range(256)))
    again = apply_patch(patch, project, dry_run=False)
    assert again["applied"] == [] and sorted(again["already_applied"]) == sorted(ops)
    # the undo patch restores the original source
    assert apply_patch(res["undo"], project, dry_run=False)["ok"]
    assert (project / "requirements.txt").read_text() == "requests>=2\n" and not (project / "docs.md").exists()
    assert "def sub" not in (project / "src" / "pkg" / "core.py").read_text()


def test_apply_conflicts_and_force(project, workspace):
    meta = create_clone(project, workspace)
    mutate(workspace.tree_dir(meta.id))
    patch = make_patch(workspace, meta.id)
    (project / "src" / "pkg" / "core.py").write_text("# someone else edited this\n")
    (project / "docs.md").write_text("different docs\n")
    res = apply_patch(patch, project, dry_run=False)
    assert not res["ok"]
    assert {c["path"] for c in res["conflicts"]} == {"src/pkg/core.py", "docs.md"}
    assert (project / "requirements.txt").exists()  # nothing written when blocked
    forced = apply_patch(patch, project, dry_run=False, force=True)
    assert forced["ok"] and "def sub" in (project / "src" / "pkg" / "core.py").read_text()
    assert (project / "docs.md").read_text() == "docs\n"


def test_apply_conflict_on_deleted_and_changed_delete(project, workspace):
    meta = create_clone(project, workspace)
    tree = workspace.tree_dir(meta.id)
    (tree / "README.md").write_text("new readme\n")
    (tree / "requirements.txt").unlink()
    patch = make_patch(workspace, meta.id)
    (project / "README.md").unlink()
    (project / "requirements.txt").write_text("changed\n")
    res = apply_patch(patch, project)
    reasons = {c["path"]: c["reason"] for c in res["conflicts"]}
    assert "deleted" in reasons["README.md"] and "refusing to delete" in reasons["requirements.txt"]


def test_patch_validation(tmp_path):
    with pytest.raises(PatchError):
        apply_patch({"schema": "nope"}, tmp_path)
    bad = {"schema": "irontools.environment-cloner/patch", "changes": [{"path": "../escape.txt", "op": "add", "content_b64": ""}]}
    with pytest.raises(PatchError):
        apply_patch(bad, tmp_path)
    bad["changes"][0]["path"] = "C:/abs.txt"
    with pytest.raises(PatchError):
        apply_patch(bad, tmp_path)


def test_unified_text_and_helpers():
    t = unified_text("a.txt", b"one\ntwo\n", b"one\nTWO\n")
    assert "--- a/a.txt" in t and "-two" in t and "+TWO" in t
    t = unified_text("n.txt", b"x", b"y")
    assert "\\ No newline at end of file" in t
    assert unified_text("same.txt", b"x\n", b"x\n") == ""
    assert is_binary(b"\x00\x01") and is_binary(b"\xff\xfe\xfa") and not is_binary("héllo".encode())
    old = {"a": FileEntry("a", 1, "1" * 64, 0o644), "b": FileEntry("b", 1, "2" * 64, 0o644)}
    new = {"a": FileEntry("a", 1, "1" * 64, 0o755), "c": FileEntry("c", 1, "3" * 64, 0o644)}
    td = diff_indexes(old, new)
    assert td.added == ["c"] and td.removed == ["b"] and td.mode_changed == ["a"] and td.changed


# ----------------------------------------------------------------------------- fork


def test_fork_parallel(project, workspace):
    meta = create_clone(project, workspace, name="parent", labels={"exp": "x"})
    tree = workspace.tree_dir(meta.id)
    (tree / "parent-change.txt").write_text("p")
    create_checkpoint(workspace, meta.id, "parent cp")
    forks = fork_clone(workspace, meta.id, n=3, labels={"variant": "v"})
    assert len({f.id for f in forks}) == 3
    for f in forks:
        assert f.parent == meta.id and f.source == meta.source
        assert f.labels == {"exp": "x", "variant": "v", "fork_of": meta.id}
        assert (workspace.tree_dir(f.id) / "parent-change.txt").read_text() == "p"
        cps = [c["id"] for c in list_checkpoints(workspace, f.id)]
        assert {"base", "cp-0001", "fork-point"} <= set(cps)
        # diffs still target the original source baseline
        assert diff_clone(workspace, f.id)["added"] == ["parent-change.txt"]
    # forks are independent
    (workspace.tree_dir(forks[0].id) / "only-in-fork0.txt").write_text("x")
    assert not (workspace.tree_dir(forks[1].id) / "only-in-fork0.txt").exists()
    assert diff_clone(workspace, forks[0].id, "fork-point")["added"] == ["only-in-fork0.txt"]
    with pytest.raises(CloneError):
        fork_clone(workspace, meta.id, n=0)


# ----------------------------------------------------------------------------- lifecycle


def test_list_inspect_destroy(project, workspace):
    a = create_clone(project, workspace, labels={"team": "red"})
    b = create_clone(project, workspace, labels={"team": "blue"}, ttl="2h")
    run_in_clone(workspace, a.id, [PY, "-c", "print(1)"])
    rows = list_clones(workspace)
    assert {r["id"] for r in rows} == {a.id, b.id}
    assert [r["id"] for r in list_clones(workspace, {"team": "blue"})] == [b.id]
    info = inspect_clone(workspace, a.id)
    assert info["runs"]["count"] == 1 and info["checkpoints"][0]["id"] == "base"
    assert info["changes_since_base"]["added"] == []
    assert info["disk"]["tree"] > 0
    du = disk_usage(workspace)
    assert du["store_bytes"] > 0 and len(du["clones"]) == 2
    res = destroy_clone(workspace, a.id)
    assert res["destroyed"] == a.id and not workspace.clone_dir(a.id).exists()
    assert a.id not in workspace.registry()
    with pytest.raises(CloneNotFound):
        inspect_clone(workspace, a.id)


def test_gc_expired_orphans_and_blobs(project, workspace):
    keep = create_clone(project, workspace, name="keep")
    old = create_clone(project, workspace, name="old", ttl="1s")
    (workspace.tree_dir(old.id) / "unique.txt").write_text("only referenced by the expiring clone")
    create_checkpoint(workspace, old.id)
    orphan = workspace.clones_dir / "half-made"
    (orphan / "tree").mkdir(parents=True)
    workspace.register(CloneMeta(id="ghost", name="ghost", source="x", created=0))
    future = time.time() + 10
    dry = gc(workspace, dry_run=True, now=future, blob_grace=0)
    assert dry["expired"] == [old.id] and dry["orphans"] == ["half-made"] and dry["stale_registry"] == ["ghost"]
    assert dry["blobs_removed"] >= 1
    assert workspace.clone_dir(old.id).exists()
    rep = gc(workspace, now=future, blob_grace=0)
    assert rep["expired"] == [old.id] and not workspace.clone_dir(old.id).exists() and not orphan.exists()
    assert "ghost" not in workspace.registry()
    assert rep["blobs_removed"] >= 1
    # the surviving clone can still restore its baseline after blob gc
    (workspace.tree_dir(keep.id) / "README.md").write_text("x")
    restore_checkpoint(workspace, keep.id, "base")
    assert (workspace.tree_dir(keep.id) / "README.md").read_text() == "# demo\n"


# ----------------------------------------------------------------------------- concurrency


def test_concurrent_clones_register_safely(project, workspace):
    errors: list[Exception] = []
    ids: list[str] = []

    def worker(i: int) -> None:
        try:
            ids.append(create_clone(project, workspace, name=f"w{i}").id)
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert sorted(workspace.registry()) == sorted(ids) and len(ids) == 8


def test_concurrent_processes_register_safely(project, workspace):
    src = Path(__file__).resolve().parents[1] / "src"
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from environment_cloner import Workspace, create_clone;"
        "create_clone(sys.argv[2], Workspace(sys.argv[3]), name='p' + sys.argv[4])"
    )
    procs = [subprocess.Popen([PY, "-c", code, str(src), str(project), str(workspace.root), str(i)]) for i in range(4)]
    assert all(p.wait(timeout=60) == 0 for p in procs)
    assert len(workspace.registry()) == 4


def test_exact_name_beats_id_prefix(project, workspace):
    parent = create_clone(project, workspace, name="demo")
    fork_clone(workspace, parent.id, n=2)
    assert workspace.resolve("demo").id == parent.id
    assert workspace.resolve("demo-fork1").name == "demo-fork1"


def test_hardening_edge_cases(project, workspace):
    # parse_ttl rejects bool and treats 0s as None
    assert parse_ttl("0s") is None
    with pytest.raises(ValueError):
        parse_ttl(True)
    # workspace == source is refused
    with pytest.raises(CloneError):
        create_clone(project, Workspace(project))
    # named parallel forks get distinct names
    parent = create_clone(project, workspace, name="base-p")
    forks = fork_clone(workspace, parent.id, n=2, name="try")
    assert [f.name for f in forks] == ["try-1", "try-2"]
    # run validates timeout and subdir existence
    with pytest.raises(RunError):
        run_in_clone(workspace, parent.id, [PY, "-V"], timeout=0)
    with pytest.raises(RunError):
        run_in_clone(workspace, parent.id, [PY, "-V"], subdir="does-not-exist")
    # validate_patch catches bad base64 and unsafe empty/dot/NUL/trailing-slash paths
    bad_b64 = {"schema": "irontools.environment-cloner/patch",
               "changes": [{"path": "x.txt", "op": "add", "content_b64": "!!!not-base64!!!"}]}
    with pytest.raises(PatchError):
        apply_patch(bad_b64, project)
    for bad_path in ("", ".", "./", "./.", "a\x00b", "dir/"):
        bad_p = {"schema": "irontools.environment-cloner/patch",
                 "changes": [{"path": bad_path, "op": "delete"}]}
        with pytest.raises(PatchError):
            apply_patch(bad_p, project)
    # gc uses explicit `now` for blob grace period too
    old = create_clone(project, workspace, name="exp-now", ttl="1s")
    (workspace.tree_dir(old.id) / "only_here.txt").write_text("unique blob")
    create_checkpoint(workspace, old.id)
    rep = gc(workspace, now=time.time() + 1000, blob_grace=600)
    assert old.id in rep["expired"] and rep["blobs_removed"] >= 1
