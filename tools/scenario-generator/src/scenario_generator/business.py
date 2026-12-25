"""Business scenario packs: realistic, internally consistent synthetic data with labelled anomalies.

Every pack has three parts:

* ``baseline(world, rng, i)`` builds one clean, self-contained case (document + the context needed to judge it);
* ``inject[label](case, world, rng)`` plants exactly one anomaly and returns details about it;
* ``detect(case)`` is a reference detector that re-derives every invariant from scratch.

Generation is self-verifying: a baseline must produce no flags and an anomalous case must produce exactly its
label, otherwise the case is regenerated. Labels can therefore be trusted as ground truth.
All names, ids, tax ids and account numbers are synthetic (``TEST-…``, ``example.com``).
"""
from __future__ import annotations

import copy
import random
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable

from . import synth
from .synth import Scenario, business_day, iso, money, random_date, rng_for

AS_OF = date(2024, 12, 31)
TOL = 0.005
MIN_WAGE = 7.25
TAX_BY_COUNTRY = {"US": 0.07, "DE": 0.19, "FR": 0.20, "GB": 0.20, "NL": 0.21}
CURRENCY_BY_COUNTRY = {"US": "USD", "DE": "EUR", "FR": "EUR", "GB": "GBP", "NL": "EUR"}


def _d(x: Any) -> date:
    return date.fromisoformat(x) if isinstance(x, str) else x


def _r2(x: float) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _neq(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) > TOL


# --------------------------------------------------------------------------------------
# world: a consistent cast of entities per seed
# --------------------------------------------------------------------------------------
@dataclass
class World:
    seed: Any
    vendors: list[dict] = field(default_factory=list)
    customers: list[dict] = field(default_factory=list)
    employees: list[dict] = field(default_factory=list)
    catalog: dict[str, dict] = field(default_factory=dict)
    policy: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def build(cls, seed: Any) -> "World":
        rng = rng_for(seed, "world")
        w = cls(seed)
        names: set[str] = set()
        def unique(make: Callable[[], str]) -> str:
            for _ in range(100):
                v = make()
                if v not in names:
                    names.add(v)
                    return v
            raise RuntimeError("name space exhausted")
        for i in range(8):
            country = rng.choice(list(TAX_BY_COUNTRY))
            w.vendors.append({"id": f"V-{100 + i}", "name": unique(lambda: synth.company_name(rng)), "country": country,
                              "currency": CURRENCY_BY_COUNTRY[country], "tax_id": synth.fake_tax_id(rng),
                              "terms_days": rng.choice([15, 30, 45, 60]),
                              "bank_account": synth.fake_account(rng)})
        for i in range(8):
            name = unique(lambda: synth.company_name(rng))
            w.customers.append({"id": f"C-{200 + i}", "name": name,
                                "email": f"ap@{re.sub(r'[^a-z]', '', name.lower())[:16]}.example.com",
                                "credit_limit": rng.randrange(10_000, 60_000, 1000), "terms_days": 30})
        for i in range(8):
            hourly = i % 2 == 0
            e = {"id": f"E-{300 + i}", "name": unique(lambda: synth.person_name(rng)),
                 "type": "hourly" if hourly else "salaried", "status": "active",
                 "tax_rate": round(rng.uniform(0.12, 0.30), 2), "benefits_deduction": float(rng.choice([0, 45, 90, 145, 210])),
                 "overtime_eligible": hourly}
            if hourly:
                e["hourly_rate"] = round(rng.uniform(16, 58), 2)
            else:
                e["annual_salary"] = float(rng.randrange(45_000, 150_000, 500))
            w.employees.append(e)
        for i, prod in enumerate(synth.PRODUCTS[:12]):
            w.catalog[f"SKU-{1000 + i}"] = {"name": prod, "unit_price": round(rng.uniform(2, 400), 2),
                                            "on_hand": rng.randint(50, 500), "reserved": rng.randint(0, 20),
                                            "reorder_point": rng.randint(10, 40)}
        w.policy = {"currency": "USD", "meal_daily_limit": 75.0, "lodging_nightly_limit": 250.0,
                    "receipt_required_over": 25.0, "alcohol_reimbursable": False,
                    "allowed_categories": ["meals", "lodging", "airfare", "ground_transport", "office_supplies"]}
        return w


# ======================================================================================
# AP / invoices
# ======================================================================================
def _ap_recompute(inv: dict) -> None:
    for ln in inv["lines"]:
        ln["amount"] = _r2(ln["qty"] * ln["unit_price"])
    inv["subtotal"] = _r2(sum(ln["amount"] for ln in inv["lines"]))
    inv["tax"] = _r2(inv["subtotal"] * inv["tax_rate"])
    inv["total"] = _r2(inv["subtotal"] + inv["tax"])


def ap_baseline(w: World, rng: random.Random, i: int) -> dict:
    v = copy.deepcopy(rng.choice(w.vendors))
    v.pop("bank_account", None)
    d = business_day(random_date(rng, date(2024, 10, 1), date(2024, 12, 18)))
    lines = []
    for sku in rng.sample(sorted(w.catalog), rng.randint(1, 4)):
        c = w.catalog[sku]
        lines.append({"sku": sku, "description": c["name"], "qty": rng.randint(1, 20), "unit_price": c["unit_price"]})
    inv = {"doc_type": "invoice", "invoice_number": f"INV-{20000 + i * 37 + rng.randint(0, 30)}", "vendor_id": v["id"],
           "vendor_name": v["name"], "tax_id": v["tax_id"], "invoice_date": iso(d),
           "due_date": iso(d + timedelta(days=v["terms_days"])), "currency": v["currency"],
           "po_number": f"PO-{rng.randint(5000, 9999)}", "lines": lines, "tax_rate": TAX_BY_COUNTRY[v["country"]]}
    _ap_recompute(inv)
    recent = []
    for k in range(rng.randint(2, 3)):
        rd = d - timedelta(days=rng.randint(10, 80) + 30 * k)
        recent.append({"invoice_number": f"INV-{10000 + i * 41 + k * 7 + rng.randint(0, 6)}", "invoice_date": iso(rd),
                       "total": round(rng.uniform(80, 9000), 2), "currency": v["currency"]})
    return {"as_of": iso(AS_OF), "vendor": v, "invoice": inv, "recent_invoices": recent}


def _norm_inv_no(s: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(s).upper()).replace("INV", "").lstrip("0")


def ap_detect(c: dict) -> dict[str, Any]:
    inv, v = c["invoice"], c["vendor"]
    flags: dict[str, Any] = {}
    bad_lines = [i for i, ln in enumerate(inv["lines"]) if _neq(ln["qty"] * ln["unit_price"], ln["amount"])]
    if bad_lines:
        flags["line_amount_mismatch"] = {"lines": bad_lines}
    s = sum(ln["amount"] for ln in inv["lines"])
    if _neq(s, inv["subtotal"]):
        flags["line_sum_mismatch"] = {"sum_of_lines": _r2(s), "subtotal": inv["subtotal"]}
    if _neq(_r2(inv["subtotal"] * inv["tax_rate"]), inv["tax"]):
        flags["tax_miscalculated"] = {"expected_tax": _r2(inv["subtotal"] * inv["tax_rate"]), "tax": inv["tax"]}
    if _neq(inv["subtotal"] + inv["tax"], inv["total"]):
        flags["total_mismatch"] = {"expected_total": _r2(inv["subtotal"] + inv["tax"]), "total": inv["total"]}
    if not inv.get("tax_id"):
        flags["missing_tax_id"] = {}
    if inv["currency"] != v["currency"]:
        flags["foreign_currency"] = {"invoice_currency": inv["currency"], "vendor_currency": v["currency"]}
    for r in c.get("recent_invoices", []):
        if r["invoice_number"] == inv["invoice_number"]:
            flags["duplicate_invoice"] = {"matches": r["invoice_number"]}
        elif _norm_inv_no(r["invoice_number"]) == _norm_inv_no(inv["invoice_number"]) or (
                r["invoice_date"] == inv["invoice_date"] and not _neq(r["total"], inv["total"])):
            flags["near_duplicate_invoice"] = {"matches": r["invoice_number"]}
    if inv.get("doc_type") == "credit_memo":
        flags["credit_memo"] = {"references": inv.get("references")}
    elif inv["total"] < 0:
        flags["negative_total"] = {"total": inv["total"]}
    if _d(inv["due_date"]) < _d(inv["invoice_date"]):
        flags["due_before_invoice"] = {}
    if _d(inv["invoice_date"]) > _d(c["as_of"]):
        flags["future_dated"] = {"invoice_date": inv["invoice_date"]}
    return flags


