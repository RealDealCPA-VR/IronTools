"""End-to-end tour of the Environment Cloner Python API on ``examples/sample-project``.

An "agent" gets a disposable clone of the project, runs its tests there, makes a risky
change, checkpoints and rolls back, tries three variants in parallel forks, and finally
proposes the winning change back to the source as a patch (dry-run only - the sample
project is never modified).

    python examples/walkthrough.py            # uses a temporary workspace, cleaned up at the end
    python examples/walkthrough.py --keep     # keep the workspace and print where it is
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from environment_cloner import (  # noqa: E402
    Workspace,
    apply_patch,
    capture_manifest,
    create_checkpoint,
    create_clone,
    destroy_clone,
    diff_clone,
    disk_usage,
    fork_clone,
    gc,
    make_patch,
    restore_checkpoint,
    run_in_clone,
)
from environment_cloner.containers import generate_dockerfile  # noqa: E402
from environment_cloner.workspace import rmtree_force  # noqa: E402

PROJECT = HERE / "sample-project"
TESTS = [sys.executable, "-m", "unittest", "tests.stock_checks"]


def step(title: str) -> None:
    print(f"\n== {title}")


def main(keep: bool = False) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="ec-walkthrough-"))
    ws = Workspace(tmp / "workspace")
    try:
        step("capture a manifest of the sample project")
        manifest = capture_manifest(PROJECT, environ={"LANG": "C.UTF-8"})
        print(f"{manifest['totals']['files']} files, python {manifest['python']['version']}: "
              + ", ".join(f["path"] for f in manifest["files"]))

        step("clone it into an isolated sandbox (gitignore-aware, 1h TTL)")
        meta = create_clone(PROJECT, ws, name="agent-task", ttl="1h", labels={"task": "reorder"})
        print(f"{meta.id}: {meta.file_count} files -> {ws.tree_dir(meta.id)}")

        step("run the project's tests inside the clone")
        rec = run_in_clone(ws, meta.id, TESTS, timeout=60)
        print(f"{rec.run_id}: exit {rec.exit_code} in {rec.duration_s}s :: {rec.stderr_tail.strip().splitlines()[-1]}")

        step("make a risky change, checkpoint first so it can be rolled back")
        create_checkpoint(ws, meta.id, "green tests")
        stock = ws.tree_dir(meta.id) / "inventory" / "stock.py"
        stock.write_text(stock.read_text().replace("if qty > have:", "if False:"), encoding="utf-8", newline="\n")
        rec = run_in_clone(ws, meta.id, TESTS, timeout=60)
        print(f"{rec.run_id}: exit {rec.exit_code} (the change broke the tests)")
        restore_checkpoint(ws, meta.id, "cp-0001")
        print(f"restored cp-0001; tests exit {run_in_clone(ws, meta.id, TESTS, timeout=60).exit_code} again")

        step("try three implementations of a new feature in parallel forks")
        forks = fork_clone(ws, meta.id, n=3)
        variants = {
            0: "    def total(self) -> int:\n        return sum(self._items.values())\n",
            1: "    def total(self) -> int:\n        return len(self._items)\n",  # wrong on purpose
            2: "    def total(self) -> int:\n        t = 0\n        for v in self._items.values():\n            t += v\n        return t\n",
        }
        check = [sys.executable, "-c", "from inventory import Stock; s = Stock(); s.add('a', 2); s.add('b', 3); assert s.total() == 5, s.total()"]
        winner = None
        for i, fork in enumerate(forks):
            path = ws.tree_dir(fork.id) / "inventory" / "stock.py"
            path.write_text(path.read_text() + "\n" + variants[i], encoding="utf-8", newline="\n")
            ok = run_in_clone(ws, fork.id, check, timeout=60).ok and run_in_clone(ws, fork.id, TESTS, timeout=60).ok
            print(f"  {fork.id}: {'PASS' if ok else 'FAIL'}")
            if ok and winner is None:
                winner = fork
        assert winner is not None

        step(f"review the winner's diff against the original source ({winner.id})")
        d = diff_clone(ws, winner.id)
        print(d["patch"])

        step("propose it back to the source - dry run (nothing is written)")
        patch = make_patch(ws, winner.id)
        res = apply_patch(patch, PROJECT, dry_run=True)
        print(f"ok={res['ok']} would_apply={res['would_apply']} conflicts={res['conflicts']}")

        step("Dockerfile generated from the manifest")
        print(generate_dockerfile(manifest))

        step("lifecycle: disk usage, destroy losers, gc")
        du = disk_usage(ws)
        print(f"{len(du['clones'])} clones, store {du['store_bytes']} B, total {du['total_bytes']} B")
        for fork in forks:
            if fork.id != winner.id:
                destroy_clone(ws, fork.id)
        print("gc:", {k: v for k, v in gc(ws, blob_grace=0).items() if k != "workspace"})
    finally:
        if keep:
            print(f"\nworkspace kept at {ws.root}")
        else:
            rmtree_force(tmp)


if __name__ == "__main__":
    main(keep="--keep" in sys.argv[1:])
