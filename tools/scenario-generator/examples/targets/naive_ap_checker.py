"""A naive accounts-payable checker: catches some anomalies, misses others.

Run it against the invoices pack with the anomaly oracle to see what it misses:
    python -m scenario_generator business invoices --n 40 --seed 7 --out ap.jsonl
    python -m scenario_generator run ap.jsonl --target examples/targets/naive_ap_checker.py:check --oracle anomaly
"""
from __future__ import annotations


def check(case: dict) -> dict:
    inv = case["invoice"]
    found = []
    if abs(inv["subtotal"] + inv["tax"] - inv["total"]) > 0.005:
        found.append("total_mismatch")
    if not inv.get("tax_id"):
        found.append("missing_tax_id")
    if any(r["invoice_number"] == inv["invoice_number"] for r in case.get("recent_invoices", [])):
        found.append("duplicate_invoice")
    if inv.get("doc_type") == "credit_memo":
        found.append("credit_memo")
    # misses: near duplicates, line-level errors, tax rate, currency, dates, negative totals
    return {"anomalies": found}
