"""Regenerate the example snapshots (deterministic, hand-authored state)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def ok(data, backend):
    return {"ok": True, "data": data, "error": None, "warnings": [], "backend": backend, "duration_ms": 1.0}


BEFORE = {
    "schema": "irontools.state-inspector/snapshot",
    "version": 1,
    "created": 1766600000.0,
    "duration_ms": 900.0,
    "host": "devbox",
    "platform": "linux",
    "python": "3.12.1",
    "root": "/home/dev/shop",
    "collectors": {
        "system": ok({"hostname": "devbox", "os": "Linux", "os_release": "6.8.0", "os_version": "#1 SMP", "platform": "linux",
                      "machine": "x86_64", "python_version": "3.12.1", "python_implementation": "CPython", "cpu_count": 8,
                      "memory_total": 17179869184, "memory_available": 8589934592, "memory_percent": 50.0,
                      "boot_time": 1766500000.0, "uptime_seconds": 100000.0, "load_average": [0.5, 0.4, 0.3],
                      "disks": [{"mount": "/", "total": 500000000000, "used": 200000000000, "free": 300000000000, "percent": 40.0, "fstype": "ext4"}]}, "psutil"),
        "processes": ok([
            {"pid": 1, "name": "systemd", "ppid": 0, "cmdline": "/sbin/init", "user": "root", "status": "sleeping", "cpu_percent": None, "memory_rss": 12000000, "memory_percent": 0.1, "started": None},
            {"pid": 812, "name": "sshd", "ppid": 1, "cmdline": "/usr/sbin/sshd -D", "user": "root", "status": "sleeping", "cpu_percent": None, "memory_rss": 7000000, "memory_percent": 0.0, "started": None},
            {"pid": 1500, "name": "postgres", "ppid": 1, "cmdline": "/usr/lib/postgresql/16/bin/postgres -D /var/lib/postgresql/16/main", "user": "postgres", "status": "sleeping", "cpu_percent": None, "memory_rss": 30000000, "memory_percent": 0.2, "started": None},
            {"pid": 4242, "name": "python3", "ppid": 1400, "cmdline": "python3 manage.py runserver 0.0.0.0:8000", "user": "dev", "status": "running", "cpu_percent": None, "memory_rss": 65000000, "memory_percent": 0.4, "started": None},
        ], "psutil"),
        "network": ok([
            {"protocol": "tcp", "address": "0.0.0.0", "port": 22, "pid": 812, "process": "sshd", "state": "LISTEN"},
            {"protocol": "tcp", "address": "127.0.0.1", "port": 5432, "pid": 1500, "process": "postgres", "state": "LISTEN"},
            {"protocol": "tcp", "address": "0.0.0.0", "port": 8000, "pid": 4242, "process": "python3", "state": "LISTEN"},
        ], "ss"),
        "services": ok([
            {"name": "cron", "status": "running", "display_name": "Regular background program processing daemon", "manager": "systemd", "pid": None, "start_type": None, "raw_state": "loaded active running"},
            {"name": "postgresql@16-main", "status": "running", "display_name": "PostgreSQL Cluster 16-main", "manager": "systemd", "pid": None, "start_type": None, "raw_state": "loaded active running"},
            {"name": "redis-server", "status": "stopped", "display_name": "Advanced key-value store", "manager": "systemd", "pid": None, "start_type": None, "raw_state": "loaded inactive dead"},
            {"name": "ssh", "status": "running", "display_name": "OpenBSD Secure Shell server", "manager": "systemd", "pid": None, "start_type": None, "raw_state": "loaded active running"},
        ], "systemd"),
        "runtimes": ok([
            {"name": "python", "found": True, "path": "/usr/bin/python3", "version": "3.12.1", "raw": "Python 3.12.1", "error": None},
            {"name": "node", "found": True, "path": "/usr/bin/node", "version": "20.11.1", "raw": "v20.11.1", "error": None},
            {"name": "git", "found": True, "path": "/usr/bin/git", "version": "2.43.0", "raw": "git version 2.43.0", "error": None},
            {"name": "docker", "found": False, "path": None, "version": None, "raw": None, "error": None},
        ], "path-probe"),
        "environment": ok({"variables": [
            {"name": "DATABASE_URL", "value": "postgres://shop:****@localhost:5432/shop", "masked": True},
            {"name": "DJANGO_SETTINGS_MODULE", "value": "shop.settings.dev", "masked": False},
            {"name": "SECRET_KEY", "value": "****(50 chars)", "masked": True},
        ], "path_entries": [{"path": "/usr/bin", "exists": True}], "masked_count": 2}, "os.environ"),
        "databases": ok({"sqlite": [{"path": "/home/dev/shop/db.sqlite3", "size": 131072, "user_version": 0, "journal_mode": "wal", "error": None,
                                     "tables": [{"name": "orders", "type": "table", "row_count": 120,
                                                 "columns": [{"name": "id", "type": "INTEGER", "notnull": False, "default": None, "primary_key": True},
                                                             {"name": "total", "type": "REAL", "notnull": True, "default": None, "primary_key": False}],
                                                 "indexes": []}]}],
                         "servers": [{"engine": "postgresql", "port": 5432, "address": "127.0.0.1", "pid": 1500, "process": "postgres", "evidence": "port+process"}]}, "sqlite3"),
        "dependencies": ok({"root": "/home/dev/shop", "manifests": ["requirements.txt"], "python": "/home/dev/shop/.venv/bin/python",
                            "checked_ecosystems": ["python"],
                            "declared": [{"name": "Django", "spec": ">=5.0,<5.1", "ecosystem": "python", "source": "requirements.txt", "kind": "runtime", "marker": None, "extras": [], "locked_version": None},
                                         {"name": "psycopg", "spec": ">=3.1", "ecosystem": "python", "source": "requirements.txt", "kind": "runtime", "marker": None, "extras": [], "locked_version": None}],
                            "installed": [{"name": "Django", "version": "5.0.6", "ecosystem": "python", "location": None},
                                          {"name": "psycopg", "version": "3.1.18", "ecosystem": "python", "location": None}],
                            "issues": []}, "manifests+importlib.metadata"),
        "git": ok({"is_repo": True, "root": "/home/dev/shop", "branch": "main", "head": "a1b2c3d4e5", "detached": False, "upstream": "origin/main",
                   "ahead": 0, "behind": 0, "dirty": False, "staged": [], "unstaged": [], "untracked": [], "conflicted": [], "stash_count": 0,
                   "remotes": {"origin": "https://example.invalid/shop.git"},
                   "last_commit": {"sha": "a1b2c3d4e5", "author": "Dev", "email": "dev@example.invalid", "date": "2026-12-23T18:00:00+00:00", "subject": "Add order totals"}}, "git"),
    },
}

AFTER = copy.deepcopy(BEFORE)
AFTER["created"] = 1766603600.0
c = AFTER["collectors"]
# the dev server was restarted on a new port, a celery worker started, redis came up
c["processes"]["data"] = [p for p in c["processes"]["data"] if p["pid"] != 4242] + [
    {"pid": 5001, "name": "python3", "ppid": 1400, "cmdline": "python3 manage.py runserver 0.0.0.0:8001", "user": "dev", "status": "running", "cpu_percent": None, "memory_rss": 66000000, "memory_percent": 0.4, "started": None},
    {"pid": 5002, "name": "celery", "ppid": 1400, "cmdline": "celery -A shop worker", "user": "dev", "status": "sleeping", "cpu_percent": None, "memory_rss": 90000000, "memory_percent": 0.5, "started": None},
    {"pid": 5003, "name": "redis-server", "ppid": 1, "cmdline": "/usr/bin/redis-server 127.0.0.1:6379", "user": "redis", "status": "sleeping", "cpu_percent": None, "memory_rss": 9000000, "memory_percent": 0.1, "started": None},
]
c["network"]["data"] = [n for n in c["network"]["data"] if n["port"] != 8000] + [
    {"protocol": "tcp", "address": "0.0.0.0", "port": 8001, "pid": 5001, "process": "python3", "state": "LISTEN"},
    {"protocol": "tcp", "address": "127.0.0.1", "port": 6379, "pid": 5003, "process": "redis-server", "state": "LISTEN"},
]
for s in c["services"]["data"]:
    if s["name"] == "redis-server":
        s["status"] = "running"
        s["raw_state"] = "loaded active running"
c["databases"]["data"]["servers"].append({"engine": "redis", "port": 6379, "address": "127.0.0.1", "pid": 5003, "process": "redis-server", "evidence": "port+process"})
c["databases"]["data"]["sqlite"][0]["tables"][0]["row_count"] = 135
c["databases"]["data"]["sqlite"][0]["tables"][0]["columns"].append({"name": "status", "type": "TEXT", "notnull": False, "default": "'new'", "primary_key": False})
dep = c["dependencies"]["data"]
dep["declared"].append({"name": "celery", "spec": ">=5.3", "ecosystem": "python", "source": "requirements.txt", "kind": "runtime", "marker": None, "extras": [], "locked_version": None})
dep["declared"].append({"name": "redis", "spec": ">=5", "ecosystem": "python", "source": "requirements.txt", "kind": "runtime", "marker": None, "extras": [], "locked_version": None})
dep["installed"].append({"name": "celery", "version": "5.3.6", "ecosystem": "python", "location": None})
dep["installed"][0]["version"] = "5.1.0"
dep["issues"] = [
    {"name": "Django", "ecosystem": "python", "issue": "version_mismatch", "severity": "error", "spec": ">=5.0,<5.1", "installed": "5.1.0", "locked": None, "source": "requirements.txt", "message": "installed 5.1.0 does not satisfy >=5.0,<5.1"},
    {"name": "redis", "ecosystem": "python", "issue": "missing", "severity": "error", "spec": ">=5", "installed": None, "locked": None, "source": "requirements.txt", "message": "redis is declared (runtime) but not installed"},
]
g = c["git"]["data"]
g.update({"branch": "feature/celery", "dirty": True, "unstaged": ["requirements.txt", "shop/settings/dev.py"], "untracked": ["shop/tasks.py"], "ahead": 1})
c["environment"]["data"]["variables"].append({"name": "CELERY_BROKER_URL", "value": "redis://localhost:6379/0", "masked": False})

if __name__ == "__main__":
    (HERE / "before.json").write_text(json.dumps(BEFORE, indent=2) + "\n", encoding="utf-8")
    (HERE / "after.json").write_text(json.dumps(AFTER, indent=2) + "\n", encoding="utf-8")
    print("wrote before.json and after.json")
