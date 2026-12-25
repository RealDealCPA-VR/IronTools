"""Persistence for invoices (JSON files on disk)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .invoice import Invoice, LineItem


class InvoiceStore:
    """Stores one JSON document per invoice in a directory."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, inv: Invoice) -> Path:
        path = self.root / f"{inv.number}.json"
        data = {"number": inv.number, "customer": inv.customer, "region": inv.region, "coupon": inv.coupon,
                "due": inv.due.isoformat() if inv.due else None, "paid": inv.paid,
                "lines": [[l.description, l.quantity, l.unit_price] for l in inv.lines]}
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path

    def load(self, number: str) -> Invoice:
        data = json.loads((self.root / f"{number}.json").read_text(encoding="utf-8"))
        inv = Invoice(data["number"], data["customer"], data["region"], data["coupon"],
                      date.fromisoformat(data["due"]) if data["due"] else None, paid=data["paid"])
        inv.lines = [LineItem(*row) for row in data["lines"]]
        return inv

    def list_overdue(self, today: date) -> list[Invoice]:
        """All unpaid invoices whose due date has passed."""
        out = []
        for path in sorted(self.root.glob("*.json")):
            inv = self.load(path.stem)
            if inv.is_overdue(today):
                out.append(inv)
        return out
