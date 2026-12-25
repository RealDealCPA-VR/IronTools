"""(Re)create examples/sample-project/data/shop.db, a small SQLite database."""

from __future__ import annotations

import sqlite3
from pathlib import Path

DB = Path(__file__).resolve().parent / "sample-project" / "data" / "shop.db"


def main() -> None:
    DB.parent.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        DB.unlink()
    conn = sqlite3.connect(DB)
    try:
        conn.executescript(
            """
            CREATE TABLE customers (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT);
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                customer_id INTEGER NOT NULL REFERENCES customers(id),
                total REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'new'
            );
            CREATE INDEX idx_orders_customer ON orders(customer_id);
            CREATE VIEW open_orders AS SELECT * FROM orders WHERE status != 'shipped';
            INSERT INTO customers(email, name) VALUES ('ada@example.invalid', 'Ada'), ('lin@example.invalid', 'Lin');
            INSERT INTO orders(customer_id, total, status) VALUES (1, 19.99, 'new'), (1, 5.00, 'shipped'), (2, 42.50, 'paid');
            PRAGMA user_version = 3;
            """
        )
        conn.commit()
    finally:
        conn.close()
    print(f"wrote {DB}")


if __name__ == "__main__":
    main()
