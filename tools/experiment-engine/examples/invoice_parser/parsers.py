"""Three implementations of an invoice-line parser. One of them is subtly buggy.

Input lines look like::

    SKU-1042 | Blue widget, large | 3 x $1,250.00
    SKU-77 | Shipping | 1 x $15.50

Output: {"sku": str, "description": str, "quantity": int, "unit_price": float, "total": float}
"""
from __future__ import annotations

import re

_LINE = re.compile(r"^\s*(?P<sku>SKU-\d+)\s*\|\s*(?P<desc>.*?)\s*\|\s*(?P<qty>-?\d+)\s*x\s*\$(?P<price>[\d,]+(?:\.\d+)?)\s*$")


def parse_regex(line: str) -> dict:
    m = _LINE.match(line)
    if not m:
        raise ValueError(f"unparseable line: {line!r}")
    qty = int(m["qty"])
    price = float(m["price"].replace(",", ""))
    return {"sku": m["sku"], "description": m["desc"], "quantity": qty, "unit_price": price,
            "total": round(qty * price, 2)}


def parse_split(line: str) -> dict:
    sku, desc, rest = (part.strip() for part in line.split("|", 2))
    qty_s, price_s = (p.strip() for p in rest.split("x", 1))
    qty = int(qty_s)
    price = float(price_s.lstrip("$").replace(",", ""))
    return {"sku": sku, "description": desc, "quantity": qty, "unit_price": price, "total": round(qty * price, 2)}


def parse_buggy(line: str) -> dict:
    """Looks fine on small amounts — but drops everything after a thousands separator."""
    sku, desc, rest = (part.strip() for part in line.split("|", 2))
    qty_s, price_s = rest.split(" x ")
    price = float(price_s.strip().lstrip("$").split(",")[0])  # BUG: "1,250.00" -> 1.0
    qty = int(qty_s)
    return {"sku": sku, "description": desc, "quantity": qty, "unit_price": price, "total": round(qty * price, 2)}
