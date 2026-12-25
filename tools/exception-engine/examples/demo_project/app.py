"""Entry point of the demo billing job."""
from __future__ import annotations

from invoicing import invoice_total, parse_amount


def main() -> None:
    print(parse_amount("1,234.50"))
    print(invoice_total([{"amount": "10.00"}, {"amount": "2,500.00"}]))


if __name__ == "__main__":
    main()
