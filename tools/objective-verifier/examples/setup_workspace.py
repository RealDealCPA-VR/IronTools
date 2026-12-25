"""(Re)create the SQLite database used by the examples: workspace/data/app.db."""
from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    db = HERE / "workspace" / "data" / "app.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.unlink(missing_ok=True)
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("CREATE TABLE invoices (id TEXT PRIMARY KEY, customer TEXT, amount REAL, currency TEXT)")
        with (HERE / "workspace" / "out" / "report.csv").open(encoding="utf-8") as fh:
            rows = list(csv.reader(fh))[1:]
        conn.executemany("INSERT INTO invoices VALUES (?, ?, ?, ?)", [(r[0], r[1], float(r[2]), r[3]) for r in rows])
        conn.execute("CREATE TABLE customers (name TEXT PRIMARY KEY)")
        conn.executemany("INSERT INTO customers VALUES (?)", sorted({(r[1],) for r in rows}))
    conn.close()
    print(f"wrote {db}")


if __name__ == "__main__":
    main()
