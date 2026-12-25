"""In-memory storage for inventory records."""
from __future__ import annotations

from .models import Item, StockLevel


class StoreError(Exception):
    """Raised when an inventory operation is invalid."""


class InventoryStore:
    """Keeps stock levels by SKU."""

    def __init__(self) -> None:
        self._levels: dict[str, StockLevel] = {}

    def add_item(self, item: Item, quantity: int = 0) -> StockLevel:
        """Add (or top up) an item in the store."""
        level = self._levels.get(item.sku)
        if level is None:
            level = StockLevel(item=item, quantity=0)
            self._levels[item.sku] = level
        level.quantity += quantity
        return level

    def remove_item(self, sku: str, quantity: int) -> StockLevel:
        """Remove units of an item; raises StoreError when stock is insufficient."""
        level = self.get_item(sku)
        if level.quantity < quantity:
            raise StoreError(f"not enough stock for {sku}")
        level.quantity -= quantity
        return level

    def get_item(self, sku: str) -> StockLevel:
        """Look up the stock level for a SKU."""
        try:
            return self._levels[sku]
        except KeyError:
            raise StoreError(f"unknown sku {sku}") from None

    def list_items(self) -> list[StockLevel]:
        return sorted(self._levels.values(), key=lambda lvl: lvl.item.sku)

    def low_stock(self, threshold: int = 5) -> list[StockLevel]:
        return [lvl for lvl in self.list_items() if lvl.is_low(threshold)]


class AuditedStore(InventoryStore):
    """An inventory store that records every stock movement."""

    def __init__(self) -> None:
        super().__init__()
        self.log: list[str] = []

    def add_item(self, item: Item, quantity: int = 0) -> StockLevel:
        self.log.append(f"+{quantity} {item.sku}")
        return super().add_item(item, quantity)
