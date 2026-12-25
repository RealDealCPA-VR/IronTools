"""SQLite storage for the index."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS repo(
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, root TEXT NOT NULL, package TEXT, indexed_at REAL);
CREATE TABLE IF NOT EXISTS file(
    id INTEGER PRIMARY KEY, repo_id INTEGER NOT NULL REFERENCES repo(id) ON DELETE CASCADE,
    path TEXT NOT NULL, lang TEXT, module TEXT, sha256 TEXT, size INTEGER, lines INTEGER, error TEXT,
    exports TEXT, all_names TEXT, UNIQUE(repo_id, path));
CREATE TABLE IF NOT EXISTS symbol(
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES file(id) ON DELETE CASCADE, repo_id INTEGER,
    name TEXT, qualname TEXT, kind TEXT, line INTEGER, end_line INTEGER, col INTEGER, signature TEXT,
    docstring TEXT, comments TEXT, decorators TEXT, bases TEXT, parent TEXT, exported INTEGER, is_async INTEGER);
CREATE TABLE IF NOT EXISTS ref(
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES file(id) ON DELETE CASCADE, scope TEXT,
    scope_id INTEGER, name TEXT, kind TEXT, line INTEGER, col INTEGER, target_id INTEGER, confidence REAL);
CREATE TABLE IF NOT EXISTS import_edge(
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES file(id) ON DELETE CASCADE, module TEXT,
    name TEXT, alias TEXT, kind TEXT, line INTEGER, raw TEXT, level INTEGER, target_file_id INTEGER,
    target_symbol_id INTEGER, external INTEGER);
CREATE TABLE IF NOT EXISTS call_edge(
    id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES file(id) ON DELETE CASCADE, caller_id INTEGER,
    callee_id INTEGER, callee_name TEXT, kind TEXT, line INTEGER, confidence REAL);
CREATE TABLE IF NOT EXISTS inherit_edge(
    child_id INTEGER NOT NULL REFERENCES symbol(id) ON DELETE CASCADE,
    parent_id INTEGER NOT NULL REFERENCES symbol(id) ON DELETE CASCADE, PRIMARY KEY(child_id, parent_id));
CREATE TABLE IF NOT EXISTS search_doc(
    symbol_id INTEGER PRIMARY KEY REFERENCES symbol(id) ON DELETE CASCADE,
    name_t TEXT, qual_t TEXT, sig_t TEXT, doc_t TEXT, comment_t TEXT);
CREATE TABLE IF NOT EXISTS embedding(
    symbol_id INTEGER PRIMARY KEY REFERENCES symbol(id) ON DELETE CASCADE, vec BLOB);
CREATE INDEX IF NOT EXISTS ix_symbol_name ON symbol(name);
CREATE INDEX IF NOT EXISTS ix_symbol_file ON symbol(file_id);
CREATE INDEX IF NOT EXISTS ix_symbol_repo ON symbol(repo_id);
CREATE INDEX IF NOT EXISTS ix_symbol_qualname ON symbol(qualname);
CREATE INDEX IF NOT EXISTS ix_file_repo_lang ON file(repo_id, lang);
CREATE INDEX IF NOT EXISTS ix_ref_target ON ref(target_id);
CREATE INDEX IF NOT EXISTS ix_ref_file ON ref(file_id);
CREATE INDEX IF NOT EXISTS ix_call_caller ON call_edge(caller_id);
CREATE INDEX IF NOT EXISTS ix_call_callee ON call_edge(callee_id);
CREATE INDEX IF NOT EXISTS ix_import_file ON import_edge(file_id);
CREATE INDEX IF NOT EXISTS ix_import_target ON import_edge(target_file_id);
"""


def fts5_available(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._kc_fts_probe USING fts5(x)")
        conn.execute("DROP TABLE IF EXISTS temp._kc_fts_probe")
        return True
    except sqlite3.OperationalError:
        return False


class Store:
    def __init__(self, path: str | Path, use_fts: bool | None = None, read_only: bool = False):
        self.path = str(path)
        self.read_only = read_only
        self._closed = False
        if not read_only and self.path != ":memory:" and not self.path.startswith("file:"):
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            if read_only:
                existing = self.get_meta("fts")
                self.fts = (existing == "1") and fts5_available(self.conn)
                if use_fts is False:
                    self.fts = False
            else:
                if self.path == ":memory:":
                    self.conn.execute("PRAGMA journal_mode = MEMORY")
                    self.conn.execute("PRAGMA synchronous = OFF")
                else:
                    self.conn.execute("PRAGMA journal_mode = WAL")
                    self.conn.execute("PRAGMA synchronous = NORMAL")
                self.conn.executescript(SCHEMA)
                existing = self.get_meta("fts")
                if existing is not None:
                    self.fts = (existing == "1") and fts5_available(self.conn)
                else:
                    self.fts = fts5_available(self.conn) if use_fts is None else (use_fts and fts5_available(self.conn))
                    self.set_meta("fts", "1" if self.fts else "0")
                    self.set_meta("schema_version", str(SCHEMA_VERSION))
                if self.fts:
                    self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS symbol_fts USING fts5(terms, tokenize='unicode61')")
                self.conn.commit()
        except Exception:
            self._closed = True
            self.conn.close()
            raise

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))

    def get_json(self, key: str, default: Any = None) -> Any:
        v = self.get_meta(key)
        return json.loads(v) if v else default

    def set_json(self, key: str, value: Any) -> None:
        self.set_meta(key, json.dumps(value))

    # ------------------------------------------------------------------ repos / files
    def upsert_repo(self, name: str, root: str, package: str | None, ts: float) -> int:
        row = self.conn.execute("SELECT id FROM repo WHERE name = ?", (name,)).fetchone()
        if row:
            self.conn.execute("UPDATE repo SET root = ?, package = ?, indexed_at = ? WHERE id = ?", (root, package, ts, row[0]))
            return int(row[0])
        cur = self.conn.execute("INSERT INTO repo(name, root, package, indexed_at) VALUES (?, ?, ?, ?)", (name, root, package, ts))
        return int(cur.lastrowid)

    def file_hashes(self, repo_id: int) -> dict[str, tuple[int, str]]:
        return {r["path"]: (r["id"], r["sha256"]) for r in
                self.conn.execute("SELECT id, path, sha256 FROM file WHERE repo_id = ?", (repo_id,))}

    def delete_file(self, file_id: int) -> None:
        if self.fts:
            self.conn.execute("DELETE FROM symbol_fts WHERE rowid IN (SELECT id FROM symbol WHERE file_id = ?)", (file_id,))
        self.conn.execute("DELETE FROM file WHERE id = ?", (file_id,))

    def delete_repo(self, name: str) -> bool:
        row = self.conn.execute("SELECT id FROM repo WHERE name = ?", (name,)).fetchone()
        if not row:
            return False
        for (fid,) in self.conn.execute("SELECT id FROM file WHERE repo_id = ?", (row[0],)).fetchall():
            self.delete_file(fid)
        self.conn.execute("DELETE FROM repo WHERE id = ?", (row[0],))
        return True

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if not self.read_only:
                self.conn.commit()
                if self.path != ":memory:":
                    try:
                        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    except sqlite3.Error:
                        pass
        finally:
            self.conn.close()

    def q(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()
