"""Print a low-stock report."""
from inventory.models import Item
from inventory.service import restock
from inventory.storage import InventoryStore
from inventory.util import format_money


def main() -> None:
    store = InventoryStore()
    restock(store, Item("w-1", "Wrench", 12.5), 3)
    for level in store.low_stock():
        print(level.item.name, format_money(level.item.unit_price))


if __name__ == "__main__":
    main()
