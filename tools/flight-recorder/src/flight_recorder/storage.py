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
from typing import Any, Iterator

from .trace import Run, TraceError, load_run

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
    def from_run(cls, run: Run, path: Path | str) -> "RunRecord":
        llm = run.llm_calls
        return cls(
            run_id=run.run_id,
            path=str(path),
            goal=run.goal,
            agent=run.agent,
            status=run.status,
            started=run.started,
            ended=run.ended,
            duration_ms=run.duration_ms,
            n_events=len(run.events),
            n_tool_calls=len(run.tool_calls),
            n_llm_calls=len(llm),
            n_errors=len(run.of_type("error")),
            tokens_in=sum(int(e.data.get("tokens_in", 0) or 0) for e in llm),
            tokens_out=sum(int(e.data.get("tokens_out", 0) or 0) for e in llm),
        )


class RunStore:
    """A directory of runs with an SQLite index."""

    def __init__(self, root: str | Path, *, create: bool = True) -> None:
        self.root = Path(root)
        if create:
            (self.root / "runs").mkdir(parents=True, exist_ok=True)
        elif not self.root.exists():
            raise FileNotFoundError(self.root)
        self.db_path = self.root / "index.sqlite"
        with closing(self._connect()) as con:
            con.executescript(SCHEMA)
            con.commit()

    # ----------------------------------------------------------- plumbing
    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=30)
        con.row_factory = sqlite3.Row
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
    def index_run(self, run: Run, path: Path | str) -> RunRecord:
        rec = RunRecord.from_run(run, self._rel(Path(path)))
        d = rec.to_dict()
        cols = ",".join(d)
        marks = ",".join("?" for _ in d)
        with closing(self._connect()) as con:
            con.execute(f"INSERT OR REPLACE INTO runs ({cols}) VALUES ({marks})", list(d.values()))
            con.commit()
        return rec

    def index_path(self, path: str | Path) -> RunRecord:
        p = Path(path)
        return self.index_run(load_run(p), p)

    def import_run(self, path: str | Path, *, copy: bool = True) -> RunRecord:
        """Add an existing IronTrace file to the store (copied into ``runs/`` by default)."""
        src = Path(path)
        run = load_run(src)
        dest = self.path_for(run.run_id) if copy else src
        if copy and src.resolve() != dest.resolve():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        return self.index_run(run, dest)

    def reindex(self) -> list[RunRecord]:
        """Rebuild the index from every ``*.jsonl`` under the store root."""
        records: list[RunRecord] = []
        for p in sorted(self.root.rglob("*.jsonl")):
            if not p.is_file():
                continue
            try:
                records.append(RunRecord.from_run(load_run(p), self._rel(p)))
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
    ) -> list[RunRecord]:
        """Filter the index. All filters are optional and combined with AND."""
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
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with closing(self._connect()) as con:
            rows = con.execute(sql, params).fetchall()
        return [RunRecord(**dict(r)) for r in rows]

    def __iter__(self) -> Iterator[RunRecord]:
        return iter(self.query())

    def __len__(self) -> int:
        with closing(self._connect()) as con:
            return int(con.execute("SELECT COUNT(*) FROM runs").fetchone()[0])

    def runs(self, **filters: Any) -> Iterator[Run]:
        for rec in self.query(**filters):
            yield load_run(self._abs(rec.path))
