"""Persistence of per-item results: ``results.jsonl`` (append-only) + ``results.db`` (SQLite).

The JSONL file is the source of truth and is written (and flushed) as each result arrives, so
an interrupted run loses at most the in-flight calls. ``results.db`` mirrors it for ad-hoc
SQL. ``run.json`` holds the run configuration and environment.
"""
from __future__ import annotations

import json
import platform
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

RESULTS_JSONL = "results.jsonl"
RESULTS_DB = "results.db"
RUN_JSON = "run.json"


@dataclass
class ItemResult:
    model: str
    item_id: str
    category: str
    suite: str = ""
    ok: bool = True  # the call succeeded (independent of correctness)
    score: float = 0.0
    passed: bool = False
    latency_ms: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_per_sec: float = 0.0
    attempts: int = 1
    error: str | None = None
    detail: str = ""
    response: str = ""
    ts: float = field(default_factory=time.time)
    run_id: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.model, self.item_id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ItemResult":
        known = set(cls.__dataclass_fields__)  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


_COLUMNS = ["run_id", "model", "item_id", "category", "suite", "ok", "score", "passed", "latency_ms", "tokens_in",
            "tokens_out", "tokens_per_sec", "attempts", "error", "detail", "response", "ts"]


def environment() -> dict[str, Any]:
    return {"python": sys.version.split()[0], "platform": platform.platform(), "machine": platform.machine()}


class ResultStore:
    """Append-only result store for one run directory."""

    def __init__(self, run_dir: str | Path, *, sqlite: bool = True) -> None:
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.jsonl_path = self.run_dir / RESULTS_JSONL
        self.db_path = self.run_dir / RESULTS_DB
        self.meta_path = self.run_dir / RUN_JSON
        self._fh = None
        self._db: sqlite3.Connection | None = None
        if sqlite:
            self._db = sqlite3.connect(str(self.db_path))
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS results (run_id TEXT, model TEXT, item_id TEXT, category TEXT, "
                "suite TEXT, ok INTEGER, score REAL, passed INTEGER, latency_ms REAL, tokens_in INTEGER, "
                "tokens_out INTEGER, tokens_per_sec REAL, attempts INTEGER, error TEXT, detail TEXT, "
                "response TEXT, ts REAL, PRIMARY KEY (model, item_id))")
            self._db.commit()

    # -- metadata
    def read_meta(self) -> dict[str, Any]:
        if self.meta_path.exists():
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        return {}

    def write_meta(self, meta: dict[str, Any]) -> None:
        tmp = self.meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.meta_path)

    def update_meta(self, **fields: Any) -> dict[str, Any]:
        meta = self.read_meta()
        meta.update(fields)
        self.write_meta(meta)
        return meta

    # -- results
    def append(self, result: ItemResult) -> None:
        if self._fh is None:
            self._fh = open(self.jsonl_path, "a", encoding="utf-8")
        self._fh.write(json.dumps(result.to_dict(), ensure_ascii=False) + "\n")
        self._fh.flush()
        if self._db is not None:
            row = result.to_dict()
            self._db.execute(
                f"INSERT OR REPLACE INTO results ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))})",
                [int(row[c]) if isinstance(row[c], bool) else row[c] for c in _COLUMNS])
            self._db.commit()

    def extend(self, results: Iterable[ItemResult]) -> None:
        for r in results:
            self.append(r)

    def load(self) -> list[ItemResult]:
        return load_results(self.run_dir)

    def completed_keys(self) -> set[tuple[str, str]]:
        """Keys of items that finished with a successful call (errors are retried on resume)."""
        return {r.key for r in self.load() if r.ok}

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        if self._db is not None:
            self._db.close()
            self._db = None

    def __enter__(self) -> "ResultStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def load_results(run_dir: str | Path) -> list[ItemResult]:
    """Load results (last record per (model, item) wins); tolerate a truncated final line."""
    run_dir = Path(run_dir)
    path = run_dir / RESULTS_JSONL
    latest: dict[tuple[str, str], ItemResult] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                if not isinstance(raw, dict):
                    continue
                r = ItemResult.from_dict(raw)
            except (json.JSONDecodeError, TypeError, AttributeError):
                continue  # partial write from an interrupted run
            latest[r.key] = r
    elif (run_dir / RESULTS_DB).exists():
        con = sqlite3.connect(str(run_dir / RESULTS_DB))
        try:
            for row in con.execute(f"SELECT {', '.join(_COLUMNS)} FROM results"):
                d = dict(zip(_COLUMNS, row))
                d["ok"], d["passed"] = bool(d["ok"]), bool(d["passed"])
                r = ItemResult.from_dict(d)
                latest[r.key] = r
        finally:
            con.close()
    else:
        raise FileNotFoundError(f"no results found in {run_dir}")
    return list(latest.values())


def load_meta(run_dir: str | Path) -> dict[str, Any]:
    path = Path(run_dir) / RUN_JSON
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
