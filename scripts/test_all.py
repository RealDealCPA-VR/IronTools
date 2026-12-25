"""Run every IronTools test suite (all 15 tools + root tests/) and print a scoreboard.

Usage: python scripts/test_all.py [-k substring] [--combined]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROOT_SUITE_LABEL = "root"


def discover_tools(substring: str = "") -> list[Path]:
    tools_dir = ROOT / "tools"
    if not tools_dir.is_dir():
        return []
    return sorted(
        p
        for p in tools_dir.iterdir()
        if p.is_dir() and (p / "pyproject.toml").is_file() and substring in p.name
    )


def has_root_tests() -> bool:
    tests_dir = ROOT / "tests"
    return tests_dir.is_dir() and any(tests_dir.glob("test_*.py"))


def include_root_suite(substring: str = "") -> bool:
    if not has_root_tests():
        return False
    if not substring:
        return True
    return substring in ROOT_SUITE_LABEL or substring in "tests"


def _run_pytest(targets: list[str], label: str) -> tuple[bool, float]:
    start = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *targets, "-q", "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=ROOT,
    )
    elapsed = time.perf_counter() - start
    out_lines = proc.stdout.strip().splitlines()
    err_lines = proc.stderr.strip().splitlines()
    last = (out_lines or err_lines or ["(no output)"])[-1]
    ok = proc.returncode == 0
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {label:<22} {elapsed:6.1f}s  {last}", flush=True)
    if not ok:
        if proc.stdout.strip():
            print(proc.stdout[-3000:], flush=True)
        if proc.stderr.strip():
            print(proc.stderr[-2000:], flush=True)
    return ok, elapsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-k",
        default="",
        help="only run suites matching this substring (tool directory name or 'root')",
    )
    parser.add_argument(
        "--combined",
        action="store_true",
        help="also run all matched suites together in one combined pytest session",
    )
    args = parser.parse_args(argv)
    tools = discover_tools(args.k)
    run_root = include_root_suite(args.k)

    suites: list[tuple[str, Path]] = [(t.name, t) for t in tools]
    if run_root:
        suites.append((ROOT_SUITE_LABEL, ROOT / "tests"))

    if not suites:
        print(f"error: no suites matched -k {args.k!r}", file=sys.stderr)
        return 2

    suite_failures = 0
    total_start = time.perf_counter()
    for label, target in suites:
        ok, _ = _run_pytest([str(target)], label)
        suite_failures += not ok

    combined_failed = False
    if args.combined and suite_failures == 0:
        if not args.k:
            targets = [str(ROOT / "tools")]
            if run_root:
                targets.append(str(ROOT / "tests"))
        else:
            targets = [str(target) for _, target in suites]
        ok, _ = _run_pytest(targets, "(combined)")
        combined_failed = not ok

    total_elapsed = time.perf_counter() - total_start
    passed = len(suites) - suite_failures
    suffix = " (combined session FAILED)" if combined_failed else ""
    print(f"\n{passed}/{len(suites)} suites passing in {total_elapsed:.1f}s{suffix}", flush=True)
    return 1 if (suite_failures or combined_failed) else 0


if __name__ == "__main__":
    raise SystemExit(main())
