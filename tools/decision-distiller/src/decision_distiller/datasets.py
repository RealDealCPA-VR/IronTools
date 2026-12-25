"""Seeded synthetic business datasets with hidden policies, label noise and free-text rationales.

Each generator returns raw rows (as they would appear in an export) whose decisions follow a
known policy plus realistic imperfections: a little label noise, a hidden factor that is not
a column (so rationale mining has something to find) and, where it makes sense, date effects.
"""
from __future__ import annotations

import datetime as dt
import random
from typing import Any, Callable

Row = dict[str, Any]


def _date(rng: random.Random, start: dt.date = dt.date(2025, 1, 1), days: int = 540) -> dt.date:
    return start + dt.timedelta(days=rng.randrange(days))


def _money(x: float) -> str:
    return f"${x:,.2f}"


def _month_end(d: dt.date) -> bool:
    nxt = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return (nxt - d).days <= 3


def expense_reports(n: int = 1200, seed: int = 0, noise: float = 0.03) -> list[Row]:
    """Employee expense approvals: approve / reject / require_approval."""
    rng = random.Random(f"expense-{seed}")
    levels = ["staff"] * 6 + ["manager"] * 3 + ["director"] * 2 + ["vp"]
    cats = ["travel", "meals", "software", "equipment", "training", "entertainment"]
    depts = ["sales", "engineering", "finance", "operations", "marketing"]
    rows = []
    for i in range(n):
        level = rng.choice(levels)
        cat = rng.choice(cats)
        base = {"travel": 900, "meals": 60, "software": 700, "equipment": 1500, "training": 1200, "entertainment": 300}[cat]
        amount = round(max(5.0, rng.lognormvariate(0, 0.9) * base), 2)
        receipt = rng.random() > 0.12
        vendor = rng.choices(["preferred", "approved", "new"], [5, 3, 2])[0]
        days = int(rng.expovariate(1 / 25))
        submitted = _date(rng)
        international = rng.random() < 0.2
        duplicate = bool(rows) and rng.random() < 0.04  # hidden factor: not a column
        if duplicate:  # the same claim submitted again: identical fields, different outcome
            src = rows[rng.randrange(len(rows))]
            level, cat, vendor, submitted = src["employee_level"], src["category"], src["vendor_status"], \
                dt.date.fromisoformat(src["submitted"])
            amount, receipt = float(src["amount"].lstrip("$").replace(",", "")), src["has_receipt"] == "yes"
            days, international = src["days_since_trip"], src["international"] == "true"
        if days > 90:
            label, why = "reject", rng.choice(["submitted after the 90 day deadline", "late submission beyond 90 days",
                                               "too late, deadline is 90 days"])
        elif not receipt and amount > 75:
            label, why = "reject", rng.choice(["missing receipt for amount over $75", "no receipt attached",
                                               "receipt required above 75 dollars"])
        elif duplicate:
            label, why = "reject", rng.choice(["possible duplicate submission", "duplicate of an earlier claim",
                                               "same receipt submitted twice, duplicate"])
        elif amount > 5000 and vendor == "new":
            label, why = "require_approval", rng.choice(["large spend with a new vendor needs finance review",
                                                         "new vendor and high amount, escalate to finance"])
        elif cat == "entertainment" and level == "staff":
            label, why = "require_approval", rng.choice(["entertainment by staff needs manager sign-off",
                                                         "staff entertainment requires approval"])
        elif amount > 2500 and level == "staff":
            label, why = "require_approval", rng.choice(["above staff spending limit of 2500",
                                                         "exceeds staff limit, manager approval needed"])
        elif cat == "software" and amount > 1000 and _month_end(submitted) and submitted.month in (3, 6, 9, 12):
            label, why = "require_approval", "quarter-end software spend review"
        else:
            label, why = "approve", rng.choice(["within policy", "standard expense within limits", "ok, receipt attached",
                                                "policy compliant"])
        if rng.random() < noise:
            label = rng.choice([c for c in ("approve", "reject", "require_approval") if c != label])
            why = rng.choice(["judgment call", "approved by exception", "manager discretion"])
        dept = src["department"] if duplicate else rng.choice(depts)
        rows.append({"report_id": f"EXP-{10000 + i}", "submitted": submitted.isoformat(), "employee_level": level,
                     "department": dept, "category": cat, "amount": _money(amount),
                     "has_receipt": "yes" if receipt else "no", "vendor_status": vendor, "days_since_trip": days,
                     "international": "true" if international else "false", "decision": label, "rationale": why})
    return rows


def gl_coding(n: int = 1000, seed: int = 0, noise: float = 0.02) -> list[Row]:
    """Vendor invoice lines to general-ledger accounts."""
    rng = random.Random(f"gl-{seed}")
    items = {
        "subscription": ("software", "6100-Software"), "license": ("software", "6100-Software"),
        "phone": ("telecom", "6200-Telecom"), "internet": ("telecom", "6200-Telecom"),
        "paper": ("office", "6300-Office Supplies"), "toner": ("office", "6300-Office Supplies"),
        "flight": ("travel", "6400-Travel"), "hotel": ("travel", "6400-Travel"),
        "electricity": ("utilities", "6500-Utilities"), "water": ("utilities", "6500-Utilities"),
        "advisory": ("consulting", "6600-Professional Fees"), "audit": ("consulting", "6600-Professional Fees"),
        "laptop": ("hardware", None), "server": ("hardware", None), "monitor": ("hardware", None),
    }
    price = {"subscription": 300, "license": 2000, "phone": 80, "internet": 120, "paper": 60, "toner": 150,
             "flight": 700, "hotel": 400, "electricity": 900, "water": 200, "advisory": 6000, "audit": 15000,
             "laptop": 1800, "server": 9000, "monitor": 350}
    rows = []
    for i in range(n):
        item = rng.choice(list(items))
        vcat, account = items[item]
        amount = round(price[item] * rng.uniform(0.5, 1.8), 2)
        recurring = item in ("subscription", "phone", "internet", "electricity", "water") or rng.random() < 0.05
        if account is None:
            account = "1500-Fixed Assets" if amount >= 2500 else "6310-Small Equipment"
        if item == "license" and amount >= 10000:
            account = "1600-Intangible Assets"
        if rng.random() < noise:
            account = rng.choice(["6100-Software", "6300-Office Supplies", "6600-Professional Fees"])
        rows.append({"invoice_id": f"INV-{50000 + i}", "invoice_date": _date(rng).isoformat(), "vendor_category": vcat,
                     "item_type": item, "amount": round(amount, 2), "recurring": recurring,
                     "department": rng.choice(["it", "finance", "sales", "hr", "facilities"]), "gl_account": account})
    return rows


