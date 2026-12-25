"""Invoices and their totals."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .currency import format_money
from .discounts import apply_discount
from .tax import apply_tax


@dataclass
class LineItem:
    description: str
    quantity: int
    unit_price: float

    @property
    def amount(self) -> float:
        return self.quantity * self.unit_price


@dataclass
class Invoice:
    """A customer invoice with line items, an optional coupon and a tax region."""

    number: str
    customer: str
    region: str = "US-CA"
    coupon: str | None = None
    due: date | None = None
    lines: list[LineItem] = field(default_factory=list)
    paid: bool = False

    def add_line(self, description: str, quantity: int, unit_price: float) -> None:
        """Append a line item to the invoice."""
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        self.lines.append(LineItem(description, quantity, unit_price))

    def subtotal(self) -> float:
        """Sum of all line amounts before discounts and tax."""
        return round(sum(line.amount for line in self.lines), 2)

    def total(self) -> float:
        """Amount due: subtotal, then tax, then the coupon discount."""
        # BUG: the discount must be applied before tax, not after
        taxed = apply_tax(self.subtotal(), self.region)
        if self.coupon:
            return apply_discount(taxed, self.coupon)
        return taxed

    def is_overdue(self, today: date) -> bool:
        return not self.paid and self.due is not None and today > self.due


def render_invoice(inv: Invoice, currency: str = "USD") -> str:
    """Plain-text rendering of an invoice for emails and PDFs."""
    rows = [f"Invoice {inv.number} for {inv.customer}"]
    for line in inv.lines:
        rows.append(f"  {line.description:<30} {line.quantity:>3} x {format_money(line.unit_price, currency)}")
    rows.append(f"  Total due: {format_money(inv.total(), currency)}")
    return "\n".join(rows)
