"""Token, latency and cost accounting with a configurable price table.

Prices are USD per one million tokens. The built-in table only has a ``default`` row
(a mid-range hosted model); pass ``--prices prices.json`` to use your real contract
prices. Unknown models fall back to ``default``.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

DEFAULT_PRICES: dict[str, dict[str, float]] = {"default": {"input": 3.0, "output": 15.0}}
# Estimated wall time of a distilled function call (regex + arithmetic), in milliseconds.
DISTILLED_LATENCY_MS = 0.05


def _price_val(value: Any, model: str, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"price {field_name!r} for {model!r} must be a non-negative number")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"price {field_name!r} for {model!r} must be a non-negative number") from exc
    if not math.isfinite(num) or num < 0:
        raise ValueError(f"price {field_name!r} for {model!r} must be a finite non-negative number")
    return num


def load_prices(path: str | Path | None) -> dict[str, dict[str, float]]:
    prices = {k: dict(v) for k, v in DEFAULT_PRICES.items()}
    if path is None:
        return prices
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("price table must be a JSON object of {model: {input, output}}")
    for model, row in data.items():
        if model.startswith("_"):
            continue  # comments
        if not isinstance(row, dict) or not {"input", "output"} <= set(row):
            raise ValueError(f"price row for {model!r} needs 'input' and 'output' (USD per 1M tokens)")
        prices[model] = {"input": _price_val(row["input"], model, "input"),
                         "output": _price_val(row["output"], model, "output")}
    return prices


def price_for(prices: dict[str, dict[str, float]], model: str) -> dict[str, float]:
    return prices.get(model) or prices.get("default") or {"input": 0.0, "output": 0.0}


@dataclass
class Usage:
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0

    def add(self, other: "Usage") -> None:
        self.calls += other.calls
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out
        self.latency_ms += other.latency_ms
        self.cost_usd += other.cost_usd

    def to_dict(self) -> dict[str, Any]:
        return {"calls": self.calls, "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                "latency_ms": round(self.latency_ms, 2), "cost_usd": round(self.cost_usd, 6)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Usage":
        return cls(int(d.get("calls", 0)), int(d.get("tokens_in", 0)), int(d.get("tokens_out", 0)),
                   float(d.get("latency_ms", 0.0)), float(d.get("cost_usd", 0.0)))


def usage_of(examples: Iterable[Any], prices: dict[str, dict[str, float]]) -> Usage:
    u = Usage()
    for ex in examples:
        p = price_for(prices, ex.model)
        u.calls += 1
        u.tokens_in += ex.tokens_in
        u.tokens_out += ex.tokens_out
        u.latency_ms += ex.latency_ms
        u.cost_usd += (ex.tokens_in * p["input"] + ex.tokens_out * p["output"]) / 1_000_000
    return u


@dataclass
class Savings:
    before: Usage = field(default_factory=Usage)
    after: Usage = field(default_factory=Usage)

    @property
    def saved(self) -> Usage:
        b, a = self.before, self.after
        return Usage(b.calls - a.calls, b.tokens_in - a.tokens_in, b.tokens_out - a.tokens_out,
                     b.latency_ms - a.latency_ms, b.cost_usd - a.cost_usd)

    def per_1k_calls_usd(self) -> float:
        return self.saved.cost_usd / self.before.calls * 1000 if self.before.calls else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"before": self.before.to_dict(), "after": self.after.to_dict(), "saved": self.saved.to_dict(),
                "saved_per_1k_calls_usd": round(self.per_1k_calls_usd(), 6)}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Savings":
        return cls(Usage.from_dict(d.get("before", {})), Usage.from_dict(d.get("after", {})))


def site_savings(examples: list[Any], replaced: bool, coverage: float, prices: dict[str, dict[str, float]]) -> Savings:
    """Before/after for one call-site. ``coverage`` is the share of calls the function answers."""
    before = usage_of(examples, prices)
    if not replaced:
        return Savings(before, Usage(**before.__dict__))
    kept = round(before.calls * (1 - coverage))
    frac = kept / before.calls if before.calls else 0.0
    after = Usage(kept, round(before.tokens_in * frac), round(before.tokens_out * frac),
                  before.latency_ms * frac + DISTILLED_LATENCY_MS * (before.calls - kept), before.cost_usd * frac)
    return Savings(before, after)
