"""Run storage: a directory of IronTrace files plus a SQLite index for fast queries.

Layout::

    <root>/
      index.sqlite
      runs/<run_id>.jsonl

Any ``*.jsonl`` placed anywhere under ``<root>`` can be (re)indexed with
:meth:`RunStore.reindex`, so a plain folder of traces works as a store too.
"""
from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator

from .trace import Event, Run, TraceError, iter_events, load_run

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id       TEXT PRIMARY KEY,
    path         TEXT NOT NULL,
    goal         TEXT,
    agent        TEXT,
    status       TEXT,
    started      REAL,
    ended        REAL,
    duration_ms  REAL,
    n_events     INTEGER,
    n_tool_calls INTEGER,
    n_llm_calls  INTEGER,
    n_errors     INTEGER,
    tokens_in    INTEGER,
    tokens_out   INTEGER
);
CREATE INDEX IF NOT EXISTS runs_status ON runs(status);
CREATE INDEX IF NOT EXISTS runs_agent ON runs(agent);
CREATE INDEX IF NOT EXISTS runs_started ON runs(started);
CREATE INDEX IF NOT EXISTS runs_status_started ON runs(status, started);
CREATE INDEX IF NOT EXISTS runs_agent_started ON runs(agent, started);
"""

ORDER_COLUMNS = {"started", "ended", "duration_ms", "n_events", "n_tool_calls", "n_llm_calls",
                 "n_errors", "tokens_in", "tokens_out", "run_id", "goal", "agent", "status"}

_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_filename(name: str, fallback: str = "run") -> str:
    """Sanitize an identifier into a portable, cross-platform filename stem."""
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name).strip(".")
    if not safe or safe.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        safe = f"_{safe}" if safe else fallback
    return safe


@dataclass
class RunRecord:
    """One row of the run index."""

    run_id: str
    path: str
    goal: str
    agent: str
    status: str
    started: float
    ended: float
    duration_ms: float
    n_events: int
    n_tool_calls: int
    n_llm_calls: int
    n_errors: int
    tokens_in: int
    tokens_out: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_events(cls, events: Iterable[Event], path: Path | str) -> "RunRecord":
        """Build an index record in a single O(1)-memory streaming pass."""
        first: Event | None = None
        last: Event | None = None
        n_events = 0
        n_tool_calls = 0
        n_llm_calls = 0
        n_errors = 0
        tokens_in = 0
        tokens_out = 0
        for e in events:
            if first is None:
                first = e
            last = e
            n_events += 1
            if e.type == "tool_call":
                n_tool_calls += 1
            elif e.type == "llm_call":
                n_llm_calls += 1
                tokens_in += int(e.data.get("tokens_in", 0) or 0)
                tokens_out += int(e.data.get("tokens_out", 0) or 0)
            elif e.type == "error":
                n_errors += 1
        if first is None or last is None:
            raise TraceError(f"{path}: no events")
        goal = str(first.data.get("goal", "")) if first.type == "run_start" else ""
        agent = str(first.data.get("agent", "")) if first.type == "run_start" else ""
        status = str(last.data.get("status", "unknown")) if last.type == "run_end" else "incomplete"
        return cls(
            run_id=first.run_id,
            path=str(path),
            goal=goal,
            agent=agent,
            status=status,
            started=first.ts,
            ended=last.ts,
            duration_ms=round((last.ts - first.ts) * 1000.0, 3),
            n_events=n_events,
            n_tool_calls=n_tool_calls,
            n_llm_calls=n_llm_calls,
            n_errors=n_errors,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )

    @classmethod
    def from_run(cls, run: Run, path: Path | str) -> "RunRecord":
        if not run.events:
            return cls(
                run_id="", path=str(path), goal="", agent="", status="incomplete",
                started=0.0, ended=0.0, duration_ms=0.0, n_events=0,
                n_tool_calls=0, n_llm_calls=0, n_errors=0, tokens_in=0, tokens_out=0,
            )
        return cls.from_events(run.events, path)


class RunStore:
    """A directory of runs with an SQLite index (WAL mode)."""

    def __init__(self, root: str | Path, *, create: bool = True) -> None:
        self.root = Path(root)
        if create:
            (self.root / "runs").mkdir(parents=True, exist_ok=True)
        elif not self.root.exists():
            raise FileNotFoundError(self.root)
        self.db_path = self.root / "index.sqlite"
        with closing(self._connect()) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            con.executescript(SCHEMA)
            con.commit()

    # ----------------------------------------------------------- plumbing
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    def path_for(self, run_id: str) -> Path:
        return self.root / "runs" / f"{safe_filename(run_id)}.jsonl"

    def _rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return str(path.resolve())

    def _abs(self, stored: str) -> Path:
        p = Path(stored)
        return p if p.is_absolute() else self.root / p

    # ------------------------------------------------------------ writing
    def _write_record(self, rec: RunRecord) -> RunRecord:
        d = rec.to_dict()
        cols = ",".join(d)
        marks = ",".join("?" for _ in d)
        with closing(self._connect()) as con:
            con.execute(f"INSERT OR REPLACE INTO runs ({cols}) VALUES ({marks})", list(d.values()))
            con.commit()
        return rec

    def index_run(self, run: Run, path: Path | str) -> RunRecord:
        rec = RunRecord.from_run(run, self._rel(Path(path)))
        return self._write_record(rec)

    def index_path(self, path: str | Path) -> RunRecord:
        p = Path(path)
        rec = RunRecord.from_events(iter_events(p), self._rel(p))
        return self._write_record(rec)

    def import_run(self, path: str | Path, *, copy: bool = True) -> RunRecord:
        """Add an existing IronTrace file to the store (copied into ``runs/`` by default)."""
        src = Path(path)
        rec = RunRecord.from_events(iter_events(src), self._rel(src))
        dest = self.path_for(rec.run_id) if copy else src
        if copy and src.resolve() != dest.resolve():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        rec.path = self._rel(dest)
        return self._write_record(rec)

    def reindex(self) -> list[RunRecord]:
        """Rebuild the index from every ``*.jsonl`` under the store root using streaming I/O."""
        records: list[RunRecord] = []
        for p in sorted(self.root.rglob("*.jsonl")):
            if not p.is_file():
                continue
            try:
                records.append(RunRecord.from_events(iter_events(p), self._rel(p)))
            except (TraceError, OSError, ValueError):
                continue
        with closing(self._connect()) as con:
            con.execute("DELETE FROM runs")
            for rec in records:
                d = rec.to_dict()
                cols = ",".join(d)
                marks = ",".join("?" for _ in d)
                con.execute(f"INSERT OR REPLACE INTO runs ({cols}) VALUES ({marks})", list(d.values()))
            con.commit()
        return records

    def delete(self, run_id: str, *, remove_file: bool = False) -> bool:
        rec = self.get(run_id)
        if rec is None:
            return False
        with closing(self._connect()) as con:
            con.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
            con.commit()
        if remove_file:
            self._abs(rec.path).unlink(missing_ok=True)
        return True

    # ------------------------------------------------------------ reading
    def get(self, run_id: str) -> RunRecord | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return RunRecord(**dict(row)) if row else None

    def resolve(self, ref: str) -> Path:
        """Resolve a run id, unique run-id prefix, or file path to a trace path."""
        p = Path(ref)
        if p.suffix == ".jsonl" and p.is_file():
            return p
        rec = self.get(ref) if ref else None
        if rec is None and ref:
            with closing(self._connect()) as con:
                rows = con.execute(
                    "SELECT * FROM runs WHERE substr(run_id, 1, length(?)) = ?",
                    (ref, ref),
                ).fetchall()
            if len(rows) == 1:
                rec = RunRecord(**dict(rows[0]))
            elif len(rows) > 1:
                raise KeyError(f"ambiguous run id prefix {ref!r} ({len(rows)} matches)")
        if rec is None:
            raise KeyError(f"no run {ref!r} in store {self.root}")
        return self._abs(rec.path)

    def load(self, ref: str) -> Run:
        return load_run(self.resolve(ref))

    def query(
        self,
        *,
        status: str | None = None,
        agent: str | None = None,
        goal_contains: str | None = None,
        since: float | None = None,
        until: float | None = None,
        min_duration_ms: float | None = None,
        max_duration_ms: float | None = None,
        has_errors: bool | None = None,
        order_by: str = "started",
        descending: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[RunRecord]:
        """Filter the index. All filters are optional and combined with AND."""
        if limit is not None and int(limit) < 0:
            raise ValueError("limit must be >= 0")
        if int(offset) < 0:
            raise ValueError("offset must be >= 0")
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("status = ?")
            params.append(status)
        if agent:
            where.append("agent = ?")
            params.append(agent)
        if goal_contains:
            where.append("INSTR(LOWER(goal), ?) > 0")
            params.append(goal_contains.lower())
        if since is not None:
            where.append("started >= ?")
            params.append(since)
        if until is not None:
            where.append("started <= ?")
            params.append(until)
        if min_duration_ms is not None:
            where.append("duration_ms >= ?")
            params.append(min_duration_ms)
        if max_duration_ms is not None:
            where.append("duration_ms <= ?")
            params.append(max_duration_ms)
        if has_errors is True:
            where.append("n_errors > 0")
        elif has_errors is False:
            where.append("n_errors = 0")
        if order_by not in ORDER_COLUMNS:
            raise ValueError(f"cannot order by {order_by!r}")
        sql = "SELECT * FROM runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order_by} {'DESC' if descending else 'ASC'}, run_id ASC"
        off = int(offset)
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
            if off:
                sql += " OFFSET ?"
                params.append(off)
        elif off:
            sql += " LIMIT -1 OFFSET ?"
            params.append(off)
        with closing(self._connect()) as con:
            rows = con.execute(sql, params).fetchall()
        return [RunRecord(**dict(r)) for r in rows]

    def list_runs(
        self,
        *,
        status: str | None = None,
        agent: str | None = None,
        goal_contains: str | None = None,
        since: float | None = None,
        until: float | None = None,
        min_duration_ms: float | None = None,
        max_duration_ms: float | None = None,
        has_errors: bool | None = None,
        order_by: str = "started",
        descending: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[RunRecord]:
        """List indexed runs with optional filtering, ordering, and ``offset`` pagination."""
        return self.query(
            status=status,
            agent=agent,
            goal_contains=goal_contains,
            since=since,
            until=until,
            min_duration_ms=min_duration_ms,
            max_duration_ms=max_duration_ms,
            has_errors=has_errors,
            order_by=order_by,
            descending=descending,
            limit=limit,
            offset=offset,
        )

    def __iter__(self) -> Iterator[RunRecord]:
        return iter(self.query())

    def __len__(self) -> int:
        with closing(self._connect()) as con:
            return int(con.execute("SELECT COUNT(*) FROM runs").fetchone()[0])

    def runs(self, **filters: Any) -> Iterator[Run]:
        for rec in self.query(**filters):
            yield load_run(self._abs(rec.path))
