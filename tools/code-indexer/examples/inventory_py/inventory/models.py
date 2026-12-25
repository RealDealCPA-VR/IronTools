"""Domain models for the inventory service."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import pricing


@dataclass
class Item:
    """A sellable product identified by its SKU."""

    sku: str
    name: str
    unit_price: float
    tags: list[str] = field(default_factory=list)

    def price_with_tax(self, tax_rate: float) -> float:
        """Unit price including tax, rounded to cents."""
        return pricing.round_cents(self.unit_price * (1 + tax_rate))


@dataclass
class StockLevel:
    """How many units of an item are on hand in a warehouse."""

    item: Item
    quantity: int = 0

    def is_low(self, threshold: int = 5) -> bool:
        # low stock triggers a reorder
        return self.quantity < threshold

    def attach(self, store: "InventoryStore") -> None:  # noqa: F821
        store.add_item(self.item, self.quantity)
