"""Valid value / record generation from a JSON Schema subset."""
from __future__ import annotations

import math
import random
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import synth
from .schema import (
    ISO_CURRENCIES,
    SchemaError,
    bounds,
    is_valid,
    load_schema,
    merge_all_of,
    resolve,
    schema_types,
    string_from_pattern,
    validate,
)
from .synth import Scenario, rng_for

_WORDS = ["alpha", "bravo", "cedar", "delta", "ember", "falcon", "garnet", "harbor", "indigo", "juniper",
          "kepler", "lumen", "maple", "nova", "onyx", "prairie", "quartz", "raven", "sierra", "tundra"]
MONEY_HINTS = ("amount", "price", "total", "cost", "fee", "tax", "balance", "salary", "wage", "payment",
               "subtotal", "net", "gross", "value")


def is_money_field(name: str | None, schema: dict[str, Any]) -> bool:
    if schema.get("format") in ("currency", "money") and "string" not in schema_types(schema):
        return True
    n = (name or "").lower()
    return "number" in schema_types(schema) and any(h in n for h in MONEY_HINTS)


class ValueGenerator:
    """Produces schema-valid values. ``name`` hints (email, name, city, …) add realism when compatible."""

    def __init__(self, schema: dict[str, Any], seed: int | str | None = 0, optional_rate: float = 0.7) -> None:
        self.root = load_schema(schema)
        self.seed = seed
        self.optional_rate = optional_rate

    # -------------------------------------------------------------------------------------
    def record(self, index: int = 0, attempts: int = 25) -> Any:
        last: list[str] = []
        for a in range(attempts):
            rng = rng_for(self.seed, "record", index, a)
            value = self.value(self.root, rng, name=None, depth=0)
            last = validate(value, self.root)
            if not last:
                return value
        raise SchemaError("could not generate a valid record: " + "; ".join(last[:3]))

    def records(self, n: int) -> list[Any]:
        return [self.record(i) for i in range(n)]

    # -------------------------------------------------------------------------------------
    def value(self, schema: Any, rng: random.Random, name: str | None = None, depth: int = 0) -> Any:
        s = merge_all_of(resolve(schema, self.root), self.root)
        if depth > 12:
            return None
        if "const" in s:
            return s["const"]
        if "enum" in s:
            return rng.choice(s["enum"])
        if "anyOf" in s or "oneOf" in s:
            branches = list(s.get("anyOf") or s.get("oneOf"))
            rng.shuffle(branches)
            base = {k: v for k, v in s.items() if k not in ("anyOf", "oneOf")}
            for b in branches:
                cand = self.value({**base, **resolve(b, self.root)}, rng, name, depth + 1)
                if is_valid(cand, s, self.root):
                    return cand
            return self.value({**base, **resolve(branches[0], self.root)}, rng, name, depth + 1)
        types = [t for t in schema_types(s) if t != "null"] or (["null"] if "null" in schema_types(s) else ["string"])
        t = types[0] if len(types) == 1 else rng.choice(types)
        return getattr(self, f"_gen_{t}")(s, rng, name, depth)

    def _gen_null(self, s: dict, rng: random.Random, name: str | None, depth: int) -> None:
        return None

    def _gen_boolean(self, s: dict, rng: random.Random, name: str | None, depth: int) -> bool:
        return rng.random() < 0.5

    def _gen_integer(self, s: dict, rng: random.Random, name: str | None, depth: int) -> int:
        lo_i, hi_i = int_range(s)
        if lo_i > hi_i:
            raise SchemaError(f"empty integer range for {name or 'value'}")
        mo = s.get("multipleOf")
        if mo and float(mo).is_integer() and mo > 0:
            mo = int(mo)
            first = math.ceil(lo_i / mo) * mo
            count = (hi_i - first) // mo
            if count < 0:
                raise SchemaError(f"no multiple of {mo} in range for {name or 'value'}")
            return first + mo * rng.randint(0, count)
        return rng.randint(lo_i, hi_i)

    def _gen_number(self, s: dict, rng: random.Random, name: str | None, depth: int) -> float:
        lo, lo_x, hi, hi_x = bounds(s)
        money = is_money_field(name, s)
        if lo is None:
            lo = 0.0 if (money or hi is None or hi > 0) else hi - 1000
        if hi is None:
            hi = lo + (5000 if money else 1000)
        if lo > hi or (lo == hi and (lo_x or hi_x)):
            raise SchemaError(f"empty numeric range ({lo}, {hi}) for {name or 'value'}")
        mo = s.get("multipleOf") or (0.01 if money else None)
        span = hi - lo
        digits = 2 if span >= 0.1 else max(2, min(10, -math.floor(math.log10(span)) + 2)) if span > 0 else 2
        for _ in range(50):
            v = rng.uniform(lo, hi)
            if mo:
                v = round(round(v / mo) * mo, 10)
                if mo == 0.01:
                    v = round(v, 2)
            else:
                v = round(v, digits)
            if (v > lo or (not lo_x and v == lo)) and (v < hi or (not hi_x and v == hi)):
                return v
        raise SchemaError(f"cannot generate a number in ({lo}, {hi}) for {name or 'value'}")

    def _gen_string(self, s: dict, rng: random.Random, name: str | None, depth: int) -> str:
        lo = int(s.get("minLength", 0))
        hi = s.get("maxLength")
        fmt = s.get("format")
        if "pattern" in s:
            return string_from_pattern(s["pattern"], rng, lo, hi)
        if fmt:
            v = format_value(fmt, rng)
            if v is not None:
                return v
        hinted = hinted_string(name, rng)
        if hinted is not None and len(hinted) >= lo and (hi is None or len(hinted) <= hi):
            return hinted
        target_hi = hi if hi is not None else max(lo, 12)
        target_lo = min(max(lo, 3 if hi is None or hi >= 3 else lo), target_hi)
        n = rng.randint(target_lo, target_hi)
        words: list[str] = []
        while len(" ".join(words)) < n:
            words.append(rng.choice(_WORDS))
        text = " ".join(words)[:n]
        if text.endswith(" "):
            text = text[:-1] + "x"
        return text

    def _gen_array(self, s: dict, rng: random.Random, name: str | None, depth: int) -> list:
        max_items = s.get("maxItems")
        default_lo = 0 if max_items == 0 else 1
        lo = int(s.get("minItems", default_lo))
        hi = int(max_items) if max_items is not None else lo + 2
        if lo > hi:
            raise SchemaError(f"empty array length range [{lo}, {hi}] for {name or 'value'}")
        n = rng.randint(lo, hi)
        items = s.get("items", {})
        out: list = []
        tries = 0
        while len(out) < n and tries < n * 20:
            tries += 1
            v = self.value(items, rng, name[:-1] if name and name.endswith("s") else name, depth + 1)
            if s.get("uniqueItems") and v in out:
                continue
            out.append(v)
        return out

    def _gen_object(self, s: dict, rng: random.Random, name: str | None, depth: int) -> dict:
        req = set(s.get("required", []))
        props = s.get("properties", {})
        min_p = int(s.get("minProperties", 0))
        max_p = s.get("maxProperties")
        out: dict[str, Any] = {}
        optional_skipped: list[tuple[str, Any]] = []
        for prop, sub in props.items():
            if prop in req:
                out[prop] = self.value(sub, rng, prop, depth + 1)
            elif rng.random() < self.optional_rate:
                if max_p is None or len(out) + len(req - set(out)) < int(max_p):
                    out[prop] = self.value(sub, rng, prop, depth + 1)
            else:
                optional_skipped.append((prop, sub))
        for prop in req - set(out):  # required but undeclared
            out[prop] = self.value(s.get("additionalProperties") if isinstance(s.get("additionalProperties"), dict) else {},
                                   rng, prop, depth + 1)
        for prop, sub in optional_skipped:
            if len(out) >= min_p:
                break
            if max_p is not None and len(out) >= int(max_p):
                break
            out[prop] = self.value(sub, rng, prop, depth + 1)
        return out


