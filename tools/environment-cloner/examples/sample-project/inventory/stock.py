from __future__ import annotations


class Stock:
    """Track item quantities."""

    def __init__(self) -> None:
        self._items: dict[str, int] = {}

    def add(self, sku: str, qty: int = 1) -> int:
        if qty <= 0:
            raise ValueError("qty must be positive")
        self._items[sku] = self._items.get(sku, 0) + qty
        return self._items[sku]

    def remove(self, sku: str, qty: int = 1) -> int:
        have = self._items.get(sku, 0)
        if qty > have:
            raise ValueError(f"only {have} of {sku} in stock")
        self._items[sku] = have - qty
        return self._items[sku]

    def count(self, sku: str) -> int:
        return self._items.get(sku, 0)
