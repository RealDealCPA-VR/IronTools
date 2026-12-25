"""A deliberately buggy invoice validator used to demonstrate `scenario-generator run`.

Contract: return {"valid": True} for a good invoice, raise ValueError for a bad one.
Bugs planted on purpose (the generated scenarios find all of them):
  1. crashes with TypeError/AttributeError when `customer` is not an object or `name` is not a string
  2. accepts numeric strings like "19.99" for `amount` (float() is too lenient)
  3. never validates the email format
  4. crashes with AttributeError when `date` is not a string
  5. hangs on very long notes (simulated quadratic work)
  6. crashes with KeyError when a line has no `qty`

Usable both as a callable (`invoice_validator.py:validate_invoice`) and as a stdin/stdout command.
"""
from __future__ import annotations

import json
import sys
import time

CURRENCIES = {"USD", "EUR", "GBP"}


def validate_invoice(record: dict) -> dict:
    if not isinstance(record, dict):
        raise ValueError("invoice must be an object")
    for key in ("id", "customer", "email", "amount", "currency", "date", "lines"):
        if key not in record:
            raise ValueError(f"missing {key}")
    if not str(record["id"]).startswith("INV-"):
        raise ValueError("bad id")
    name = record["customer"]["name"].strip()          # bug 1
    if not name:
        raise ValueError("customer name is empty")
    amount = float(record["amount"])                   # bug 2
    if amount <= 0 or amount > 1_000_000:
        raise ValueError("amount out of range")
    if record["currency"] not in CURRENCIES:
        raise ValueError("unsupported currency")
    year, month, day = record["date"].split("-")       # bug 4
    if not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        raise ValueError("bad date")
    notes = record.get("notes", "")
    if isinstance(notes, str) and len(notes) > 5000:   # bug 5
        time.sleep(30)
    if not isinstance(record["lines"], list) or not record["lines"]:
        raise ValueError("an invoice needs lines")
    for line in record["lines"]:
        if line["qty"] < 1:                            # bug 6
            raise ValueError("qty must be positive")
    return {"valid": True}


def main() -> int:
    record = json.loads(sys.stdin.read() or "null")
    try:
        result = validate_invoice(record)
    except ValueError as exc:
        print(f"rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