def int_range(s: dict[str, Any]) -> tuple[int, int]:
    """Inclusive integer range implied by the schema's bounds (defaults: 0..1000)."""
    lo, lo_x, hi, hi_x = bounds(s)
    lo_i = None if lo is None else (math.floor(lo) + 1 if lo_x else math.ceil(lo))
    hi_i = None if hi is None else (math.ceil(hi) - 1 if hi_x else math.floor(hi))
    if lo_i is None and hi_i is None:
        return 0, 1000
    if lo_i is None:
        assert hi_i is not None
        return (hi_i - 1000 if hi_i < 0 else 0), hi_i
    if hi_i is None:
        return lo_i, lo_i + 1000
    return lo_i, hi_i


def format_value(fmt: str, rng: random.Random) -> str | None:
    base = date(2024, 1, 1)
    if fmt == "date":
        return (base + timedelta(days=rng.randint(0, 730))).isoformat()
    if fmt == "date-time":
        dt = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=rng.randint(0, 730 * 86400))
        return dt.isoformat().replace("+00:00", "Z")
    if fmt == "time":
        return f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}"
    if fmt == "email":
        return synth.email_for(synth.person_name(rng), rng)
    if fmt == "uuid":
        return str(uuid.UUID(int=rng.getrandbits(128), version=4))
    if fmt == "uri":
        return f"https://{rng.choice(['example.com', 'example.org', 'app.test'])}/{rng.choice(_WORDS)}/{rng.randint(1, 999)}"
    if fmt == "ipv4":
        return f"192.0.2.{rng.randint(1, 254)}"  # TEST-NET-1 (RFC 5737)
    if fmt == "currency":
        return rng.choice(sorted(ISO_CURRENCIES & set(synth.CURRENCIES)))
    return None


