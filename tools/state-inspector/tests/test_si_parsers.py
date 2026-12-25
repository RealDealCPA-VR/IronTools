from __future__ import annotations

from pathlib import Path

import pytest

from state_inspector.parsers.git import parse_log_record, parse_porcelain_v2, parse_remotes
from state_inspector.parsers.network import (
    parse_lsof,
    parse_netstat_posix,
    parse_netstat_windows,
    parse_ss,
    split_host_port,
)
from state_inspector.parsers.processes import parse_mem_usage, parse_ps, parse_tasklist_csv, parse_win32_process_json
from state_inspector.parsers.services import parse_get_service_json, parse_launchctl, parse_sc_query, parse_systemctl
from state_inspector.parsers.system import parse_meminfo, parse_proc_mounts, parse_proc_uptime, parse_sysctl_boottime, parse_vm_stat

SAMPLES = Path(__file__).resolve().parent / "samples"


def read_sample(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- processes


def test_tasklist_no_header_includes_pid_zero():
    procs = parse_tasklist_csv(read_sample("tasklist_nh.csv"))
    assert [p.pid for p in procs] == [0, 4, 1012, 4242, 5150, 6000]
    py = procs[3]
    assert py.name == "python.exe"
    assert py.memory_rss == 35120 * 1024


def test_tasklist_verbose_header():
    procs = parse_tasklist_csv(read_sample("tasklist_v.csv"))
    assert len(procs) == 3
    np = procs[2]
    assert np.name == "notepad.exe" and np.pid == 7777
    assert np.user == "DESKTOP\\alice"
    assert np.status == "not responding"
    assert procs[0].user is None  # N/A


def test_tasklist_empty():
    assert parse_tasklist_csv("") == []


@pytest.mark.parametrize(
    "value,expected",
    [("1,234 K", 1234 * 1024), ("12.345 K", 12345 * 1024), ("8 K", 8192), ("2 M", 2 * 1024**2), ("", None), ("n/a", None)],
)
def test_parse_mem_usage(value, expected):
    assert parse_mem_usage(value) == expected


def test_win32_process_json():
    procs = parse_win32_process_json(read_sample("win32_process.json"))
    assert len(procs) == 3
    py = next(p for p in procs if p.pid == 4242)
    assert py.ppid == 3100
    assert "http.server" in py.cmdline
    assert py.started.startswith("2025-12-24") or py.started.startswith("2026")
    node = next(p for p in procs if p.pid == 5150)
    assert node.memory_rss == 90000000
    assert node.started == "2026-12-24T09:30:00"


def test_win32_process_json_single_object():
    procs = parse_win32_process_json('{"ProcessId": 9, "Name": "x.exe"}')
    assert procs[0].pid == 9 and procs[0].name == "x.exe"


def test_ps_linux():
    procs = parse_ps(read_sample("ps_linux.txt"))
    by_pid = {p.pid: p for p in procs}
    assert by_pid[1].name == "init"
    assert by_pid[2].name == "kthreadd"
    assert by_pid[812].name == "sshd"
    assert by_pid[1500].user == "postgres"
    assert by_pid[1500].name == "postgres"
    py = by_pid[4242]
    assert py.cmdline == "/usr/bin/python3 -m http.server 8000"
    assert py.cpu_percent == 2.5 and py.memory_percent == 1.2
    assert py.memory_rss == 65536 * 1024
    assert py.ppid == 1400
    assert py.status == "sleeping"
    assert by_pid[9999].status == "zombie"


def test_ps_macos():
    procs = parse_ps(read_sample("ps_macos.txt"))
    assert [p.pid for p in procs] == [1, 512, 4242]
    assert procs[2].name == "python3"
    assert procs[2].cmdline.endswith("manage.py runserver")


def test_ps_without_header():
    procs = parse_ps("  10 1 bob 0.0 0.0 100 S /bin/sh -c sleep 5\n")
    assert procs[0].pid == 10 and procs[0].name == "sh" and procs[0].user == "bob"


# ----------------------------------------------------------------------------- network


@pytest.mark.parametrize(
    "addr,expected",
    [
        ("0.0.0.0:80", ("0.0.0.0", 80)),
        ("[::]:443", ("::", 443)),
        ("[::1]:3000", ("::1", 3000)),
        ("*:22", ("*", 22)),
        ("*.22", ("*", 22)),
        ("127.0.0.1.8000", ("127.0.0.1", 8000)),
        ("127.0.0.53%lo:53", ("127.0.0.53", 53)),
        (":::80", ("::", 80)),
        ("*:*", ("*", None)),
    ],
)
def test_split_host_port(addr, expected):
    assert split_host_port(addr) == expected


def test_netstat_windows_listeners_only():
    ls = parse_netstat_windows(read_sample("netstat_windows.txt"))
    ports = sorted({(x.protocol, x.port) for x in ls})
    assert ("tcp", 5432) in ports and ("tcp6", 135) in ports and ("tcp6", 3000) in ports
    assert ("udp", 5353) in ports and ("udp6", 500) in ports
    assert all(x.port != 50123 for x in ls)  # ESTABLISHED excluded
    pg = next(x for x in ls if x.port == 5432)
    assert pg.pid == 6000 and pg.state == "LISTEN"


def test_netstat_windows_all_states():
    ls = parse_netstat_windows(read_sample("netstat_windows.txt"), listening_only=False)
    assert any(x.port == 50123 for x in ls)


def test_ss_linux():
    ls = parse_ss(read_sample("ss_linux.txt"))
    by_port = {(x.protocol, x.port): x for x in ls}
    assert by_port[("tcp", 22)].process == "sshd" and by_port[("tcp", 22)].pid == 812
    assert by_port[("tcp6", 22)].address == "::"
    assert by_port[("udp", 53)].address == "127.0.0.53"
    assert by_port[("tcp", 5432)].process == "postgres"
    assert by_port[("tcp", 6379)].pid is None


def test_lsof_macos():
    ls = parse_lsof(read_sample("lsof_macos.txt"))
    ports = {(x.protocol, x.port, x.process) for x in ls}
    assert ("tcp6", 22, "launchd") in ports
    assert ("tcp", 8000, "Python") in ports
    assert ("udp", 5353, "mDNSRespo") in ports
    assert ("tcp", 6379, "redis-ser") in ports
    assert all(x.port != 50000 for x in ls)  # established connection excluded
    # rapportd listens on v4 and v6
    assert len([x for x in ls if x.port == 49152]) == 2


def test_netstat_linux():
    ls = parse_netstat_posix(read_sample("netstat_linux.txt"))
    by_port = {x.port: x for x in ls}
    assert by_port[3306].process == "mysqld" and by_port[3306].pid == 1700
    assert by_port[80].protocol == "tcp6" and by_port[80].process == "nginx:"
    assert by_port[68].protocol == "udp" and by_port[68].pid == 700
    assert 44312 not in by_port


def test_netstat_macos():
    ls = parse_netstat_posix(read_sample("netstat_macos.txt"))
    by_port = {x.port: x for x in ls}
    assert by_port[8000].address == "127.0.0.1"
    assert by_port[22].address == "*"
    assert 5353 in by_port and by_port[5353].protocol == "udp"
    assert 50000 not in by_port


# ----------------------------------------------------------------------------- services


def test_sc_queryex():
    svcs = parse_sc_query(read_sample("sc_queryex.txt"))
    by = {s.name: s for s in svcs}
    assert by["Spooler"].status == "running" and by["Spooler"].pid == 2840
    assert by["Spooler"].display_name == "Print Spooler"
    assert by["wuauserv"].status == "stopped" and by["wuauserv"].pid is None
    assert by["BITS"].status == "starting"
    assert by["postgresql-x64-16"].raw_state == "4 RUNNING"


def test_get_service_json():
    svcs = parse_get_service_json(read_sample("get_service.json"))
    by = {s.name: s for s in svcs}
    assert by["Spooler"].status == "running" and by["Spooler"].start_type == "automatic"
    assert by["wuauserv"].status == "stopped" and by["wuauserv"].start_type == "manual"
    assert by["sshd"].status == "running"
    assert by["Foo"].status == "stopping" and by["Foo"].start_type == "disabled"


def test_systemctl():
    svcs = parse_systemctl(read_sample("systemctl.txt"))
    by = {s.name: s for s in svcs}
    assert by["cron"].status == "running"
    assert by["nginx"].status == "failed"
    assert by["postgresql"].status == "exited"
    assert by["apt-daily"].status == "stopped"
    assert by["docker"].status == "starting"
    assert by["ssh"].display_name == "OpenBSD Secure Shell server"
    assert all(s.manager == "systemd" for s in svcs)


def test_launchctl():
    svcs = parse_launchctl(read_sample("launchctl.txt"))
    by = {s.name: s for s in svcs}
    assert by["com.apple.Finder"].status == "running" and by["com.apple.Finder"].pid == 312
    assert by["com.apple.SafariHistoryServiceAgent"].status == "stopped"
    assert by["homebrew.mxcl.postgresql@16"].status == "failed"
    assert by["homebrew.mxcl.redis"].pid == 1600


# ----------------------------------------------------------------------------- system + git


def test_meminfo():
    mi = parse_meminfo(read_sample("meminfo.txt"))
    assert mi["total"] == 16314824 * 1024
    assert mi["available"] == 8000000 * 1024


def test_meminfo_without_available():
    mi = parse_meminfo("MemTotal: 100 kB\nMemFree: 10 kB\nBuffers: 5 kB\nCached: 20 kB\n")
    assert mi["available"] == 35 * 1024


def test_uptime_and_boottime():
    assert parse_proc_uptime("12345.67 9999.00\n") == 12345.67
    assert parse_proc_uptime("") is None
    assert parse_sysctl_boottime("{ sec = 1766500000, usec = 500000 } Wed Dec 23") == 1766500000.5
    assert parse_sysctl_boottime("garbage") is None


def test_vm_stat():
    assert parse_vm_stat(read_sample("vm_stat.txt")) == (10000 + 150000 + 5000) * 16384
    assert parse_vm_stat("nothing") is None


def test_proc_mounts():
    mounts = parse_proc_mounts(read_sample("proc_mounts.txt"))
    assert mounts == [("/", "ext4"), ("/boot/efi", "vfat"), ("/mnt/My Data", "ext4")]


def test_porcelain_v2():
    st = parse_porcelain_v2(read_sample("git_status_v2.txt"))
    assert st["branch"] == "feature/login"
    assert st["head"].startswith("1a2b3c")
    assert st["upstream"] == "origin/feature/login"
    assert st["ahead"] == 2 and st["behind"] == 1
    assert st["staged"] == ["src/app.py", "src/both changed.py", "src/new_name.py"]
    assert st["unstaged"] == ["README.md", "src/both changed.py"]
    assert st["untracked"] == ["notes.txt", "build/out.log"]
    assert st["conflicted"] == ["conflict.txt"]
    assert st["ignored"] == [".venv"]
    assert st["detached"] is False


def test_porcelain_v2_detached_initial():
    st = parse_porcelain_v2("# branch.oid (initial)\n# branch.head (detached)\n")
    assert st["head"] is None and st["detached"] is True and st["branch"] is None


def test_log_record_and_remotes():
    c = parse_log_record("abc\x1fAlice\x1falice@example.com\x1f2026-12-24T10:00:00+00:00\x1fFix: things\n")
    assert c.sha == "abc" and c.author == "Alice" and c.subject == "Fix: things"
    assert parse_log_record("") is None
    remotes = parse_remotes("origin\thttps://example.com/r.git (fetch)\norigin\thttps://example.com/r.git (push)\nup\tgit@x:y.git (fetch)\n")
    assert remotes == {"origin": "https://example.com/r.git", "up": "git@x:y.git"}


def test_parser_edge_cases():
    # Header-only tasklist CSV must not raise IndexError
    assert parse_tasklist_csv('"Image Name","PID","Session Name","Session#","Mem Usage"\n') == []
    # PowerShell ConvertTo-Json returning null / timezone-offset /Date(...)
    assert parse_win32_process_json("null") == []
    procs = parse_win32_process_json('{"ProcessId": 7, "Name": "a.exe", "CreationDate": "/Date(1766600000000+0000)/"}')
    assert procs[0].pid == 7 and procs[0].started is not None
    # ps with CMD column
    assert parse_ps("PID PPID USER CMD\n10 1 bob /usr/bin/foo --bar\n")[0].name == "foo"
    # Bracketed IPv6 with interface zone ID
    assert split_host_port("[fe80::1%12]:443") == ("fe80::1", 443)
    # Get-Service null, missing name, and ContinuePending/PausePending
    assert parse_get_service_json("null") == []
    svcs = parse_get_service_json('[{"Name": "S1", "Status": "ContinuePending"}, {"Name": "S2", "Status": "PausePending"}, {"Status": 4}]')
    assert [(s.name, s.status) for s in svcs] == [("S1", "starting"), ("S2", "stopping")]
    # launchctl space-separated with spaces in label
    lsvcs = parse_launchctl("PID Status Label\n123 0 com.example.my agent\n")
    assert lsvcs[0].name == "com.example.my agent" and lsvcs[0].pid == 123
    # git porcelain malformed short XY
    assert parse_porcelain_v2("1 X sub 0 0 0 a b file.txt\n")["staged"] == []
