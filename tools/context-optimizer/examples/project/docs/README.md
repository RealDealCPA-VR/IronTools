# Billing service

The billing service creates invoices, applies coupon discounts and sales tax, and emails
reminders for overdue invoices.

## Installation

Install the package in a virtual environment:

```bash
python -m venv .venv
pip install -e .
```

## Configuration

The default tax region comes from the `TAX_REGION` environment variable (for example `US-NY`);
when it is unset the service uses `US-CA`. Rates live in `billing/tax.py` in the `TAX_RATES`
table — add a region there before using it, otherwise `tax_rate_for` raises `KeyError`.

SMTP settings for reminders are passed to `Mailer` (relay transport, retries, backoff, timeout).

## Discounts

Coupon codes are upper-case letters followed by two digits (`WELCOME10`). A coupon takes a
percentage off the pre-tax subtotal. Unknown codes are rejected with `ValueError`.

## Currencies

Amounts are formatted with `format_money` in Python and `formatCurrency` in the web UI. Only USD
and GBP are supported today.

## Troubleshooting

- *Reminders are not delivered*: check the application log for `MailerError` and SMTP timeouts;
  failed reminders are skipped silently by `send_overdue_reminders`.
- *Totals look too high*: verify the order of discount and tax in `Invoice.total`.
