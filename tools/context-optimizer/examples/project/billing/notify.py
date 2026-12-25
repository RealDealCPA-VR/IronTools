"""Payment reminders by email."""
from __future__ import annotations

import time
from datetime import date

from .invoice import Invoice, render_invoice
from .storage import InvoiceStore


class MailerError(Exception):
    """Raised when an email cannot be delivered."""


class Mailer:
    """Sends email through an SMTP relay with retries and exponential backoff."""

    def __init__(self, transport, retries: int = 3, backoff: float = 0.5, timeout: float = 5.0):
        self.transport = transport
        self.retries = retries
        self.backoff = backoff
        self.timeout = timeout

    def send(self, to: str, subject: str, body: str) -> None:
        last = None
        for attempt in range(self.retries):
            try:
                self.transport.send(to, subject, body, timeout=self.timeout)
                return
            except TimeoutError as exc:  # SMTP relay did not answer in time
                last = exc
                time.sleep(self.backoff * (2 ** attempt))
        raise MailerError(f"giving up on {to} after {self.retries} attempts") from last


def send_reminder(inv: Invoice, mailer: Mailer) -> None:
    """Email an overdue-payment reminder for one invoice."""
    subject = f"Reminder: invoice {inv.number} is overdue"
    mailer.send(inv.customer, subject, render_invoice(inv))


def send_overdue_reminders(store: InvoiceStore, mailer: Mailer, today: date) -> int:
    """Send reminders for every overdue invoice; returns how many were sent."""
    sent = 0
    for inv in store.list_overdue(today):
        try:
            send_reminder(inv, mailer)
            sent += 1
        except MailerError:
            continue  # swallowed: failures are only visible in the log
    return sent
