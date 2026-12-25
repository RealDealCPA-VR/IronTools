"""Business operations that combine storage and pricing."""
from __future__ import annotations

from .models import Item
from .pricing import compute_order_total
from .storage import InventoryStore


def restock(store: InventoryStore, item: Item, quantity: int) -> int:
    """Receive new units of an item from a supplier."""
    level = store.add_item(item, quantity)
    return level.quantity


def checkout(store: InventoryStore, cart: dict[str, int], tax_rate: float = 0.08) -> float:
    """Sell the items in a cart: decrement stock and return the order total."""
    lines = []
    for sku, qty in cart.items():
        level = store.remove_item(sku, qty)
        lines.append((level.item, qty))
    return compute_order_total(lines, tax_rate)
