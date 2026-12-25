from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from state_inspector import runner as runner_mod
from state_inspector.collectors import COLLECTORS, CollectContext, collect
from state_inspector.collectors.databases import detect_servers, find_sqlite_files, inspect_sqlite
from state_inspector.collectors.runtimes import RUNTIMES, extract_version
from state_inspector.models import CommandResult
from state_inspector.runner import FakeRunner, run_command

SAMPLES = Path(__file__).resolve().parent / "samples"


def s(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


def ctx_for(platform: str, responses: dict, tmp_path: Path | None = None, **options) -> CollectContext:
    return CollectContext(
        root=tmp_path or Path.cwd(),
        runner=FakeRunner(responses),
        platform=platform,
        use_psutil=False,
        options=options,
    )


# ----------------------------------------------------------------------------- runner


def test_run_command_success_and_failure():
    r = run_command([sys.executable, "-c", "print('hi')"], timeout=20)
    assert r.ok and r.stdout.strip() == "hi"
    r = run_command(["definitely-not-a-real-binary-xyz"], timeout=5)
    assert not r.ok and r.error
    r = run_command([sys.executable, "-c", "import sys; sys.exit(3)"], timeout=20)
    assert r.returncode == 3 and not r.ok


def test_run_command_timeout():
    r = run_command([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.5)
    assert r.timed_out and not r.ok and "timed out" in r.error


def test_fake_runner_prefix_and_errors():
    fr = FakeRunner({"git status": "ok", "boom": OSError("nope")})
    assert fr(["git", "status", "--porcelain=v2"]).stdout == "ok"
    assert "OSError" in fr(["boom"]).error
    assert fr(["C:\\tools\\git.exe", "status"]).stdout == "ok"
    assert not fr(["missing"]).ok


# ----------------------------------------------------------------------------- processes


def test_processes_windows_cim_then_tasklist():
    cim_key = "powershell -NoProfile -NonInteractive -Command"
    ctx = ctx_for("win32", {cim_key: s("win32_process.json")})
    res = collect("processes", ctx)
    assert res.ok and res.backend == "powershell-cim"
    py = next(p for p in res.data if p["pid"] == 4242)
    assert "abc123secret" not in py["cmdline"]  # masked token
    ctx = ctx_for("win32", {cim_key: CommandResult(argv=[], returncode=1, stderr="denied"), "tasklist": s("tasklist_nh.csv")})
    res = collect("processes", ctx)
    assert res.ok and res.backend == "tasklist" and len(res.data) == 6
    assert any("powershell cim unavailable" in w for w in res.warnings)


def test_processes_posix_filter_and_limit():
    ctx = ctx_for("linux", {"ps": s("ps_linux.txt")}, process_filter="python|postgres")
    res = collect("processes", ctx)
    assert res.backend == "ps"
    assert sorted(p["pid"] for p in res.data) == [1500, 4242]
    ctx = ctx_for("darwin", {"ps": s("ps_macos.txt")}, process_limit=2)
    assert len(collect("processes", ctx).data) == 2


def test_processes_failure_is_isolated():
    res = collect("processes", ctx_for("linux", {}))
    assert not res.ok and "ps failed" in res.error and res.data is None


# ----------------------------------------------------------------------------- network


def test_network_windows_enriches_process_names():
    ctx = ctx_for("win32", {"netstat -ano": s("netstat_windows.txt"), "tasklist": s("tasklist_nh.csv")})
    res = collect("network", ctx)
    assert res.ok and res.backend == "netstat"
    pg = next(x for x in res.data if x["port"] == 5432)
    assert pg["process"] == "postgres.exe"


def test_network_linux_falls_back_from_ss_to_netstat():
    ctx = ctx_for("linux", {"netstat -tulpn": s("netstat_linux.txt")})
    res = collect("network", ctx)
    assert res.ok and res.backend == "netstat"
    assert any("ss unavailable" in w for w in res.warnings)
    ctx = ctx_for("linux", {"ss -ltnupH": s("ss_linux.txt")})
    assert collect("network", ctx).backend == "ss"


def test_network_macos_lsof_exit_1_with_output():
    ctx = ctx_for("darwin", {"lsof": CommandResult(argv=["lsof"], returncode=1, stdout=s("lsof_macos.txt"))})
    res = collect("network", ctx)
    assert res.ok and res.backend == "lsof" and any(x["port"] == 8000 for x in res.data)


def test_network_no_backend():
    res = collect("network", ctx_for("linux", {}))
    assert not res.ok and "no network backend" in res.error


# ----------------------------------------------------------------------------- services


def test_services_per_platform():
    res = collect("services", ctx_for("win32", {"sc queryex": s("sc_queryex.txt")}))
    assert res.backend == "sc" and {x["name"] for x in res.data} >= {"Spooler", "wuauserv"}
    res = collect("services", ctx_for("win32", {"powershell": s("get_service.json")}))
    assert res.backend == "powershell" and len(res.data) == 4
    res = collect("services", ctx_for("linux", {"systemctl": s("systemctl.txt")}, service_filter="postgres"))
    assert res.backend == "systemd" and [x["name"] for x in res.data] == ["postgresql", "postgresql@16-main"]
    res = collect("services", ctx_for("darwin", {"launchctl list": s("launchctl.txt")}))
    assert res.backend == "launchd"


def test_services_container_without_systemd():
    res = collect("services", ctx_for("linux", {}))
    assert res.ok and res.data == [] and res.backend == "none" and res.warnings


# ----------------------------------------------------------------------------- runtimes


def test_runtimes_probe_with_fake_path(monkeypatch):
    fake_paths = {"node": "/usr/bin/node", "git": "/usr/bin/git", "java": "/usr/bin/java", "go": "/usr/local/go/bin/go", "python3": "/broken/python3", "python": "/usr/bin/python"}
    monkeypatch.setattr(runner_mod, "which", lambda name, path=None: fake_paths.get(name))
    responses = {
        "node --version": "v20.11.1\n",
        "git --version": "git version 2.43.0\n",
        "java -version": CommandResult(argv=[], returncode=0, stderr='openjdk version "21.0.2" 2024-01-16\n'),
        "go version": "go version go1.22.1 linux/amd64\n",
        "python3 --version": CommandResult(argv=[], returncode=9009, stdout="Python was not found"),
        "python --version": "Python 3.12.1\n",
    }
    ctx = ctx_for("linux", responses, runtimes=["node", "git", "java", "go", "python", "docker"])
    res = collect("runtimes", ctx)
    by = {r["name"]: r for r in res.data}
    assert by["node"]["version"] == "20.11.1"
    assert by["git"]["version"] == "2.43.0"
    assert by["java"]["version"] == "21.0.2"
    assert by["go"]["version"] == "1.22.1"
    assert by["python"]["version"] == "3.12.1" and by["python"]["path"] == "/usr/bin/python"
    assert by["docker"]["found"] is False
    assert by["python (current)"]["found"] is True


def test_extract_version():
    assert extract_version("Docker version 24.0.7, build afdd53b") == "24.0.7"
    assert extract_version("rustc 1.76.0 (07dca489a 2024-02-04)") == "1.76.0"
    assert extract_version("no digits") is None
    assert {r.name for r in RUNTIMES} >= {"python", "node", "git", "docker", "java", "go", "dotnet"}


# ----------------------------------------------------------------------------- environment


def test_environment_masking_and_path(tmp_path):
    env = {"PATH": f"{tmp_path}{';' if sys.platform == 'win32' else ':'}/definitely/missing", "GITHUB_TOKEN": "ghp_" + "x" * 36,
           "EDITOR": "vim", "DATABASE_URL": "postgres://u:secret@h/db"}
    ctx = CollectContext(environ=env, use_psutil=False, platform=sys.platform)
    res = collect("environment", ctx)
    vars_ = {v["name"]: v for v in res.data["variables"]}
    assert vars_["GITHUB_TOKEN"]["masked"] and "x" * 36 not in vars_["GITHUB_TOKEN"]["value"]
    assert vars_["EDITOR"]["value"] == "vim"
    assert "secret" not in vars_["DATABASE_URL"]["value"]
    assert res.data["masked_count"] == 2
    entries = {e["path"]: e["exists"] for e in res.data["path_entries"]}
    assert entries[str(tmp_path)] is True and entries["/definitely/missing"] is False
    ctx = CollectContext(environ=env, mask_secrets=False, options={"env_filter": "TOKEN"})
    res = collect("environment", ctx)
    assert [v["value"] for v in res.data["variables"]] == ["ghp_" + "x" * 36]


# ----------------------------------------------------------------------------- databases


def make_db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(
        '''
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT DEFAULT 'anon');
        CREATE INDEX idx_users_name ON users(name);
        CREATE TABLE "odd ""name""" (x);
        CREATE VIEW v_users AS SELECT email FROM users;
        INSERT INTO users(email) VALUES ('a@x'), ('b@x'), ('c@x');
        PRAGMA user_version = 7;
        '''
    )
    conn.commit()
    conn.close()
    return path


def test_inspect_sqlite(tmp_path):
    db = inspect_sqlite(make_db(tmp_path / "app.db"))
    assert db.error is None and db.user_version == 7
    tables = {t.name: t for t in db.tables}
    users = tables["users"]
    assert users.row_count == 3 and users.type == "table"
    cols = {c.name: c for c in users.columns}
    assert cols["id"].primary_key and cols["email"].notnull and cols["name"].default == "'anon'"
    idx = {i.name: i for i in users.indexes}
    assert idx["idx_users_name"].columns == ["name"] and not idx["idx_users_name"].unique
    assert any(i.unique for i in users.indexes)
    assert tables['odd "name"'].row_count == 0
    assert tables["v_users"].type == "view" and tables["v_users"].row_count is None


def test_inspect_sqlite_corrupt(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"SQLite format 3\x00" + b"\x00garbage" * 20)
    db = inspect_sqlite(bad)
    assert db.error


def test_find_sqlite_files_skips_non_sqlite(tmp_path):
    make_db(tmp_path / "a.sqlite")
    (tmp_path / "fake.db").write_text("not sqlite")
    (tmp_path / "node_modules").mkdir()
    make_db(tmp_path / "node_modules" / "ignored.db")
    (tmp_path / "sub").mkdir()
    make_db(tmp_path / "sub" / "b.db")
    found = sorted(p.name for p in find_sqlite_files(tmp_path))
    assert found == ["a.sqlite", "b.db"]


def test_detect_servers():
    listeners = [
        {"port": 5432, "pid": 10, "process": "postgres", "address": "127.0.0.1"},
        {"port": 6380, "pid": 11, "process": "redis-server", "address": "0.0.0.0"},
        {"port": 27017, "pid": 12, "process": None, "address": "0.0.0.0"},
        {"port": 8080, "pid": 13, "process": "java", "address": "0.0.0.0"},
    ]
    servers = {(x.engine, x.port): x for x in detect_servers(listeners)}
    assert servers[("postgresql", 5432)].evidence == "port+process"
    assert servers[("redis", 6380)].evidence == "process"
    assert servers[("mongodb", 27017)].evidence == "port"
    assert len(servers) == 3


def test_databases_collector(tmp_path):
    make_db(tmp_path / "data.db")
    ctx = ctx_for("linux", {"ss -ltnupH": s("ss_linux.txt")}, tmp_path)
    res = collect("databases", ctx)
    assert res.ok
    assert [d["path"] for d in res.data["sqlite"]] == [str(tmp_path / "data.db")]
    engines = {x["engine"] for x in res.data["servers"]}
    assert engines == {"postgresql", "redis"}


# ----------------------------------------------------------------------------- git


def test_git_collector_with_fake_runner(tmp_path):
    root = str(tmp_path)
    responses = {
        f"git -C {root} rev-parse --show-toplevel": root + "\n",
        f"git -C {root} status": s("git_status_v2.txt"),
        f"git -C {root} log": "abc\x1fAlice\x1fa@x\x1f2026-12-24T00:00:00+00:00\x1fInitial\n",
        f"git -C {root} remote -v": "origin\thttps://example.invalid/r.git (fetch)\n",
        f"git -C {root} stash list": "stash@{0}: WIP\n",
    }
    res = collect("git", ctx_for("linux", responses, tmp_path))
    d = res.data
    assert d["is_repo"] and d["branch"] == "feature/login" and d["dirty"]
    assert d["ahead"] == 2 and d["stash_count"] == 1
    assert d["last_commit"]["subject"] == "Initial"
    assert d["remotes"] == {"origin": "https://example.invalid/r.git"}


def test_git_collector_not_a_repo(tmp_path):
    root = str(tmp_path)
    ctx = ctx_for("linux", {f"git -C {root} rev-parse": CommandResult(argv=[], returncode=128, stderr="fatal: not a git repository")}, tmp_path)
    res = collect("git", ctx)
    assert res.ok and res.data["is_repo"] is False
    res = collect("git", ctx_for("linux", {}, tmp_path))
    assert res.data["is_repo"] is False and "git executable not found" in res.warnings


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_git_collector_real_repo(tmp_path):
    def g(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    g("init", "-q")
    g("config", "user.email", "t@example.com")
    g("config", "user.name", "Tester")
    (tmp_path / "a.txt").write_text("1")
    g("add", "a.txt")
    g("commit", "-q", "-m", "first")
    (tmp_path / "a.txt").write_text("2")
    (tmp_path / "new.txt").write_text("n")
    res = collect("git", CollectContext(root=tmp_path, use_psutil=False))
    d = res.data
    assert d["is_repo"] and d["dirty"]
    assert d["unstaged"] == ["a.txt"] and d["untracked"] == ["new.txt"]
    assert d["last_commit"]["subject"] == "first" and d["last_commit"]["author"] == "Tester"


# ----------------------------------------------------------------------------- system + registry


def test_system_collector_stdlib():
    res = collect("system", CollectContext(use_psutil=False))
    assert res.ok and res.backend == "stdlib"
    d = res.data
    assert d["hostname"] and d["cpu_count"] and d["python_version"]
    assert isinstance(d["disks"], list) and d["disks"]


def test_unknown_collector():
    with pytest.raises(KeyError):
        collect("nope")


def test_collector_exception_is_captured(monkeypatch):
    from state_inspector.collectors import base

    def boom(ctx):
        raise RuntimeError("kaboom")

    res = base.run_collector("x", boom, CollectContext())
    assert not res.ok and "kaboom" in res.error and res.duration_ms >= 0
    assert set(COLLECTORS) == {"system", "processes", "network", "services", "runtimes", "environment", "databases", "dependencies", "git"}


def test_run_command_and_fake_runner_empty_argv():
    r = run_command([])
    assert not r.ok and r.error
    fr = FakeRunner({})
    assert not fr([]).ok and fr.key([]) == ""


def test_processes_caches_all_names_before_filter():
    ctx = ctx_for("linux", {"ps": s("ps_linux.txt")}, process_filter="python", process_limit=1)
    res = collect("processes", ctx)
    assert len(res.data) == 1
    assert ctx.cache["process_names"][1500] == "postgres"


def test_network_ss_falls_back_to_header_variant():
    ctx = ctx_for("linux", {
        "ss -ltnupH": CommandResult(argv=["ss", "-ltnupH"], returncode=1, stderr="invalid option -- 'H'"),
        "ss -ltnup": s("ss_linux.txt"),
    })
    res = collect("network", ctx)
    assert res.ok and res.backend == "ss" and any(x["port"] == 5432 for x in res.data)


def test_runtimes_case_insensitive_and_custom_path(monkeypatch):
    seen_paths = []

    def fake_which(name, path=None):
        seen_paths.append(path)
        return "/custom/git" if name == "git" else None

    monkeypatch.setattr(runner_mod, "which", fake_which)
    ctx = CollectContext(
        runner=FakeRunner({"git --version": "git version 2.45.0\n"}),
        environ={"PATH": "/custom"},
        options={"runtimes": ["Git"]},
    )
    res = collect("runtimes", ctx)
    by = {r["name"]: r for r in res.data}
    assert by["git"]["version"] == "2.45.0"
    assert "/custom" in seen_paths


def test_environment_linux_path_separator_on_any_host():
    ctx = CollectContext(environ={"PATH": "/usr/local/bin:/usr/bin"}, platform="linux", use_psutil=False)
    res = collect("environment", ctx)
    assert [e["path"] for e in res.data["path_entries"]] == ["/usr/local/bin", "/usr/bin"]


def test_inspect_sqlite_special_path_and_detect_servers_none_port(tmp_path):
    special = tmp_path / "dir with space & #hash" / "café.db"
    special.parent.mkdir(parents=True)
    make_db(special)
    db = inspect_sqlite(special)
    assert db.error is None and any(t.name == "users" and t.row_count == 3 for t in db.tables)
    assert detect_servers([{"port": None, "pid": 1, "process": "postgres"}]) == []


def test_git_masks_remote_credentials(tmp_path):
    root = str(tmp_path)
    responses = {
        f"git -C {root} rev-parse --show-toplevel": root + "\n",
        f"git -C {root} status": "# branch.head main\n",
        f"git -C {root} remote -v": "origin\thttps://x-access-token:ghp_secret123@example.invalid/r.git (fetch)\n",
    }
    res = collect("git", ctx_for("linux", responses, tmp_path))
    assert res.data["remotes"]["origin"] == "https://x-access-token:****@example.invalid/r.git"
    ctx_nomask = CollectContext(root=tmp_path, runner=FakeRunner(responses), platform="linux", use_psutil=False, mask_secrets=False)
    res2 = collect("git", ctx_nomask)
    assert "ghp_secret123" in res2.data["remotes"]["origin"]
