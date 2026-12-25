"""Regenerate the example data files (deterministic). Run: python make_examples.py"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from decision_distiller.data import parse_number, write_table  # noqa: E402
from decision_distiller.datasets import generate  # noqa: E402


def main() -> None:
    write_table(generate("expense", 1200, seed=0), HERE / "expense_history.csv")
    # A later month of submissions: inflation, more equipment, fewer receipts (drift) - still labelled.
    later = generate("expense", 300, seed=7)
    for r in later:
        amount = parse_number(r["amount"]) or 0.0
        r["amount"] = f"${amount * 1.6:,.2f}"
        if r["category"] == "meals":
            r["category"] = "equipment"
    write_table(later, HERE / "expense_new.csv")
    write_table(generate("payment_hold", 1500, seed=0), HERE / "payment_holds.jsonl")
    write_table(generate("gl_coding", 1000, seed=0), HERE / "gl_coding.csv")
    write_table(generate("credit_limit", 900, seed=0), HERE / "credit_limits.csv")
    print(f"wrote examples to {HERE}")


if __name__ == "__main__":
    main()