def hinted_string(name: str | None, rng: random.Random) -> str | None:
    n = (name or "").lower()
    if not n:
        return None
    if "email" in n:
        return synth.email_for(synth.person_name(rng), rng)
    if n in ("name", "full_name", "fullname", "customer_name", "employee_name", "contact", "contact_name"):
        return synth.person_name(rng)
    if "company" in n or "vendor" in n or "supplier" in n or n in ("merchant", "organization"):
        return synth.company_name(rng)
    if "first" in n and "name" in n:
        return rng.choice(synth.FIRST_NAMES)
    if "last" in n and "name" in n:
        return rng.choice(synth.LAST_NAMES)
    if "city" in n:
        return rng.choice(synth.CITIES)
    if "address" in n or "street" in n:
        return synth.address(rng)
    if "phone" in n:
        return f"+1-555-01{rng.randint(0, 99):02d}"  # 555-01xx is reserved for fiction
    if n in ("country", "country_code"):
        return rng.choice(["US", "DE", "FR", "GB", "NL", "SE", "JP", "CA"])
    if "currency" in n:
        return rng.choice(synth.CURRENCIES)
    if "description" in n or "memo" in n or "note" in n:
        return rng.choice(synth.PRODUCTS)
    if n.endswith("_id") or n == "id":
        return f"{n.split('_')[0][:3].upper() or 'ID'}-{rng.randint(1000, 9999)}"
    if "tax" in n and "id" in n:
        return synth.fake_tax_id(rng)
    return None


def generate_valid(schema: dict[str, Any] | str, n: int = 10, seed: int | str | None = 0) -> list[Scenario]:
    gen = ValueGenerator(schema, seed=seed)
    return [Scenario(id=f"valid-{i + 1:03d}", kind="valid", category="valid", input=rec,
                     expected={"valid": True}, description="schema-valid baseline record", tags=["valid"], seed=seed)
            for i, rec in enumerate(gen.records(n))]
