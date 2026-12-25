"""Run every IronTools test suite and print a scoreboard.

Usage: python scripts/test_all.py [-k substring]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-k", default="", help="only run tools whose directory contains this")
    args = parser.parse_args()
    tools = sorted(p for p in (ROOT / "tools").iterdir() if p.is_dir() and args.k in p.name)
    failures = 0
    for tool in tools:
        start = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(tool), "-q", "-p", "no:cacheprovider"],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        elapsed = time.perf_counter() - start
        last = (proc.stdout.strip().splitlines() or ["(no output)"])[-1]
        mark = "PASS" if proc.returncode == 0 else "FAIL"
        failures += proc.returncode != 0
        print(f"[{mark}] {tool.name:<22} {elapsed:6.1f}s  {last}")
        if proc.returncode != 0:
            print(proc.stdout[-3000:], proc.stderr[-2000:], sep="\n")
    print(f"\n{len(tools) - failures}/{len(tools)} tool suites passing")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
