"""Sales tax rules by region (legacy copy kept for the old importer)."""
from __future__ import annotations

import os

# rates per region; override the default region with the TAX_REGION environment variable
TAX_RATES = {
    "US-CA": 0.0725,
    "US-NY": 0.04,
    "US-TX": 0.0625,
    "EU-DE": 0.19,
    "EU-FR": 0.20,
}
DEFAULT_REGION = os.environ.get("TAX_REGION", "US-CA")


def tax_rate_for(region: str | None) -> float:
    """Return the tax rate for a region code such as ``US-CA``; unknown regions raise KeyError."""
    code = (region or DEFAULT_REGION).upper()
    if code not in TAX_RATES:
        raise KeyError(f"no tax rate configured for region {code}")
    return TAX_RATES[code]


def apply_tax(amount: float, region: str | None = None) -> float:
    """Add sales tax for ``region`` to ``amount`` and round to cents."""
    return round(amount * (1 + tax_rate_for(region)), 2)
