"""End-to-end demo: a production failure becomes a regression test that fails before the fix
and passes after it.

Run from anywhere:  python tools/exception-engine/examples/demo_before_after.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from exception_engine import Store, generate_test, parse_file  # noqa: E402


def run_pytest(test_dir: Path) -> int:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_dir), "-q", "-p", "no:cacheprovider",
         "--rootdir", str(test_dir.parent)],
        capture_output=True, text=True, cwd=test_dir.parent, stdin=subprocess.DEVNULL, timeout=120,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    print("   " + (proc.stdout.strip().splitlines() or ["(no output)"])[-1])
    return proc.returncode


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ee-demo-") as tmp:
        work = Path(tmp)
        project = work / "project"
        shutil.copytree(HERE / "demo_project", project)
        tests = work / "regressions"

        print("1. ingest the production log")
        with Store(work / "failures.db") as store:
            store.add(parse_file(HERE / "app.log"))
            cluster = next(c for c in store.clusters(examples=5) if c.short_type == "ValueError")
            print(f"   cluster {cluster.fingerprint}: {cluster.exc_type} x{cluster.count} - {cluster.template}")

            print("2. generate a regression test from the cluster")
            gen = generate_test(cluster, tests, project_root=project)
            print(f"   {gen.path.name}: strategy={gen.strategy} target={gen.target}")

        print("3. run it against the buggy code (expected: FAIL)")
        before = run_pytest(tests)

        print("4. apply the fix and run again (expected: PASS)")
        shutil.copy(HERE / "fix" / "invoicing.py", project / "invoicing.py")
        after = run_pytest(tests)

    ok = before != 0 and after == 0
    print("demo", "succeeded" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
