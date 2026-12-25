"""Seeded randomness, the scenario record, and synthetic (non-PII) identity helpers."""
from __future__ import annotations

import hashlib
import random
import string
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any


def rng_for(seed: int | str | None, *labels: Any) -> random.Random:
    """A random.Random whose stream depends only on ``seed`` and ``labels``.

    Sub-streams keep generators independent: adding a new field or anomaly type does not
    shift the values generated for the others.
    """
    key = "\x1f".join([str(seed if seed is not None else 0), *map(str, labels)])
    return random.Random(int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big"))


def money(value: float | Decimal | str) -> float:
    """Round half-up to cents (banking-style rounding is a separate edge case)."""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


@dataclass
class Scenario:
    id: str
    kind: str                     # baseline | valid | edge | anomaly | prompt | combination | mutant
    category: str
    input: Any
    expected: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    tags: list[str] = field(default_factory=list)
    seed: int | str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "kind": self.kind, "category": self.category,
                             "description": self.description, "input": self.input, "expected": self.expected,
                             "tags": self.tags, "seed": self.seed}
        if self.meta:
            d["meta"] = self.meta
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Scenario":
        return cls(id=str(d.get("id", "")), kind=str(d.get("kind", "scenario")), category=str(d.get("category", "")),
                   input=d.get("input"), expected=dict(d.get("expected") or {}), description=str(d.get("description", "")),
                   tags=list(d.get("tags") or []), seed=d.get("seed"), meta=dict(d.get("meta") or {}))


# --------------------------------------------------------------------------------------
# synthetic identities: generic word lists, reserved domains, explicitly fake identifiers
# --------------------------------------------------------------------------------------
FIRST_NAMES = ["Avery", "Jordan", "Riley", "Casey", "Morgan", "Quinn", "Rowan", "Sasha", "Taylor", "Emery",
               "Noa", "Kai", "Elif", "Mateo", "Priya", "Lin", "Amara", "Jonas", "Ines", "Tomasz", "Yuki", "Omar",
               "Leila", "Bruno", "Freya", "Dario", "Hana", "Kofi", "Mira", "Arjun"]
LAST_NAMES = ["Abernathy", "Brightwater", "Calloway", "Dunmore", "Ellery", "Fairbanks", "Greenholt", "Hollis",
              "Ingram", "Jessup", "Kettering", "Larkspur", "Merriweather", "Northcott", "Oakridge", "Pembroke",
              "Quillfeather", "Ravensworth", "Stonebridge", "Thistlewood", "Underhill", "Vantongeren", "Whitlock",
              "Yardley", "Zielinski", "Okonkwo-Hart", "Delacroix-Moe", "Haverford", "Ashdown", "Birchall"]
COMPANY_A = ["Northwind", "Bluefin", "Copperleaf", "Ironvale", "Silverline", "Brightpath", "Oakmont", "Redstone",
             "Clearwater", "Summit", "Pinecrest", "Harborview", "Stonegate", "Riverbend", "Granite", "Lumen",
             "Meridian", "Tidewater", "Foxglove", "Kestrel"]
COMPANY_B = ["Fabrication", "Logistics", "Analytics", "Supply", "Consulting", "Foods", "Textiles", "Robotics",
             "Paper Co", "Freight", "Labs", "Energy", "Packaging", "Hardware", "Media", "Office Supply"]
COMPANY_SUFFIX = ["LLC", "Ltd", "GmbH", "Inc", "S.A.", "BV", "Pty Ltd", "AB"]
STREETS = ["Maple", "Harbor", "Mill", "Station", "Orchard", "Quarry", "Lantern", "Canal", "Elm", "Foundry"]
CITIES = ["Springfield", "Riverton", "Lakeside", "Fairview", "Kingsport", "Westbrook", "Ashford", "Millbrook"]
CURRENCIES = ["USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "SEK"]
FX_TO_USD = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "JPY": 0.0067, "CHF": 1.12, "CAD": 0.73, "AUD": 0.66, "SEK": 0.095}
PRODUCTS = ["Steel bracket", "Packing tape", "Thermal labels", "Office chair", "LED panel", "Shipping pallet",
            "Printer toner", "Safety gloves", "Copy paper A4", "USB-C cable", "Cleaning service", "Cloud hosting",
            "Consulting hour", "Forklift rental", "Coffee beans 1kg", "Laptop stand"]


def person_name(rng: random.Random) -> str:
    return f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"


def company_name(rng: random.Random) -> str:
    return f"{rng.choice(COMPANY_A)} {rng.choice(COMPANY_B)} {rng.choice(COMPANY_SUFFIX)}"


def email_for(name: str, rng: random.Random, domain: str | None = None) -> str:
    local = "".join(ch for ch in name.lower().replace(" ", ".") if ch.isalnum() or ch == ".")
    return f"{local}@{domain or rng.choice(['example.com', 'example.org', 'mail.test'])}"


def address(rng: random.Random) -> str:
    return f"{rng.randint(1, 999)} {rng.choice(STREETS)} St, {rng.choice(CITIES)}"


def fake_tax_id(rng: random.Random) -> str:
    """Synthetic tax id, prefixed so it can never be mistaken for a real one."""
    return f"TEST-TIN-{rng.randint(10, 99)}-{rng.randint(1000000, 9999999)}"


def fake_account(rng: random.Random) -> str:
    return f"TEST-ACCT-{''.join(rng.choice(string.digits) for _ in range(10))}"


def iso(d: date) -> str:
    return d.isoformat()


def business_day(d: date) -> date:
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def random_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, max(0, (end - start).days)))
