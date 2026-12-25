"""Small helpers."""


def format_money(amount: float, currency: str = "USD") -> str:
    """Render an amount like 'USD 12.50'."""
    return f"{currency} {amount:,.2f}"


def _unused_helper(values):
    # dead code: never referenced
    return [v for v in values if v]
