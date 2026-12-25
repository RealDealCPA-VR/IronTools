"""Word-frequency counter used as an *external command* candidate.

Reads text from stdin (default) or from a file given with --file, prints JSON
{"words": total, "unique": n, "top": [[word, count], ...]} on stdout.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--top", type=int, default=3)
    args = ap.parse_args()
    text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
    words = re.findall(r"[a-z']+", text.lower())
    counts = Counter(words)
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[: args.top]
    json.dump({"words": len(words), "unique": len(counts), "top": [list(t) for t in top]}, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
