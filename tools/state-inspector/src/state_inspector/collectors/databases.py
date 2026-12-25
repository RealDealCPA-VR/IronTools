"""Database collector: SQLite file introspection + detection of well-known DB servers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..models import ColumnInfo, DatabaseServer, DatabasesInfo, IndexInfo, Listener, SQLiteDatabase, TableInfo
from .base import CollectContext, Collected

SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".db3", ".s3db", ".sl3"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".tox", "site-packages", ".mypy_cache", ".pytest_cache"}

WELL_KNOWN_PORTS: dict[int, str] = {
    5432: "postgresql",
    3306: "mysql",
    33060: "mysql-x",
    1433: "mssql",
    1521: "oracle",
    27017: "mongodb",
    6379: "redis",
    11211: "memcached",
    9200: "elasticsearch",
    5984: "couchdb",
    8086: "influxdb",
    9042: "cassandra",
    26257: "cockroachdb",
    7687: "neo4j",
    8123: "clickhouse",
    50000: "db2",
    8529: "arangodb",
    28015: "rethinkdb",
    6333: "qdrant",
    19530: "milvus",
}

PROCESS_ENGINES: dict[str, str] = {
    "postgres": "postgresql",
    "postgres.exe": "postgresql",
    "mysqld": "mysql",
    "mysqld.exe": "mysql",
    "mariadbd": "mysql",
    "sqlservr.exe": "mssql",
    "mongod": "mongodb",
    "mongod.exe": "mongodb",
    "redis-server": "redis",
    "redis-server.exe": "redis",
    "memcached": "memcached",
    "clickhouse-server": "clickhouse",
    "cockroach": "cockroachdb",
    "influxd": "influxdb",
}


def is_sqlite_file(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def find_sqlite_files(root: Path, max_depth: int = 4, max_files: int = 50) -> list[Path]:
    found: list[Path] = []
    seen_dirs: set[Path] = set()

    def walk(d: Path, depth: int) -> None:
        if len(found) >= max_files:
            return
        try:
            real = d.resolve()
        except OSError:
            return
        if real in seen_dirs:
            return
        seen_dirs.add(real)
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for p in entries:
            if len(found) >= max_files:
                return
            try:
                if p.is_dir():
                    if depth < max_depth and p.name not in SKIP_DIRS:
                        walk(p, depth + 1)
                elif p.is_file() and p.suffix.lower() in SQLITE_SUFFIXES and is_sqlite_file(p):
                    found.append(p)
            except OSError:
                continue

    if root.is_file():
        return [root] if is_sqlite_file(root) else []
    walk(root, 0)
    return found


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def inspect_sqlite(path: str | Path, count_rows: bool = True, max_count_rows: int = 5_000_000) -> SQLiteDatabase:
    """Introspect a SQLite database read-only: tables, views, columns, indexes, row counts."""
    p = Path(path)
    db = SQLiteDatabase(path=str(p), size=p.stat().st_size if p.exists() else 0)
    uri = p.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error as exc:
        db.error = str(exc)
        return db
    try:
        conn.execute("PRAGMA query_only = 1")
        uv = conn.execute("PRAGMA user_version").fetchone()
        db.user_version = uv[0] if uv else None
        jm = conn.execute("PRAGMA journal_mode").fetchone()
        db.journal_mode = jm[0] if jm else None
        objs = conn.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for name, typ in objs:
            t = TableInfo(name=name, type=typ)
            for _cid, cname, ctype, notnull, default, pk in conn.execute(f"PRAGMA table_info({_q(name)})"):
                t.columns.append(ColumnInfo(name=cname, type=ctype or "", notnull=bool(notnull), default=default, primary_key=bool(pk)))
            if typ == "table":
                for row in conn.execute(f"PRAGMA index_list({_q(name)})"):
                    iname, unique = row[1], bool(row[2])
                    cols = [r[2] for r in conn.execute(f"PRAGMA index_info({_q(iname)})")]
                    t.indexes.append(IndexInfo(name=iname, unique=unique, columns=[c for c in cols if c is not None]))
                if count_rows:
                    try:
                        row_n = conn.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM {_q(name)} LIMIT {int(max_count_rows)})").fetchone()
                        t.row_count = int(row_n[0]) if row_n else None
                    except sqlite3.Error:
                        t.row_count = None
            db.tables.append(t)
    except sqlite3.Error as exc:
        db.error = str(exc)
    finally:
        conn.close()
    return db


def detect_servers(listeners: list[Listener] | list[dict], process_names: dict[int, str] | None = None) -> list[DatabaseServer]:
    servers: dict[tuple[str, int], DatabaseServer] = {}
    for lst in listeners:
        d = lst if isinstance(lst, dict) else lst.__dict__
        port, pid, proc = d.get("port"), d.get("pid"), d.get("process")
        if not proc and pid and process_names:
            proc = process_names.get(pid)
        engine_by_port = WELL_KNOWN_PORTS.get(port or -1) or None
        engine_by_proc = PROCESS_ENGINES.get((proc or "").lower()) if proc else None
        engine = engine_by_proc or engine_by_port
        if not engine or port is None:
            continue
        evidence = "port+process" if engine_by_port and engine_by_proc else ("process" if engine_by_proc else "port")
        key = (engine, int(port))
        if key in servers:
            continue
        servers[key] = DatabaseServer(engine=engine, port=int(port), address=d.get("address"), pid=pid, process=proc, evidence=evidence)
    return sorted(servers.values(), key=lambda s: (s.port, s.engine))


def collect_databases(ctx: CollectContext) -> Collected:
    warnings: list[str] = []
    info = DatabasesInfo()
    paths: list[Path] = [Path(p) for p in ctx.options.get("sqlite_paths", [])]
    if ctx.options.get("scan_sqlite", True):
        paths.extend(find_sqlite_files(ctx.root, max_depth=int(ctx.options.get("sqlite_depth", 4))))
    seen: set[str] = set()
    for p in paths:
        key = str(p.resolve())
        if key in seen:
            continue
        seen.add(key)
        info.sqlite.append(inspect_sqlite(p, count_rows=ctx.options.get("count_rows", True)))
    if ctx.options.get("detect_servers", True):
        listeners = ctx.cache.get("listeners")
        if listeners is None:
            try:
                from .network import list_listeners

                listeners, _, w = list_listeners(ctx)
                warnings.extend(w)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"server detection skipped: {exc}")
                listeners = []
        info.servers = detect_servers(listeners, ctx.cache.get("process_names"))
    return Collected(info, backend="sqlite3", warnings=warnings)
