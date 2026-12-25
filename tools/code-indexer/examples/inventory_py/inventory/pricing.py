"""Price calculations: totals, discounts and tax."""
from __future__ import annotations

from .models import Item

DEFAULT_TAX_RATE = 0.08


def round_cents(amount: float) -> float:
    """Round a currency amount to two decimals."""
    return round(amount + 1e-9, 2)


def apply_discount(subtotal: float, percent: float) -> float:
    """Apply a percentage discount (coupon) to a subtotal."""
    if not 0 <= percent <= 100:
        raise ValueError("discount percent must be between 0 and 100")
    return round_cents(subtotal * (1 - percent / 100))


def compute_order_total(lines: list[tuple[Item, int]], tax_rate: float = DEFAULT_TAX_RATE,
                        discount_percent: float = 0.0) -> float:
    """Compute the total price of an order including discount and sales tax."""
    subtotal = sum(item.unit_price * qty for item, qty in lines)
    discounted = apply_discount(subtotal, discount_percent)
    return round_cents(discounted * (1 + tax_rate))


def _legacy_price(item: Item) -> float:
    # old pricing rule, kept for reference; nothing calls it any more
    return item.unit_price * 1.1
