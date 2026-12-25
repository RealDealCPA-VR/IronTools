"""Money formatting and conversion."""
from __future__ import annotations

SYMBOLS = {"USD": "$", "GBP": "£"}


def format_money(amount: float, currency: str = "USD") -> str:
    """Format an amount with its currency symbol, e.g. ``$1,234.50``."""
    symbol = SYMBOLS.get(currency)
    if symbol is None:
        raise ValueError(f"unsupported currency {currency}")
    return f"{symbol}{amount:,.2f}"


def convert(amount: float, source: str, target: str, rates: dict[str, float]) -> float:
    """Convert between currencies using rates expressed against USD."""
    if source == target:
        return amount
    usd = amount / rates[source]
    return round(usd * rates[target], 2)
