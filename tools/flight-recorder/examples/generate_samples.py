"""Regenerate the sample IronTrace runs in examples/runs/ (deterministic, byte-for-byte)."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from flight_recorder.demo import SCENARIOS, record_demo  # noqa: E402


def main() -> int:
    out = HERE / "runs"
    out.mkdir(exist_ok=True)
    for scenario, spec in sorted(SCENARIOS.items()):
        path = out / f"{spec['run_id']}.jsonl"
        run = record_demo(scenario, path=path)
        print(f"{scenario:<8} -> {path.name} ({len(run.events)} events, {run.status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
