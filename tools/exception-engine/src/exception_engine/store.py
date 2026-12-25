"""SQLite persistence for occurrences, clusters and generated artifacts."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .models import Cluster, ErrorEvent
from .normalize import annotate

SCHEMA = """
CREATE TABLE IF NOT EXISTS occurrences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    occ_key TEXT UNIQUE NOT NULL,
    fingerprint TEXT NOT NULL,
    ts REAL,
    source TEXT,
    location TEXT,
    exc_type TEXT,
    message TEXT,
    event_json TEXT NOT NULL,
    ingested_at REAL
);
CREATE INDEX IF NOT EXISTS idx_occ_fp ON occurrences(fingerprint);
CREATE INDEX IF NOT EXISTS idx_occ_fp_ts ON occurrences(fingerprint, ts);
CREATE INDEX IF NOT EXISTS idx_occ_ts ON occurrences(ts);
CREATE TABLE IF NOT EXISTS clusters (
    fingerprint TEXT PRIMARY KEY,
    exc_type TEXT NOT NULL,
    template TEXT NOT NULL,
    stack_signature TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    first_seen REAL,
    last_seen REAL,
    sources_json TEXT NOT NULL DEFAULT '[]',
    remediation TEXT
);
CREATE INDEX IF NOT EXISTS idx_clusters_remediation ON clusters(remediation);
CREATE INDEX IF NOT EXISTS idx_clusters_type_sig ON clusters(exc_type, stack_signature);
CREATE INDEX IF NOT EXISTS idx_clusters_count ON clusters(count DESC, last_seen DESC);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    fingerprint TEXT,
    path TEXT,
    detail TEXT,
    created REAL
);
"""


@dataclass
class IngestResult:
    seen: int = 0
    added: int = 0
    duplicates: int = 0
    new_clusters: int = 0

    def to_dict(self) -> dict[str, int]:
        return {"seen": self.seen, "added": self.added, "duplicates": self.duplicates,
                "new_clusters": self.new_clusters}


def occurrence_key(event: ErrorEvent) -> str:
    """Identity of one occurrence; re-ingesting the same file must not double count."""
    basis = "\x1f".join([event.fingerprint, repr(event.ts), event.location, event.message, event.source])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


class Store:
    """A small SQLite-backed failure store. Use as a context manager or call ``close()``."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=15.0)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA busy_timeout=15000;")
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.executescript(SCHEMA)
        except Exception:
            self.conn.close()
            raise

    # context manager ---------------------------------------------------------------------
    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    # writes ------------------------------------------------------------------------------
    def add(self, events: Iterable[ErrorEvent], remediation_for: Any = None) -> IngestResult:
        """Insert events (annotating them if needed) and update their clusters.

        ``remediation_for`` is an optional callable ``ErrorEvent -> str | None`` used to tag
        new clusters with a knowledge-base class.
        """
        res = IngestResult()
        now = time.time()
        with self.conn:
            for ev in events:
                res.seen += 1
                if not ev.fingerprint:
                    annotate(ev)
                key = occurrence_key(ev)
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO occurrences (occ_key, fingerprint, ts, source, location, exc_type, message,"
                    " event_json, ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (key, ev.fingerprint, ev.ts, ev.source, ev.location, ev.exc_type, ev.message,
                     json.dumps(ev.to_dict(), default=str), now),
                )
                if cur.rowcount == 0:
                    res.duplicates += 1
                    continue
                res.added += 1
                row = self.conn.execute("SELECT * FROM clusters WHERE fingerprint=?", (ev.fingerprint,)).fetchone()
                if row is None:
                    res.new_clusters += 1
                    rem = remediation_for(ev) if remediation_for else None
                    self.conn.execute(
                        "INSERT INTO clusters (fingerprint, exc_type, template, stack_signature, count, first_seen,"
                        " last_seen, sources_json, remediation) VALUES (?,?,?,?,?,?,?,?,?)",
                        (ev.fingerprint, ev.exc_type, ev.template, ev.stack_signature, 1, ev.ts, ev.ts,
                         json.dumps([ev.source]), rem),
                    )
                else:
                    sources = json.loads(row["sources_json"])
                    if ev.source not in sources:
                        sources.append(ev.source)
                    first = row["first_seen"]
                    last = row["last_seen"]
                    if ev.ts is not None:
                        first = ev.ts if first is None else min(first, ev.ts)
                        last = ev.ts if last is None else max(last, ev.ts)
                    rem = row["remediation"]
                    if rem is None and remediation_for:
                        rem = remediation_for(ev)
                    self.conn.execute(
                        "UPDATE clusters SET count=count+1, first_seen=?, last_seen=?, sources_json=?, remediation=?"
                        " WHERE fingerprint=?",
                        (first, last, json.dumps(sources), rem, ev.fingerprint),
                    )
        return res

    def record_artifact(self, kind: str, fingerprint: str | None, path: str | None, detail: Any = None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO artifacts (kind, fingerprint, path, detail, created) VALUES (?,?,?,?,?)",
                (kind, fingerprint, path, json.dumps(detail, default=str) if detail is not None else None, time.time()),
            )

    def set_remediation(self, fingerprint: str, remediation: str | None) -> None:
        with self.conn:
            self.conn.execute("UPDATE clusters SET remediation=? WHERE fingerprint=?", (remediation, fingerprint))

    # reads -------------------------------------------------------------------------------
    def _cluster_from_row(self, row: sqlite3.Row, examples: int) -> Cluster:
        c = Cluster(
            fingerprint=row["fingerprint"],
            exc_type=row["exc_type"],
            template=row["template"],
            stack_signature=row["stack_signature"],
            count=row["count"],
            first_seen=row["first_seen"],
            last_seen=row["last_seen"],
            sources=json.loads(row["sources_json"]),
            remediation=row["remediation"],
        )
        if examples:
            c.examples = self.occurrences(c.fingerprint, limit=examples)
        return c

    def clusters(self, sort: str = "count", limit: int | None = None, examples: int = 1,
                 min_count: int = 1, offset: int = 0) -> list[Cluster]:
        order = {
            "count": "count DESC, last_seen DESC",
            "last_seen": "last_seen DESC, count DESC",
            "first_seen": "first_seen ASC, count DESC",
            "type": "exc_type ASC, count DESC",
        }.get(sort)
        if order is None:
            raise ValueError(f"unknown sort {sort!r}")
        if limit is not None and limit < 0:
            raise ValueError("limit must be >= 0")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if examples < 0:
            raise ValueError("examples must be >= 0")
        if min_count < 0:
            raise ValueError("min_count must be >= 0")
        sql = f"SELECT * FROM clusters WHERE count >= ? ORDER BY {order}, fingerprint"
        params: list[Any] = [min_count]
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        elif offset > 0:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)
        return [self._cluster_from_row(r, examples) for r in self.conn.execute(sql, params)]

    def list_clusters(self, sort: str = "count", limit: int | None = None, examples: int = 1,
                      min_count: int = 1, offset: int = 0) -> list[Cluster]:
        """Paginated alias for :meth:`clusters`."""
        return self.clusters(sort=sort, limit=limit, examples=examples, min_count=min_count, offset=offset)

    def resolve(self, prefix: str) -> str:
        """Resolve a fingerprint prefix to a full fingerprint (must be unambiguous)."""
        if not prefix:
            raise KeyError("fingerprint prefix must not be empty")
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self.conn.execute(
            "SELECT fingerprint FROM clusters WHERE fingerprint LIKE ? ESCAPE '\\' ORDER BY fingerprint",
            (escaped + "%",),
        ).fetchall()
        if not rows:
            raise KeyError(f"no cluster matches {prefix!r}")
        if len(rows) > 1:
            raise KeyError(f"ambiguous fingerprint prefix {prefix!r}: {', '.join(r[0] for r in rows[:5])}")
        return rows[0][0]

    def cluster(self, fingerprint: str, examples: int = 5) -> Cluster:
        if examples < 0:
            raise ValueError("examples must be >= 0")
        fp = self.resolve(fingerprint)
        row = self.conn.execute("SELECT * FROM clusters WHERE fingerprint=?", (fp,)).fetchone()
        return self._cluster_from_row(row, examples)

    def occurrences(self, fingerprint: str | None = None, limit: int | None = None, offset: int = 0) -> list[ErrorEvent]:
        if limit is not None and limit < 0:
            raise ValueError("limit must be >= 0")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        sql = "SELECT event_json FROM occurrences"
        params: list[Any] = []
        if fingerprint:
            sql += " WHERE fingerprint=?"
            params.append(fingerprint)
        sql += " ORDER BY COALESCE(ts, 0) DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        elif offset > 0:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)
        return [ErrorEvent.from_dict(json.loads(r[0])) for r in self.conn.execute(sql, params)]

    def artifacts(self, kind: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT kind, fingerprint, path, detail, created FROM artifacts"
        params: list[Any] = []
        if kind:
            sql += " WHERE kind=?"
            params.append(kind)
        sql += " ORDER BY id"
        out = []
        for r in self.conn.execute(sql, params):
            out.append({"kind": r[0], "fingerprint": r[1], "path": r[2],
                        "detail": json.loads(r[3]) if r[3] else None, "created": r[4]})
        return out

    def stats(self) -> dict[str, Any]:
        occ = self.conn.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM occurrences").fetchone()
        n_clusters = self.conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0]
        by_type = self.conn.execute(
            "SELECT exc_type, SUM(count) FROM clusters GROUP BY exc_type ORDER BY SUM(count) DESC, exc_type"
        ).fetchall()
        by_source = self.conn.execute(
            "SELECT source, COUNT(*) FROM occurrences GROUP BY source ORDER BY COUNT(*) DESC, source"
        ).fetchall()
        return {
            "occurrences": occ[0],
            "clusters": n_clusters,
            "first_seen": occ[1],
            "last_seen": occ[2],
            "by_type": [(r[0], r[1]) for r in by_type],
            "by_source": [(r[0], r[1]) for r in by_source],
        }

    # analysis ----------------------------------------------------------------------------
    def timeline(self, fingerprint: str | None = None, bucket_seconds: int = 86400) -> list[tuple[float, int]]:
        """Occurrence counts per time bucket (only buckets with data), oldest first."""
        if bucket_seconds <= 0:
            raise ValueError("bucket_seconds must be positive")
        sql = "SELECT CAST(ts / ? AS INTEGER) * ?, COUNT(*) FROM occurrences WHERE ts IS NOT NULL"
        params: list[Any] = [bucket_seconds, bucket_seconds]
        if fingerprint:
            sql += " AND fingerprint=?"
            params.append(fingerprint)
        sql += " GROUP BY 1 ORDER BY 1"
        return [(float(r[0]), int(r[1])) for r in self.conn.execute(sql, params)]

    def trend(self, fingerprint: str | None = None, bucket_seconds: int = 86400) -> dict[str, Any]:
        """Dense bucket series between first and last occurrence plus a direction label."""
        points = self.timeline(fingerprint, bucket_seconds)
        if not points:
            return {"buckets": [], "direction": "unknown", "series": []}
        start, end = points[0][0], points[-1][0]
        # Cap to the most recent 400 buckets so recent activity is never truncated away.
        max_buckets = 400
        start = max(start, end - (max_buckets - 1) * bucket_seconds)
        counts = dict(points)
        series = []
        t = start
        while t <= end and len(series) < max_buckets:
            series.append(counts.get(t, 0))
            t += bucket_seconds
        direction = trend_direction(series)
        return {"buckets": [start + i * bucket_seconds for i in range(len(series))], "series": series,
                "direction": direction}

    def related(self, fingerprint: str) -> list[Cluster]:
        """Clusters with the same type and stack signature but a different message template."""
        c = self.cluster(fingerprint, examples=0)
        rows = self.conn.execute(
            "SELECT * FROM clusters WHERE exc_type=? AND stack_signature=? AND fingerprint<>? ORDER BY count DESC",
            (c.exc_type, c.stack_signature, c.fingerprint),
        ).fetchall()
        return [self._cluster_from_row(r, 0) for r in rows]


def trend_direction(series: list[int]) -> str:
    """Classify a count series as rising / falling / steady / new / single."""
    if not series:
        return "unknown"
    if len(series) == 1:
        return "single"
    half = len(series) // 2
    first, second = sum(series[:half]), sum(series[-half:])
    if first == 0 and second > 0:
        return "new"
    if second > first * 1.5:
        return "rising"
    if second * 1.5 < first:
        return "falling"
    return "steady"


def sparkline(series: list[int]) -> str:
    """Unicode sparkline; zero buckets render as a middle dot."""
    blocks = "▁▂▃▄▅▆▇█"
    hi = max(series, default=0)
    if hi <= 0:
        return "·" * len(series)
    return "".join(blocks[min(7, max(0, round(v / hi * 7)))] if v else "·" for v in series)
