"""Tiny billing module used by the Exception Engine demo (contains a real bug)."""
from __future__ import annotations


def parse_amount(text: str) -> float:
    """Parse a money amount such as '1234.50' or '$1,234.50'."""
    cleaned = text.strip().lstrip("$")
    return float(cleaned)  # BUG: thousands separators are not handled


def invoice_total(lines: list[dict[str, str]]) -> float:
    return round(sum(parse_amount(line["amount"]) for line in lines), 2)
