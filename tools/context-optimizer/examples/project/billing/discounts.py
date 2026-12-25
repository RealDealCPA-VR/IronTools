"""Coupon codes and discounts."""
from __future__ import annotations

import re

COUPONS = {"WELCOME10": 10, "LOYAL20": 20, "VIP30": 30}
CODE_PATTERN = re.compile(r"^[A-Z]+\d{2}$")


def validate_code(code: str) -> str:
    """Normalise a coupon code and check that it exists; raises ValueError for unknown codes."""
    normalised = code.strip().upper()
    if not CODE_PATTERN.match(normalised):
        raise ValueError(f"malformed coupon code: {code!r}")
    if normalised not in COUPONS:
        raise ValueError(f"unknown coupon code: {code!r}")
    return normalised


def apply_discount(amount: float, code: str) -> float:
    """Apply a percentage coupon discount to ``amount``."""
    percent = COUPONS[validate_code(code)]
    return round(amount * (1 - percent / 100), 2)