def _ap_dup(c: dict, w: World, rng: random.Random) -> dict:
    inv, r = c["invoice"], c["recent_invoices"][0]
    r.update(invoice_number=inv["invoice_number"], invoice_date=inv["invoice_date"], total=inv["total"])
    return {"original": r["invoice_number"], "note": "same vendor, number, date and amount submitted twice"}


def _ap_near_dup(c: dict, w: World, rng: random.Random) -> dict:
    inv, r = c["invoice"], c["recent_invoices"][0]
    digits = inv["invoice_number"].split("-")[-1]
    r.update(invoice_number=rng.choice([f"INV{digits}", f"inv-{digits}", f"INV-0{digits}", f"INV {digits}"]),
             invoice_date=inv["invoice_date"], total=inv["total"])
    return {"original": r["invoice_number"], "note": "same invoice re-keyed with a different number format"}


def _ap_total(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    delta = rng.choice([0.01, 0.1, 1.0, 9.0, 10.0, 100.0, -0.01, -1.0, -50.0])
    inv["total"] = _r2(inv["total"] + delta)
    return {"delta": delta}


def _ap_line_sum(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    if len(inv["lines"]) < 2:
        sku = next(s for s in sorted(w.catalog) if s not in {ln["sku"] for ln in inv["lines"]})
        inv["lines"].append({"sku": sku, "description": w.catalog[sku]["name"], "qty": 1,
                             "unit_price": w.catalog[sku]["unit_price"]})
        _ap_recompute(inv)
    dropped = inv["lines"].pop(rng.randrange(len(inv["lines"])))
    return {"missing_line": dropped["sku"], "note": "header totals include a line that is not on the invoice"}


def _ap_line_amount(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    i = rng.randrange(len(inv["lines"]))
    ln = inv["lines"][i]
    _ap_recompute(inv)
    ln["amount"] = _r2(ln["amount"] + rng.choice([1.0, 10.0, -5.0, 0.5]) * max(1, ln["qty"] // 3))
    inv["subtotal"] = _r2(sum(x["amount"] for x in inv["lines"]))
    inv["tax"] = _r2(inv["subtotal"] * inv["tax_rate"])
    inv["total"] = _r2(inv["subtotal"] + inv["tax"])
    return {"line": i}


def _ap_tax(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    wrong = rng.choice([r for r in (0.0, 0.05, 0.10, 0.16, 0.25) if abs(r - inv["tax_rate"]) > 0.001])
    inv["tax"] = _r2(inv["subtotal"] * wrong)
    inv["total"] = _r2(inv["subtotal"] + inv["tax"])
    return {"applied_rate": wrong, "expected_rate": inv["tax_rate"]}


def _ap_fx(c: dict, w: World, rng: random.Random) -> dict:
    inv, v = c["invoice"], c["vendor"]
    cur = rng.choice([x for x in ("CHF", "SEK", "CAD", "AUD", "JPY") if x != v["currency"]])
    rate = synth.FX_TO_USD[v["currency"]] / synth.FX_TO_USD[cur]
    for ln in inv["lines"]:
        ln["unit_price"] = _r2(ln["unit_price"] * rate)
    inv["currency"] = cur
    _ap_recompute(inv)
    return {"currency": cur, "fx_rate_to_vendor_currency": round(1 / rate, 6)}


def _ap_credit(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    inv["doc_type"] = "credit_memo"
    inv["invoice_number"] = inv["invoice_number"].replace("INV", "CM")
    inv["references"] = c["recent_invoices"][0]["invoice_number"]
    for ln in inv["lines"]:
        ln["qty"] = -abs(ln["qty"])
    _ap_recompute(inv)
    return {"references": inv["references"], "note": "negative amounts that reduce the payable"}


def _ap_missing_tax(c: dict, w: World, rng: random.Random) -> dict:
    c["invoice"]["tax_id"] = rng.choice(["", None])
    return {}


def _ap_negative(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    for ln in inv["lines"]:
        ln["qty"] = -abs(ln["qty"])
    _ap_recompute(inv)
    return {"note": "negative invoice that is not marked as a credit memo"}


def _ap_due(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    inv["due_date"] = iso(_d(inv["invoice_date"]) - timedelta(days=rng.randint(1, 30)))
    return {}


def _ap_future(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["invoice"]
    d = _d(c["as_of"]) + timedelta(days=rng.randint(5, 60))
    terms = (_d(inv["due_date"]) - _d(inv["invoice_date"])).days
    inv["invoice_date"], inv["due_date"] = iso(d), iso(d + timedelta(days=terms))
    return {}


# ======================================================================================
# AR / customers
# ======================================================================================
def _ar_balance(c: dict) -> float:
    return _r2(sum(i["amount"] - i["paid"] for i in c["open_invoices"]))


def ar_baseline(w: World, rng: random.Random, i: int) -> dict:
    cust = copy.deepcopy(rng.choice(w.customers))
    invoices, payments = [], []
    for k in range(rng.randint(2, 5)):
        d = AS_OF - timedelta(days=rng.randint(0, 75))
        amt = round(rng.uniform(150, 2500), 2)
        paid = 0.0 if k == 0 or rng.random() < 0.5 else _r2(amt * rng.choice([0.25, 0.5, 1.0]))
        number = f"AR-{30000 + i * 53 + k}"
        invoices.append({"invoice_number": number, "invoice_date": iso(d),
                         "due_date": iso(d + timedelta(days=cust["terms_days"])), "amount": amt, "paid": paid})
        if paid:
            payments.append({"payment_id": f"PMT-{40000 + i * 53 + k}",
                             "date": iso(min(AS_OF, d + timedelta(days=rng.randint(5, 25)))), "amount": paid,
                             "applied_to": number})
    c = {"as_of": iso(AS_OF), "customer": cust, "open_invoices": invoices, "payments": payments,
         "existing_customers": [{"id": x["id"], "name": x["name"], "email": x["email"]}
                                for x in w.customers if x["id"] != cust["id"]][:4]}
    c["statement_balance"] = _ar_balance(c)
    if c["statement_balance"] >= cust["credit_limit"]:
        cust["credit_limit"] = float(int(c["statement_balance"] // 1000 + 2) * 1000)
    return c


_SUFFIX = re.compile(r"\b(llc|ltd|gmbh|inc|s\.?a\.?|bv|pty|ab|co|corp|company)\b\.?", re.I)


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _SUFFIX.sub("", s.lower()))


def ar_detect(c: dict) -> dict[str, Any]:
    flags: dict[str, Any] = {}
    cust = c["customer"]
    bal = _ar_balance(c)
    if _neq(bal, c["statement_balance"]):
        flags["balance_mismatch"] = {"computed": bal, "statement": c["statement_balance"]}
    if bal > cust["credit_limit"]:
        flags["over_credit_limit"] = {"balance": bal, "credit_limit": cust["credit_limit"]}
    numbers = {i["invoice_number"]: i for i in c["open_invoices"]}
    applied: dict[str, float] = {}
    for p in c["payments"]:
        if p.get("applied_to") not in numbers:
            flags.setdefault("unapplied_payment", {"payments": []})["payments"].append(p["payment_id"])
        else:
            applied[p["applied_to"]] = applied.get(p["applied_to"], 0) + p["amount"]
    over = [n for n, inv in numbers.items() if inv["paid"] - inv["amount"] > TOL or applied.get(n, 0) - inv["amount"] > TOL]
    if over:
        flags["overpayment"] = {"invoices": over}
    as_of = _d(c["as_of"])
    old = [i["invoice_number"] for i in c["open_invoices"]
           if i["amount"] - i["paid"] > TOL and (as_of - _d(i["due_date"])).days > 90]
    if old:
        flags["overdue_90"] = {"invoices": old}
    for other in c.get("existing_customers", []):
        if _norm_name(other["name"]) == _norm_name(cust["name"]) or other.get("email", "").lower() == cust["email"].lower():
            flags["duplicate_customer"] = {"existing": other["id"]}
    return flags


def _ar_credit(c: dict, w: World, rng: random.Random) -> dict:
    bal = c["statement_balance"]
    c["customer"]["credit_limit"] = float(max(0, int(bal * rng.uniform(0.3, 0.9)) // 100 * 100))
    return {"balance": bal, "credit_limit": c["customer"]["credit_limit"]}


def _ar_overpay(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["open_invoices"][0]
    extra = round(rng.uniform(5, 300), 2)
    pay = _r2(inv["amount"] + extra)
    inv["paid"] = pay
    c["payments"].append({"payment_id": "PMT-OVER-1", "date": c["as_of"], "amount": pay, "applied_to": inv["invoice_number"]})
    c["statement_balance"] = _ar_balance(c)
    return {"invoice": inv["invoice_number"], "excess": extra}


def _ar_unapplied(c: dict, w: World, rng: random.Random) -> dict:
    ref = rng.choice([None, "", f"AR-{rng.randint(90000, 99999)}"])
    c["payments"].append({"payment_id": "PMT-UNAPPLIED-1", "date": c["as_of"], "amount": round(rng.uniform(50, 900), 2),
                          "applied_to": ref})
    return {"applied_to": ref}


def _ar_overdue(c: dict, w: World, rng: random.Random) -> dict:
    inv = c["open_invoices"][0]
    d = AS_OF - timedelta(days=c["customer"]["terms_days"] + rng.randint(95, 200))
    inv.update(invoice_date=iso(d), due_date=iso(d + timedelta(days=c["customer"]["terms_days"])), paid=0.0)
    c["payments"] = [p for p in c["payments"] if p["applied_to"] != inv["invoice_number"]]
    c["statement_balance"] = _ar_balance(c)
    if c["statement_balance"] > c["customer"]["credit_limit"]:
        c["customer"]["credit_limit"] = float(int(c["statement_balance"] // 1000 + 2) * 1000)
    return {"invoice": inv["invoice_number"], "days_past_due": (AS_OF - _d(inv["due_date"])).days}


def _ar_dup_customer(c: dict, w: World, rng: random.Random) -> dict:
    name = c["customer"]["name"]
    base = _SUFFIX.sub("", name).strip(" .")
    variant = rng.choice([name.upper(), f"{base}, Inc.", f"{base} Ltd", name.replace(" ", "  ")])
    c["existing_customers"].append({"id": f"C-{rng.randint(900, 999)}", "name": variant,
                                    "email": f"billing@{rng.choice(['example.org', 'mail.test'])}"})
    return {"variant": variant}


def _ar_balance_mismatch(c: dict, w: World, rng: random.Random) -> dict:
    delta = rng.choice([0.01, 10.0, 100.0, -25.0])
    c["statement_balance"] = _r2(c["statement_balance"] + delta)
    return {"delta": delta}


# ======================================================================================
# bank reconciliation
# ======================================================================================
_BANK_DESC = {"receipt": "INCOMING TRANSFER", "payment": "OUTGOING PAYMENT", "card": "CARD SETTLEMENT"}


def bank_baseline(w: World, rng: random.Random, i: int) -> dict:
    book, bank, used = [], [], set()
    for k in range(rng.randint(6, 10)):
        while True:
            amt = round(rng.uniform(50, 9000), 2) * (1 if rng.random() < 0.5 else -1)
            cents = int(round(abs(amt) * 100))
            if amt not in used and len(set(str(cents))) > 2:
                used.add(amt)
                break
        d = business_day(date(2024, 12, 2) + timedelta(days=rng.randint(0, 22)))
        party = rng.choice(w.customers)["name"] if amt > 0 else rng.choice(w.vendors)["name"]
        ref = f"REF{i:03d}{k:02d}{rng.randint(100, 999)}"
        book.append({"id": f"BK-{i:03d}-{k:02d}", "date": iso(d), "amount": amt, "ref": ref,
                     "description": ("Receipt from " if amt > 0 else "Payment to ") + party})
        bank.append({"id": f"BNK-{i:03d}-{k:02d}", "date": iso(d + timedelta(days=rng.choice([0, 0, 1]))), "amount": amt,
                     "ref": ref, "description": f"{_BANK_DESC['receipt' if amt > 0 else 'payment']} {party.upper()}"})
    rng.shuffle(bank)
    return {"period_end": iso(AS_OF), "account": "TEST-ACCT-OPERATING", "book_entries": book, "bank_lines": bank}


def _cents(x: float) -> int:
    return int(round(x * 100))


def _is_adjacent_transposition(a: int, b: int) -> bool:
    if (a < 0) != (b < 0) or a == b:
        return False
    sa, sb = str(abs(a)), str(abs(b))
    if len(sa) != len(sb):
        return False
    diff = [k for k in range(len(sa)) if sa[k] != sb[k]]
    return len(diff) == 2 and diff[1] == diff[0] + 1 and sa[diff[0]] == sb[diff[1]] and sa[diff[1]] == sb[diff[0]]


def bank_detect(c: dict) -> dict[str, Any]:
    """Reference reconciliation: exact → timing → split → duplicates → near matches → leftovers."""
    flags: dict[str, Any] = {}
    book = list(c["book_entries"])
    bank = list(c["bank_lines"])
    open_book = {b["id"]: b for b in book}
    open_bank = {b["id"]: b for b in bank}
    matched_bank: list[dict] = []

    def take(bk: dict, bn: list[dict]) -> None:
        open_book.pop(bk["id"], None)
        for x in bn:
            open_bank.pop(x["id"], None)
            matched_bank.append(x)

    for window, label in ((3, None), (45, "timing_difference")):
        for bk in sorted(open_book.values(), key=lambda b: b["id"]):
            cands = [x for x in open_bank.values() if _cents(x["amount"]) == _cents(bk["amount"])
                     and abs((_d(x["date"]) - _d(bk["date"])).days) <= window]
            if cands:
                cands.sort(key=lambda x: (x.get("ref") != bk.get("ref"), abs((_d(x["date"]) - _d(bk["date"])).days)))
                if label:
                    flags.setdefault(label, []).append({"book": bk["id"], "bank": cands[0]["id"],
                                                        "days": (_d(cands[0]["date"]) - _d(bk["date"])).days})
                take(bk, [cands[0]])
    for bk in sorted(open_book.values(), key=lambda b: b["id"]):
        parts = [x for x in open_bank.values() if bk.get("ref") and x.get("ref") == bk["ref"]]
        if len(parts) >= 2 and sum(_cents(x["amount"]) for x in parts) == _cents(bk["amount"]):
            flags.setdefault("split_payment", []).append({"book": bk["id"], "bank": sorted(x["id"] for x in parts)})
            take(bk, parts)
    for x in sorted(open_bank.values(), key=lambda b: b["id"]):
        twin = next((m for m in matched_bank if _cents(m["amount"]) == _cents(x["amount"]) and m["date"] == x["date"]
                     and m["description"] == x["description"]), None)
        if twin:
            flags.setdefault("duplicate_bank_line", []).append({"bank": x["id"], "duplicate_of": twin["id"]})
            open_bank.pop(x["id"])
    for bk in sorted(open_book.values(), key=lambda b: b["id"]):
        for x in sorted(open_bank.values(), key=lambda b: b["id"]):
            same_ref = bool(bk.get("ref")) and x.get("ref") == bk.get("ref")
            near_date = abs((_d(x["date"]) - _d(bk["date"])).days) <= 5
            a, b = _cents(bk["amount"]), _cents(x["amount"])
            if (same_ref or near_date) and _is_adjacent_transposition(a, b):
                flags.setdefault("transposed_digits", []).append({"book": bk["id"], "bank": x["id"],
                                                                  "difference": (b - a) / 100})
            elif same_ref and a > 0 and 0 < a - b <= 5000:
                flags.setdefault("fee_deducted", []).append({"book": bk["id"], "bank": x["id"], "fee": (a - b) / 100})
            else:
                continue
            take(bk, [x])
            break
    if open_book:
        flags["missing_in_bank"] = sorted(open_book)
    if open_bank:
        flags["missing_in_book"] = sorted(open_bank)
    return flags


def _bank_line_for(c: dict, book_id: str) -> dict:
    ref = next(b["ref"] for b in c["book_entries"] if b["id"] == book_id)
    return next(x for x in c["bank_lines"] if x["ref"] == ref)


def _bank_transpose(c: dict, w: World, rng: random.Random) -> dict:
    amounts = {_cents(b["amount"]) for b in c["book_entries"]}
    for bk in rng.sample(c["book_entries"], len(c["book_entries"])):
        s = str(abs(_cents(bk["amount"])))
        spots = [k for k in range(len(s) - 1) if s[k] != s[k + 1] and not (k == 0 and s[1] == "0")]
        if not spots:
            continue
        k = rng.choice(spots)
        t = s[:k] + s[k + 1] + s[k] + s[k + 2:]
        new = int(t) * (1 if bk["amount"] > 0 else -1)
        if new in amounts:
            continue
        line = _bank_line_for(c, bk["id"])
        line["amount"] = new / 100
        return {"book": bk["id"], "bank": line["id"], "book_amount": bk["amount"], "bank_amount": line["amount"],
                "difference_divisible_by_9": (new - _cents(bk["amount"])) % 9 == 0}
    raise _Retry("no transposable amount")


def _bank_split(c: dict, w: World, rng: random.Random) -> dict:
    bk = max(c["book_entries"], key=lambda b: b["amount"])
    if bk["amount"] < 100:
        raise _Retry("no receipt large enough to split")
    line = _bank_line_for(c, bk["id"])
    total = _cents(bk["amount"])
    n = rng.choice([2, 3])
    cuts = sorted(rng.sample(range(1000, total - 1000), n - 1)) if total > 2000 * n else [total // 2]
    pieces = [b - a for a, b in zip([0, *cuts], [*cuts, total])]
    c["bank_lines"].remove(line)
    ids = []
    for k, p in enumerate(pieces):
        new = {**line, "id": f"{line['id']}-{k + 1}", "amount": p / 100,
               "date": iso(_d(line["date"]) + timedelta(days=k)),
               "description": line["description"] + f" PART {k + 1}/{len(pieces)}"}
        c["bank_lines"].append(new)
        ids.append(new["id"])
    return {"book": bk["id"], "bank": ids}


def _bank_timing(c: dict, w: World, rng: random.Random) -> dict:
    bk = rng.choice(c["book_entries"])
    bk["date"] = iso(date(2024, 12, rng.choice([30, 31])))
    line = _bank_line_for(c, bk["id"])
    line["date"] = iso(_d(bk["date"]) + timedelta(days=rng.randint(4, 7)))
    return {"book": bk["id"], "bank": line["id"], "note": "cleared after period end"}


def _bank_missing_in_bank(c: dict, w: World, rng: random.Random) -> dict:
    bk = rng.choice([b for b in c["book_entries"] if b["amount"] < 0] or c["book_entries"])
    c["bank_lines"].remove(_bank_line_for(c, bk["id"]))
    return {"book": bk["id"], "note": "outstanding cheque / payment not yet cleared"}


def _bank_missing_in_book(c: dict, w: World, rng: random.Random) -> dict:
    kind = rng.choice([("MONTHLY SERVICE FEE", -round(rng.uniform(5, 40), 2)), ("INTEREST CREDIT", round(rng.uniform(0.5, 20), 2)),
                       ("RETURNED ITEM CHARGE", -35.0)])
    line = {"id": "BNK-EXTRA-1", "date": iso(date(2024, 12, 31)), "amount": kind[1], "ref": "", "description": kind[0]}
    c["bank_lines"].append(line)
    return {"bank": line["id"], "description": kind[0]}


def _bank_dup(c: dict, w: World, rng: random.Random) -> dict:
    line = rng.choice(c["bank_lines"])
    c["bank_lines"].append({**line, "id": line["id"] + "-DUP"})
    return {"bank": line["id"] + "-DUP", "duplicate_of": line["id"]}


def _bank_fee(c: dict, w: World, rng: random.Random) -> dict:
    bk = max(c["book_entries"], key=lambda b: b["amount"])
    if bk["amount"] <= 60:
        raise _Retry("no receipt to deduct a fee from")
    line = _bank_line_for(c, bk["id"])
    fee = rng.choice([12.5, 15.0, 25.0, 35.0])
    line["amount"] = _r2(bk["amount"] - fee)
    return {"book": bk["id"], "bank": line["id"], "fee": fee}


# ======================================================================================
# payroll
# ======================================================================================
def _pay_recompute(c: dict, overtime_premium: bool = True) -> None:
    e, p = c["employee"], c["payslip"]
    if e["type"] == "hourly":
        mult = 1.5 if overtime_premium else 1.0
        p["gross"] = _r2(e["hourly_rate"] * p["regular_hours"] + e["hourly_rate"] * mult * p["overtime_hours"])
    else:
        p["gross"] = _r2(e["annual_salary"] / 26)
    p["tax"] = _r2(p["gross"] * e["tax_rate"])
    p["deductions"] = e["benefits_deduction"]
    p["net"] = _r2(p["gross"] - p["tax"] - p["deductions"])


def payroll_baseline(w: World, rng: random.Random, i: int) -> dict:
    e = copy.deepcopy(rng.choice(w.employees))
    start = date(2024, 9, 2) + timedelta(days=14 * rng.randint(0, 7))
    hourly = e["type"] == "hourly"
    p = {"employee_id": e["id"], "period_start": iso(start), "period_end": iso(start + timedelta(days=13)),
         "regular_hours": float(rng.choice([64, 72, 76, 80])) if hourly else 80.0,
         "overtime_hours": float(rng.choice([0, 0, 2, 4, 6.5])) if hourly else 0.0}
    c = {"employee": e, "payslip": p, "min_wage": MIN_WAGE,
         "previous_payslips": [{"period_start": iso(start - timedelta(days=14 * k)), "net": 0.0} for k in (1, 2)]}
    _pay_recompute(c)
    for prev in c["previous_payslips"]:
        prev["net"] = _r2(p["net"] * rng.uniform(0.9, 1.1))
    if p["net"] <= 0:
        raise _Retry("non-positive net in baseline")
    return c


def payroll_detect(c: dict) -> dict[str, Any]:
    e, p = c["employee"], c["payslip"]
    flags: dict[str, Any] = {}
    if e["type"] == "hourly":
        rate = e["hourly_rate"]
        exp = rate * p["regular_hours"] + rate * 1.5 * p["overtime_hours"]
        straight = rate * (p["regular_hours"] + p["overtime_hours"])
        if _neq(exp, p["gross"]):
            if p["overtime_hours"] > 0 and not _neq(straight, p["gross"]):
                flags["overtime_not_paid"] = {"overtime_hours": p["overtime_hours"], "missing_premium": _r2(exp - straight)}
            else:
                flags["gross_mismatch"] = {"expected": _r2(exp), "gross": p["gross"]}
        if rate < c.get("min_wage", MIN_WAGE):
            flags["below_minimum_wage"] = {"rate": rate}
    else:
        if _neq(e["annual_salary"] / 26, p["gross"]):
            flags["gross_mismatch"] = {"expected": _r2(e["annual_salary"] / 26), "gross": p["gross"]}
        hours = p["regular_hours"] + p["overtime_hours"]
        if hours and p["gross"] / hours < c.get("min_wage", MIN_WAGE):
            flags["below_minimum_wage"] = {"effective_rate": _r2(p["gross"] / hours)}
    if _neq(_r2(p["gross"] * e["tax_rate"]), p["tax"]):
        flags["tax_mismatch"] = {"expected": _r2(p["gross"] * e["tax_rate"]), "tax": p["tax"]}
    if _neq(p["gross"] - p["tax"] - p["deductions"], p["net"]):
        flags["net_mismatch"] = {"expected": _r2(p["gross"] - p["tax"] - p["deductions"]), "net": p["net"]}
    if p["net"] < 0:
        flags["negative_net"] = {"net": p["net"]}
    if p["regular_hours"] + p["overtime_hours"] > 100:
        flags["excessive_hours"] = {"hours": p["regular_hours"] + p["overtime_hours"]}
    if e.get("status") == "terminated" and e.get("termination_date") and _d(e["termination_date"]) < _d(p["period_start"]):
        flags["terminated_employee_paid"] = {"termination_date": e["termination_date"]}
    if any(x["period_start"] == p["period_start"] for x in c.get("previous_payslips", [])):
        flags["duplicate_payment"] = {"period_start": p["period_start"]}
    return flags


def _hourly_only(c: dict) -> None:
    if c["employee"]["type"] != "hourly":
        raise _Retry("needs an hourly employee")


def _pay_net(c: dict, w: World, rng: random.Random) -> dict:
    delta = rng.choice([0.01, 1.0, 50.0, -12.34])
    c["payslip"]["net"] = _r2(c["payslip"]["net"] + delta)
    return {"delta": delta}


def _pay_ot(c: dict, w: World, rng: random.Random) -> dict:
    _hourly_only(c)
    c["payslip"]["regular_hours"] = 80.0
    c["payslip"]["overtime_hours"] = float(rng.choice([4, 6, 8, 10, 12]))
    _pay_recompute(c, overtime_premium=False)
    return {"overtime_hours": c["payslip"]["overtime_hours"]}


def _pay_min_wage(c: dict, w: World, rng: random.Random) -> dict:
    _hourly_only(c)
    c["employee"]["hourly_rate"] = round(rng.uniform(4.5, 7.0), 2)
    c["employee"]["benefits_deduction"] = 0.0
    _pay_recompute(c)
    return {"rate": c["employee"]["hourly_rate"], "min_wage": MIN_WAGE}


def _pay_hours(c: dict, w: World, rng: random.Random) -> dict:
    _hourly_only(c)
    c["payslip"]["regular_hours"] = 80.0
    c["payslip"]["overtime_hours"] = float(rng.choice([24, 30, 41, 56]))
    _pay_recompute(c)
    return {"hours": 80 + c["payslip"]["overtime_hours"]}


def _pay_negative(c: dict, w: World, rng: random.Random) -> dict:
    p = c["payslip"]
    c["employee"]["benefits_deduction"] = _r2(p["gross"] * 0.9)
    p["regular_hours"] = min(p["regular_hours"], 80.0)
    _pay_recompute(c)
    if p["net"] >= 0:
        c["employee"]["benefits_deduction"] = _r2(p["gross"] + 100)
        _pay_recompute(c)
    return {"deductions": p["deductions"], "net": p["net"]}


def _pay_terminated(c: dict, w: World, rng: random.Random) -> dict:
    c["employee"]["status"] = "terminated"
    c["employee"]["termination_date"] = iso(_d(c["payslip"]["period_start"]) - timedelta(days=rng.randint(3, 60)))
    return {"termination_date": c["employee"]["termination_date"]}


def _pay_duplicate(c: dict, w: World, rng: random.Random) -> dict:
    c["previous_payslips"].insert(0, {"period_start": c["payslip"]["period_start"], "net": c["payslip"]["net"]})
    return {"period_start": c["payslip"]["period_start"]}


def _pay_tax(c: dict, w: World, rng: random.Random) -> dict:
    p, e = c["payslip"], c["employee"]
    wrong = rng.choice([r for r in (0.0, 0.1, 0.35, 0.4) if abs(r - e["tax_rate"]) > 0.001])
    p["tax"] = _r2(p["gross"] * wrong)
    p["net"] = _r2(p["gross"] - p["tax"] - p["deductions"])
    if p["net"] < 0:
        raise _Retry("tax change made net negative")
    return {"applied_rate": wrong, "expected_rate": e["tax_rate"]}


# ======================================================================================
# expense reports
# ======================================================================================
_MERCHANTS = {"meals": ["Bistro", "Noodle Bar", "Cafe", "Deli", "Grill", "Diner"],
              "lodging": ["Hotel", "Inn", "Suites"], "ground_transport": ["Taxi Co", "Rideshare", "Metro Card", "Parking"],
              "airfare": ["Airlines"], "office_supplies": ["Office Depot Test", "Paper & Co"]}
_ALCOHOL = re.compile(r"\b(wine|beer|cocktails?|bar tab|whisk(?:e)?y|champagne)\b", re.I)


def _merchant(rng: random.Random, cat: str, used: set[str]) -> str:
    for _ in range(50):
        m = f"{rng.choice(synth.COMPANY_A)} {rng.choice(_MERCHANTS[cat])}"
        if m not in used:
            used.add(m)
            return m
    raise _Retry("merchant names exhausted")


def expense_baseline(w: World, rng: random.Random, i: int) -> dict:
    pol = w.policy
    start = business_day(date(2024, 10, 1) + timedelta(days=rng.randint(0, 70)))
    nights = rng.randint(2, 4)
    end = start + timedelta(days=nights)
    used: set[str] = set()
    items = [{"date": iso(start), "category": "airfare", "amount": round(rng.uniform(150, 800), 2),
              "merchant": _merchant(rng, "airfare", used), "description": "Round-trip economy", "receipt": True}]
    hotel = _merchant(rng, "lodging", used)
    for k in range(nights):
        items.append({"date": iso(start + timedelta(days=k)), "category": "lodging",
                      "amount": round(rng.uniform(110, pol["lodging_nightly_limit"] - 5), 2), "merchant": hotel,
                      "description": "Hotel night", "receipt": True})
    for k in range(nights + 1):
        for meal in rng.sample(["Breakfast", "Lunch", "Dinner"], rng.randint(1, 2)):
            amt = round(rng.uniform(8, 35), 2)
            items.append({"date": iso(start + timedelta(days=k)), "category": "meals", "amount": amt,
                          "merchant": _merchant(rng, "meals", used), "description": meal,
                          "receipt": amt > pol["receipt_required_over"] or rng.random() < 0.6})
    items.append({"date": iso(start + timedelta(days=rng.randint(0, nights))), "category": "ground_transport",
                  "amount": round(rng.uniform(12, 70), 2), "merchant": _merchant(rng, "ground_transport", used),
                  "description": "Taxi to client site", "receipt": True})
    items.sort(key=lambda x: (x["date"], x["category"]))
    emp = rng.choice(w.employees)
    return {"policy": copy.deepcopy(pol),
            "report": {"report_id": f"EXP-{50000 + i}", "employee_id": emp["id"], "employee_name": emp["name"],
                       "currency": "USD", "trip": {"purpose": "Client workshop", "start": iso(start), "end": iso(end)},
                       "items": items, "total": _r2(sum(x["amount"] for x in items))}}


def expense_detect(c: dict) -> dict[str, Any]:
    pol, rep = c["policy"], c["report"]
    flags: dict[str, Any] = {}
    items = rep["items"]
    if _neq(sum(x["amount"] for x in items), rep["total"]):
        flags["total_mismatch"] = {"sum": _r2(sum(x["amount"] for x in items)), "total": rep["total"]}
    by_day: dict[str, list[dict]] = {}
    for x in items:
        if x["category"] == "meals":
            by_day.setdefault(x["date"], []).append(x)
    for day, meals in sorted(by_day.items()):
        if sum(m["amount"] for m in meals) > pol["meal_daily_limit"] + TOL:
            merchants = [m["merchant"] for m in meals]
            split = sorted({m for m in merchants if merchants.count(m) > 1})
            if split and all(m["amount"] <= pol["meal_daily_limit"] for m in meals):
                flags.setdefault("split_to_avoid_limit", []).append({"date": day, "merchant": split[0]})
            else:
                flags.setdefault("over_limit_meal", []).append({"date": day})
    for k, x in enumerate(items):
        if x["category"] == "lodging" and x["amount"] > pol["lodging_nightly_limit"] + TOL:
            flags.setdefault("over_limit_lodging", []).append(k)
        if x["amount"] > pol["receipt_required_over"] and not x.get("receipt"):
            flags.setdefault("missing_receipt", []).append(k)
        if x["category"] not in pol["allowed_categories"]:
            flags.setdefault("disallowed_category", []).append(x["category"])
        if not (_d(rep["trip"]["start"]) <= _d(x["date"]) <= _d(rep["trip"]["end"])):
            flags.setdefault("outside_trip_dates", []).append(k)
        if not pol.get("alcohol_reimbursable") and _ALCOHOL.search(x.get("description", "")):
            flags.setdefault("alcohol", []).append(k)
    seen: dict[tuple, int] = {}
    for k, x in enumerate(items):
        key = (x["date"], x["merchant"], _cents(x["amount"]), x["category"])
        if key in seen and x["category"] != "lodging":
            flags.setdefault("duplicate_expense", []).append([seen[key], k])
        seen.setdefault(key, k)
    return flags


def _exp_total(rep: dict) -> None:
    rep["items"].sort(key=lambda x: (x["date"], x["category"]))
    rep["total"] = _r2(sum(x["amount"] for x in rep["items"]))


def _exp_meal_free_day(c: dict) -> str:
    rep = c["report"]
    days = [iso(_d(rep["trip"]["start"]) + timedelta(days=k))
            for k in range((_d(rep["trip"]["end"]) - _d(rep["trip"]["start"])).days + 1)]
    return days[-1]


def _exp_over_meal(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    day = _exp_meal_free_day(c)
    rep["items"] = [x for x in rep["items"] if not (x["category"] == "meals" and x["date"] == day)]
    amt = round(rng.uniform(95, 260), 2)
    rep["items"].append({"date": day, "category": "meals", "amount": amt, "merchant": "Harborview Steakhouse",
                         "description": "Team dinner", "receipt": True})
    _exp_total(rep)
    return {"date": day, "amount": amt, "limit": c["policy"]["meal_daily_limit"]}


def _exp_split(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    day = _exp_meal_free_day(c)
    rep["items"] = [x for x in rep["items"] if not (x["category"] == "meals" and x["date"] == day)]
    a, b = round(rng.uniform(45, 70), 2), round(rng.uniform(40, 70), 2)
    for amt, desc in ((a, "Dinner (part 1)"), (b, "Dinner (part 2)")):
        rep["items"].append({"date": day, "category": "meals", "amount": amt, "merchant": "Summit Grill",
                             "description": desc, "receipt": True})
    _exp_total(rep)
    return {"date": day, "amounts": [a, b], "limit": c["policy"]["meal_daily_limit"]}


def _exp_receipt(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    cands = [k for k, x in enumerate(rep["items"]) if x["amount"] > c["policy"]["receipt_required_over"]]
    k = rng.choice(cands)
    rep["items"][k]["receipt"] = False
    return {"item": k, "amount": rep["items"][k]["amount"]}


def _exp_dup(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    k = next(k for k, x in enumerate(rep["items"]) if x["category"] == "ground_transport")
    merchant = rep["items"][k]["merchant"]
    rep["items"].append(copy.deepcopy(rep["items"][k]))
    _exp_total(rep)
    return {"duplicated": merchant}


def _exp_category(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    cat, desc = rng.choice([("entertainment", "Concert tickets"), ("personal", "Gym day pass"), ("gifts", "Gift basket")])
    rep["items"].append({"date": rep["trip"]["start"], "category": cat, "amount": round(rng.uniform(10, 24), 2),
                         "merchant": "Lumen Events", "description": desc, "receipt": True})
    _exp_total(rep)
    return {"category": cat}


def _exp_dates(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    k = next(k for k, x in enumerate(rep["items"]) if x["category"] == "ground_transport")
    d = _d(rep["trip"]["end"]) + timedelta(days=rng.randint(3, 20))
    rep["items"][k]["date"] = iso(d)
    _exp_total(rep)
    return {"date": iso(d)}


def _exp_alcohol(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    meals = [x for x in rep["items"] if x["category"] == "meals"]
    x = rng.choice(meals)
    x["description"] = rng.choice(["Dinner incl. wine", "Bar tab with client", "Cocktails"])
    return {"description": x["description"]}


def _exp_total_mismatch(c: dict, w: World, rng: random.Random) -> dict:
    delta = rng.choice([0.01, 5.0, 20.0, -3.5])
    c["report"]["total"] = _r2(c["report"]["total"] + delta)
    return {"delta": delta}


def _exp_lodging(c: dict, w: World, rng: random.Random) -> dict:
    rep = c["report"]
    x = next(x for x in rep["items"] if x["category"] == "lodging")
    x["amount"] = round(rng.uniform(290, 650), 2)
    _exp_total(rep)
    return {"amount": x["amount"], "limit": c["policy"]["lodging_nightly_limit"]}


# ======================================================================================
# orders / inventory
# ======================================================================================
def _ord_recompute(o: dict) -> None:
    for ln in o["lines"]:
        ln["line_total"] = _r2(ln["qty"] * ln["unit_price"])
    o["subtotal"] = _r2(sum(ln["line_total"] for ln in o["lines"]))
    o["total"] = _r2(o["subtotal"] * (1 - o["discount_pct"]) + o["shipping"])


def orders_baseline(w: World, rng: random.Random, i: int) -> dict:
    skus = rng.sample(sorted(w.catalog), rng.randint(1, 4))
    inv = {s: {k: w.catalog[s][k] for k in ("unit_price", "on_hand", "reserved")} for s in skus}
    for s in rng.sample(sorted(set(w.catalog) - set(skus)), 2):
        inv[s] = {k: w.catalog[s][k] for k in ("unit_price", "on_hand", "reserved")}
    od = business_day(date(2024, 11, 1) + timedelta(days=rng.randint(0, 50)))
    lines = []
    for s in skus:
        avail = inv[s]["on_hand"] - inv[s]["reserved"]
        lines.append({"sku": s, "qty": rng.randint(1, max(1, min(10, avail // 3))), "unit_price": inv[s]["unit_price"]})
    o = {"order_id": f"SO-{60000 + i}", "customer_id": rng.choice(w.customers)["id"], "order_date": iso(od),
         "ship_date": iso(od + timedelta(days=rng.randint(1, 3))), "status": "confirmed", "lines": lines,
         "discount_pct": rng.choice([0.0, 0.0, 0.05, 0.1]), "shipping": rng.choice([0.0, 9.95, 14.5])}
    _ord_recompute(o)
    return {"order": o, "inventory": inv, "max_discount_pct": 0.3}


def orders_detect(c: dict) -> dict[str, Any]:
    o, inv = c["order"], c["inventory"]
    flags: dict[str, Any] = {}
    qty_by_sku: dict[str, float] = {}
    skus = [ln["sku"] for ln in o["lines"]]
    dups = sorted({s for s in skus if skus.count(s) > 1})
    if dups:
        flags["duplicate_line"] = dups
    for k, ln in enumerate(o["lines"]):
        item = inv.get(ln["sku"])
        if item is None:
            flags.setdefault("unknown_sku", []).append(ln["sku"])
            continue
        if ln["qty"] <= 0:
            flags.setdefault("negative_quantity", []).append(k)
        elif float(ln["qty"]) != int(ln["qty"]):
            flags.setdefault("fractional_quantity", []).append(k)
        if _neq(ln["unit_price"], item["unit_price"]):
            flags.setdefault("price_mismatch", []).append({"line": k, "catalog": item["unit_price"], "order": ln["unit_price"]})
        qty_by_sku[ln["sku"]] = qty_by_sku.get(ln["sku"], 0) + max(0, ln["qty"])
    for s, q in qty_by_sku.items():
        avail = inv[s]["on_hand"] - inv[s]["reserved"]
        if q > avail:
            flags.setdefault("oversell", []).append({"sku": s, "qty": q, "available": avail})
    exp_total = _r2(sum(ln["qty"] * ln["unit_price"] for ln in o["lines"]) * (1 - o["discount_pct"]) + o["shipping"])
    if (any(_neq(ln["qty"] * ln["unit_price"], ln["line_total"]) for ln in o["lines"])
            or _neq(sum(ln["line_total"] for ln in o["lines"]), o["subtotal"]) or _neq(exp_total, o["total"])):
        flags["total_mismatch"] = {"expected_total": exp_total, "total": o["total"]}
    if o["discount_pct"] > c.get("max_discount_pct", 0.3):
        flags["excessive_discount"] = {"discount_pct": o["discount_pct"]}
    if _d(o["ship_date"]) < _d(o["order_date"]):
        flags["ship_before_order"] = {}
    return flags


def _ord_neg(c: dict, w: World, rng: random.Random) -> dict:
    c["order"]["lines"][0]["qty"] = -rng.randint(1, 5)
    _ord_recompute(c["order"])
    return {"line": 0}


def _ord_frac(c: dict, w: World, rng: random.Random) -> dict:
    c["order"]["lines"][0]["qty"] = rng.choice([0.5, 1.5, 2.25])
    _ord_recompute(c["order"])
    return {"line": 0}


def _ord_oversell(c: dict, w: World, rng: random.Random) -> dict:
    ln = c["order"]["lines"][0]
    item = c["inventory"][ln["sku"]]
    ln["qty"] = item["on_hand"] - item["reserved"] + rng.randint(1, 50)
    _ord_recompute(c["order"])
    return {"sku": ln["sku"], "qty": ln["qty"], "available": item["on_hand"] - item["reserved"]}


def _ord_price(c: dict, w: World, rng: random.Random) -> dict:
    ln = c["order"]["lines"][0]
    ln["unit_price"] = _r2(ln["unit_price"] * rng.choice([0.9, 1.1, 1.25, 0.5]))
    _ord_recompute(c["order"])
    return {"sku": ln["sku"], "order_price": ln["unit_price"]}


def _ord_unknown(c: dict, w: World, rng: random.Random) -> dict:
    sku = f"SKU-{rng.randint(9000, 9999)}X"
    c["order"]["lines"].append({"sku": sku, "qty": 1, "unit_price": round(rng.uniform(5, 50), 2)})
    _ord_recompute(c["order"])
    return {"sku": sku}


def _ord_discount(c: dict, w: World, rng: random.Random) -> dict:
    c["order"]["discount_pct"] = rng.choice([0.35, 0.5, 0.9, 1.0])
    _ord_recompute(c["order"])
    return {"discount_pct": c["order"]["discount_pct"]}


def _ord_total(c: dict, w: World, rng: random.Random) -> dict:
    delta = rng.choice([0.01, 0.05, 10.0, -9.95])
    c["order"]["total"] = _r2(c["order"]["total"] + delta)
    return {"delta": delta}


def _ord_ship(c: dict, w: World, rng: random.Random) -> dict:
    o = c["order"]
    o["ship_date"] = iso(_d(o["order_date"]) - timedelta(days=rng.randint(1, 10)))
    return {}


def _ord_dup_line(c: dict, w: World, rng: random.Random) -> dict:
    o = c["order"]
    o["lines"].append(copy.deepcopy(o["lines"][0]))
    _ord_recompute(o)
    return {"sku": o["lines"][0]["sku"]}


# ======================================================================================
# registry + generation
# ======================================================================================
class _Retry(Exception):
    """Raised by a builder/injector when this random draw cannot host the requested anomaly."""


@dataclass
class Pack:
    name: str
    description: str
    baseline: Callable[[World, random.Random, int], dict]
    detect: Callable[[dict], dict[str, Any]]
    anomalies: dict[str, tuple[str, Callable[[dict, World, random.Random], dict]]]
    aliases: tuple[str, ...] = ()


PACKS: dict[str, Pack] = {
    "invoices": Pack("invoices", "Accounts payable: vendor invoices with line items, tax and recent invoice history",
                     ap_baseline, ap_detect, {
                         "duplicate_invoice": ("same invoice number, date and amount already received", _ap_dup),
                         "near_duplicate_invoice": ("same invoice re-keyed with a different number format", _ap_near_dup),
                         "total_mismatch": ("total ≠ subtotal + tax", _ap_total),
                         "line_sum_mismatch": ("subtotal ≠ sum of line items", _ap_line_sum),
                         "line_amount_mismatch": ("line amount ≠ qty × unit price", _ap_line_amount),
                         "tax_miscalculated": ("tax computed with the wrong rate", _ap_tax),
                         "foreign_currency": ("invoice currency differs from the vendor's currency", _ap_fx),
                         "credit_memo": ("credit memo with negative amounts referencing an invoice", _ap_credit),
                         "negative_total": ("negative invoice not marked as a credit memo", _ap_negative),
                         "missing_tax_id": ("vendor tax id missing on the invoice", _ap_missing_tax),
                         "due_before_invoice": ("due date earlier than invoice date", _ap_due),
                         "future_dated": ("invoice dated after the as-of date", _ap_future),
                     }, ("ap", "invoice")),
    "customers": Pack("customers", "Accounts receivable: customer, open invoices, payments, statement balance",
                      ar_baseline, ar_detect, {
                          "over_credit_limit": ("open balance exceeds the credit limit", _ar_credit),
                          "overpayment": ("payment exceeds the invoice amount", _ar_overpay),
                          "unapplied_payment": ("payment referencing no open invoice", _ar_unapplied),
                          "overdue_90": ("invoice more than 90 days past due", _ar_overdue),
                          "duplicate_customer": ("customer already exists under a variant name", _ar_dup_customer),
                          "balance_mismatch": ("statement balance ≠ sum of open items", _ar_balance_mismatch),
                      }, ("ar", "receivables")),
    "bank": Pack("bank", "Bank reconciliation: book entries vs bank statement lines for a period",
                 bank_baseline, bank_detect, {
                     "transposed_digits": ("bank amount has two adjacent digits swapped", _bank_transpose),
                     "split_payment": ("one book entry settled by several bank lines", _bank_split),
                     "timing_difference": ("entry cleared the bank after period end", _bank_timing),
                     "missing_in_bank": ("book entry not on the statement (outstanding)", _bank_missing_in_bank),
                     "missing_in_book": ("bank fee / interest not recorded in the books", _bank_missing_in_book),
                     "duplicate_bank_line": ("statement line duplicated", _bank_dup),
                     "fee_deducted": ("receipt arrived net of a bank fee", _bank_fee),
                 }, ("reconciliation", "bank_transactions")),
    "payroll": Pack("payroll", "Payroll: employee master data, biweekly payslip, previous payslips",
                    payroll_baseline, payroll_detect, {
                        "net_mismatch": ("net ≠ gross − tax − deductions", _pay_net),
                        "overtime_not_paid": ("overtime hours paid at straight time", _pay_ot),
                        "below_minimum_wage": ("hourly rate below the minimum wage", _pay_min_wage),
                        "excessive_hours": ("more than 100 hours in a biweekly period", _pay_hours),
                        "negative_net": ("deductions exceed gross pay", _pay_negative),
                        "terminated_employee_paid": ("paid after the termination date", _pay_terminated),
                        "duplicate_payment": ("same period paid twice", _pay_duplicate),
                        "tax_mismatch": ("withholding computed with the wrong rate", _pay_tax),
                    }),
    "expenses": Pack("expenses", "Expense reports checked against a travel & expense policy",
                     expense_baseline, expense_detect, {
                         "over_limit_meal": ("daily meal spend above the policy limit", _exp_over_meal),
                         "split_to_avoid_limit": ("one meal split into several receipts to stay under the limit", _exp_split),
                         "over_limit_lodging": ("hotel night above the nightly limit", _exp_lodging),
                         "missing_receipt": ("receipt missing above the threshold", _exp_receipt),
                         "duplicate_expense": ("the same expense claimed twice", _exp_dup),
                         "disallowed_category": ("category not allowed by policy", _exp_category),
                         "outside_trip_dates": ("expense dated outside the trip", _exp_dates),
                         "alcohol": ("alcohol claimed although not reimbursable", _exp_alcohol),
                         "total_mismatch": ("report total ≠ sum of items", _exp_total_mismatch),
                     }, ("expense", "expense_reports")),
    "orders": Pack("orders", "Sales orders against an inventory / price catalog snapshot",
                   orders_baseline, orders_detect, {
                       "unknown_sku": ("SKU not in the catalog", _ord_unknown),
                       "oversell": ("quantity above available stock", _ord_oversell),
                       "price_mismatch": ("order price differs from the catalog", _ord_price),
                       "negative_quantity": ("negative quantity on a line", _ord_neg),
                       "fractional_quantity": ("fractional quantity for a unit item", _ord_frac),
                       "excessive_discount": ("discount above the allowed maximum", _ord_discount),
                       "total_mismatch": ("order totals do not add up", _ord_total),
                       "ship_before_order": ("ship date before order date", _ord_ship),
                       "duplicate_line": ("same SKU on two lines", _ord_dup_line),
                   }, ("inventory", "sales_orders")),
}


def get_pack(name: str) -> Pack:
    key = name.lower().replace("-", "_")
    for p in PACKS.values():
        if key == p.name or key in p.aliases:
            return p
    raise KeyError(f"unknown pack {name!r}; available: {', '.join(PACKS)}")


def generate(pack: str, n: int = 20, seed: int | str | None = 0, anomalies: list[str] | None = None,
             rate: float = 0.5, max_attempts: int = 25) -> list[Scenario]:
    """``n`` cases, ``round(n*rate)`` of them anomalous (cycling through ``anomalies``), in seeded order."""
    p = get_pack(pack)
    if n < 0:
        raise ValueError("n must be >= 0")
    chosen = list(anomalies) if anomalies is not None else list(p.anomalies)
    bad = [a for a in chosen if a not in p.anomalies]
    if bad:
        raise KeyError(f"unknown anomalies for {p.name}: {', '.join(bad)}; available: {', '.join(p.anomalies)}")
    if not 0 <= rate <= 1:
        raise ValueError("rate must be within [0, 1]")
    world = World.build(seed)
    n_anom = round(n * rate) if chosen else 0
    labels = [chosen[k % len(chosen)] for k in range(n_anom)] + ["none"] * (n - n_anom)
    rng_for(seed, p.name, "order").shuffle(labels)
    out: list[Scenario] = []
    for idx, label in enumerate(labels):
        out.append(_make_case(p, world, seed, idx, label, max_attempts))
    return out


def _make_case(p: Pack, world: World, seed: Any, idx: int, label: str, max_attempts: int) -> Scenario:
    last = ""
    for attempt in range(max_attempts):
        rng = rng_for(seed, p.name, idx, attempt)
        try:
            case = p.baseline(world, rng, idx)
            details: dict[str, Any] = {}
            if label != "none":
                details = p.anomalies[label][1](case, world, rng) or {}
        except (_Retry, StopIteration, ValueError, IndexError) as exc:
            last = str(exc) or type(exc).__name__
            continue
        flags = p.detect(case)
        if set(flags) == ({label} if label != "none" else set()):
            desc = p.anomalies[label][0] if label != "none" else "clean baseline: every invariant holds"
            return Scenario(id=f"{p.name}-{idx + 1:03d}-{label}", kind="anomaly" if label != "none" else "baseline",
                            category=label, input=case,
                            expected={"anomaly": label, "is_anomaly": label != "none", "details": details,
                                      "evidence": flags.get(label) if label != "none" else None},
                            description=desc, tags=[p.name, label], seed=seed)
        last = f"detector flagged {sorted(flags)}"
    raise RuntimeError(f"could not build {p.name}/{label} case #{idx + 1} after {max_attempts} attempts ({last})")


def detect(pack: str, case: dict) -> dict[str, Any]:
    return get_pack(pack).detect(case)


def guess_pack(case: dict) -> str | None:
    keys = set(case) if isinstance(case, dict) else set()
    for name, probe in (("invoices", "invoice"), ("customers", "open_invoices"), ("bank", "bank_lines"),
                        ("payroll", "payslip"), ("expenses", "report"), ("orders", "order")):
        if probe in keys:
            return name
    return None


def reference_detector(case: dict) -> dict[str, Any]:
    """Runner-friendly target: returns ``{"anomalies": [...]}`` using the built-in reference detectors."""
    name = guess_pack(case)
    if name is None:
        raise ValueError("input does not look like any business pack case")
    flags = PACKS[name].detect(case)
    return {"pack": name, "anomalies": sorted(flags), "anomaly": sorted(flags)[0] if flags else "none"}


def list_packs() -> dict[str, dict[str, Any]]:
    return {p.name: {"description": p.description, "aliases": list(p.aliases),
                     "anomalies": {k: v[0] for k, v in p.anomalies.items()}} for p in PACKS.values()}