def credit_limits(n: int = 900, seed: int = 0, noise: float = 0.03) -> list[Row]:
    """Customer credit-limit requests: approve_requested / approve_reduced / decline."""
    rng = random.Random(f"credit-{seed}")
    rows = []
    for i in range(n):
        revenue = round(rng.lognormvariate(14, 1.0), -3)
        years = rng.randint(0, 40)
        score = max(0, min(100, int(rng.gauss(70, 15))))
        dbt = max(0, int(rng.gauss(12, 14)))
        risk = rng.choices(["low", "medium", "high"], [5, 4, 2])[0]
        requested = round(revenue * rng.uniform(0.01, 0.25), -2)
        guarantee = rng.random() < 0.25
        if score < 50 or dbt > 45:
            label, why = "decline", rng.choice(["poor payment history", "too many days beyond terms", "weak payment score"])
        elif risk == "high" and years < 2 and not guarantee:
            label, why = "decline", "young business in a high-risk industry without guarantee"
        elif requested <= 0.10 * revenue and score >= 70:
            label, why = "approve_requested", rng.choice(["request within 10% of revenue", "strong score, modest request"])
        else:
            label, why = "approve_reduced", rng.choice(["reduce to policy maximum", "approve a lower limit"])
        if rng.random() < noise:
            label = rng.choice(["approve_requested", "approve_reduced", "decline"])
            why = "credit committee override"
        rows.append({"customer_id": f"C{3000 + i}", "annual_revenue": revenue, "years_in_business": years,
                     "payment_score": score, "days_beyond_terms": dbt, "industry_risk": risk,
                     "requested_limit": requested, "request_pct_revenue": round(100 * requested / revenue, 2),
                     "has_guarantee": "yes" if guarantee else "no", "decision": label, "rationale": why})
    return rows


def payment_holds(n: int = 1500, seed: int = 0, noise: float = 0.02) -> list[Row]:
    """Accounts-payable payment holds (imbalanced: most invoices are released)."""
    rng = random.Random(f"hold-{seed}")
    rows = []
    for i in range(n):
        amount = round(rng.lognormvariate(8, 1.3), 2)
        bank_changed = rng.random() < 0.08
        po = rng.choices(["full", "partial", "none"], [8, 2, 1])[0]
        vendor_age = int(rng.expovariate(1 / 700))
        inv_date = _date(rng)
        if bank_changed and amount > 10000:
            label, why = "hold", rng.choice(["bank details changed recently, verify by phone", "bank change on large payment"])
        elif po == "none" and amount > 1000:
            label, why = "hold", rng.choice(["no purchase order for amount over 1000", "missing PO match"])
        elif vendor_age < 30 and amount > 25000:
            label, why = "hold", "brand new vendor with a large invoice"
        else:
            label, why = "release", rng.choice(["three-way match ok", "routine payment", "matched and approved"])
        if rng.random() < noise:
            label, why = ("hold" if label == "release" else "release"), "controller decision"
        rows.append({"invoice_id": f"AP-{70000 + i}", "invoice_date": inv_date.isoformat(), "amount": amount,
                     "currency": rng.choices(["USD", "EUR", "GBP"], [6, 3, 1])[0],
                     "bank_details_changed": "yes" if bank_changed else "no", "po_match": po,
                     "vendor_age_days": vendor_age, "decision": label, "rationale": why})
    return rows


DATASETS: dict[str, tuple[Callable[..., list[Row]], str, str, str | None]] = {
    # name: (generator, label column, description, rationale column)
    "expense": (expense_reports, "decision", "Employee expense report approvals", "rationale"),
    "gl_coding": (gl_coding, "gl_account", "Vendor invoice line GL account coding", None),
    "credit_limit": (credit_limits, "decision", "Customer credit-limit decisions", "rationale"),
    "payment_hold": (payment_holds, "decision", "Accounts-payable payment holds", "rationale"),
}


def generate(name: str, n: int | None = None, seed: int = 0, noise: float | None = None) -> list[Row]:
    if name not in DATASETS:
        raise KeyError(f"unknown dataset {name!r}; choose from {', '.join(DATASETS)}")
    fn = DATASETS[name][0]
    kwargs: dict[str, Any] = {"seed": seed}
    if n is not None:
        if n < 0:
            raise ValueError(f"rows must be >= 0, got {n!r}")
        kwargs["n"] = n
    if noise is not None:
        if not (0.0 <= noise <= 1.0):
            raise ValueError(f"noise must be between 0 and 1, got {noise!r}")
        kwargs["noise"] = noise
    return fn(**kwargs)
