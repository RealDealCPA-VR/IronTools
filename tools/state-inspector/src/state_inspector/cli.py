"""Command line interface: ``irontools-state-inspector`` / ``python -m state_inspector``."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .collectors import COLLECTORS, DESCRIPTIONS, CollectContext
from .diff import diff_snapshots, render_diff_text
from .health import HealthCheckError, load_checks, run_checks
from .query import Inspector, QueryError
from .snapshot import SnapshotError, build_snapshot, load_snapshot, save_snapshot, summarize
from .tools import ToolError, ToolSession, catalog

QUESTIONS = {
    "port": "which process owns PORT",
    "service": "is service NAME running",
    "package": "is package NAME installed (and which version)",
    "process": "processes matching REGEX",
    "alive": "is PID or process name REGEX alive",
    "runtime": "version of runtime NAME",
    "env": "value of env var NAME (masked)",
    "sqlite": "schema of SQLite file PATH",
}


def split_command(command: str) -> list[str]:
    """Split a command line into argv (POSIX rules; on Windows backslashes are kept literally)."""
    if sys.platform != "win32":
        return shlex.split(command)
    parts = shlex.split(command, posix=False)
    return [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str)


def _fmt_bytes(n: Any) -> str:
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return str(n)


def _table(rows: list[list[Any]], header: list[str]) -> str:
    srows = [[("" if c is None else str(c)) for c in r] for r in rows]
    widths = [len(h) for h in header]
    for r in srows:
        for i, c in enumerate(r):
            widths[i] = min(max(widths[i], len(c)), 80)
    def fmt(r: list[str]) -> str:
        return "  ".join(c[: widths[i]].ljust(widths[i]) for i, c in enumerate(r)).rstrip()
    lines = [fmt(header), fmt(["-" * w for w in widths])]
    lines.extend(fmt(r) for r in srows)
    return "\n".join(lines)


def _ctx(args: argparse.Namespace, **options: Any) -> CollectContext:
    opts = dict(options)
    if getattr(args, "python", None):
        opts["python"] = args.python
    return CollectContext(
        root=Path(getattr(args, "root", ".") or ".").resolve(),
        timeout=getattr(args, "timeout", 8.0) or 8.0,
        use_psutil=not getattr(args, "no_psutil", False),
        mask_secrets=not getattr(args, "no_mask", False),
        options=opts,
    )


# --------------------------------------------------------------------------- renderers


def render_collector(name: str, res: dict[str, Any]) -> str:
    if not res.get("ok"):
        return f"[{name}] FAILED: {res.get('error')}"
    data = res.get("data")
    head = f"[{name}] backend={res.get('backend')} {res.get('duration_ms')}ms"
    warn = "".join(f"\n  warning: {w}" for w in res.get("warnings") or [])
    if name == "system":
        d = data
        disks = ", ".join(f"{x['mount']} {_fmt_bytes(x.get('free'))} free/{_fmt_bytes(x.get('total'))}" for x in d.get("disks", []))
        body = (
            f"  host {d['hostname']}  {d['os']} {d['os_release']} ({d['machine']})\n"
            f"  cpus {d.get('cpu_count')}  memory {_fmt_bytes(d.get('memory_available'))} free / {_fmt_bytes(d.get('memory_total'))}"
            f"  uptime {int(d.get('uptime_seconds') or 0) // 3600}h\n  disks {disks}"
        )
    elif name == "processes":
        body = _table([[p["pid"], p.get("ppid"), p["name"], _fmt_bytes(p.get("memory_rss")), (p.get("cmdline") or "")[:60]] for p in data],
                      ["PID", "PPID", "NAME", "RSS", "CMDLINE"])
    elif name == "network":
        body = _table([[x["protocol"], x["address"], x["port"], x.get("pid"), x.get("process")] for x in data], ["PROTO", "ADDRESS", "PORT", "PID", "PROCESS"])
    elif name == "services":
        body = _table([[s["name"], s["status"], s.get("pid"), (s.get("display_name") or "")[:50]] for s in data], ["NAME", "STATUS", "PID", "DISPLAY NAME"])
    elif name == "runtimes":
        body = _table([[r["name"], r.get("version") or ("-" if r["found"] else "not found"), r.get("path") or ""] for r in data], ["RUNTIME", "VERSION", "PATH"])
    elif name == "environment":
        body = _table([[v["name"], (v["value"] or "")[:70], "masked" if v.get("masked") else ""] for v in data["variables"]], ["NAME", "VALUE", ""])
    elif name == "databases":
        parts = []
        for db in data.get("sqlite", []):
            parts.append(f"  sqlite {db['path']} ({_fmt_bytes(db.get('size'))})" + (f" ERROR {db['error']}" if db.get("error") else ""))
            for t in db.get("tables", []):
                cols = ", ".join(c["name"] + (":" + c["type"] if c["type"] else "") for c in t["columns"])
                parts.append(f"    {t['type']} {t['name']} rows={t.get('row_count')} ({cols})")
        for s in data.get("servers", []):
            parts.append(f"  server {s['engine']} port {s['port']} pid={s.get('pid')} process={s.get('process')} via {s['evidence']}")
        body = "\n".join(parts) or "  (none found)"
    elif name == "dependencies":
        body = render_deps(data)
    elif name == "git":
        d = data
        if not d.get("is_repo"):
            body = "  not a git repository"
        else:
            lc = d.get("last_commit") or {}
            body = (
                f"  branch {d.get('branch') or '(detached)'} head {(d.get('head') or '')[:10]} upstream {d.get('upstream')}"
                f" ahead {d.get('ahead')} behind {d.get('behind')}\n"
                f"  dirty={d.get('dirty')} staged={len(d.get('staged', []))} unstaged={len(d.get('unstaged', []))}"
                f" untracked={len(d.get('untracked', []))} conflicted={len(d.get('conflicted', []))}\n"
                f"  last commit {lc.get('sha', '')[:10]} {lc.get('subject', '')} ({lc.get('author', '')}, {lc.get('date', '')})"
            )
    else:
        body = _dump(data)
    return f"{head}{warn}\n{body}"


def render_deps(data: dict[str, Any]) -> str:
    lines = [f"  root {data.get('root')}", f"  manifests: {', '.join(data.get('manifests', [])) or '(none)'}"]
    lines.append(f"  declared: {len(data.get('declared', []))}  checked: {', '.join(data.get('checked_ecosystems', [])) or '-'}"
                 + (f"  python: {data.get('python')}" if data.get("python") else ""))
    issues = data.get("issues", [])
    if issues:
        lines.append(_table([[i["severity"], i["ecosystem"], i["name"], i["issue"], i.get("spec") or "", i.get("installed") or "", i.get("source") or ""] for i in issues],
                            ["SEVERITY", "ECO", "NAME", "ISSUE", "SPEC", "INSTALLED", "SOURCE"]))
    else:
        lines.append("  no dependency issues")
    return "\n".join(lines)


def render_summary(doc: dict[str, Any]) -> str:
    lines = [f"snapshot of {doc.get('host')} ({doc.get('platform')}) root={doc.get('root')} in {doc.get('duration_ms')}ms"]
    for name, s in summarize(doc).items():
        status = "ok " if s["ok"] else "ERR"
        rest = {k: v for k, v in s.items() if k not in ("ok", "backend", "duration_ms")}
        lines.append(f"  {status} {name:<13} {s.get('backend') or '-':<22} {json.dumps(rest, default=str)[:160]}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- commands


def cmd_snapshot(args: argparse.Namespace) -> int:
    names = [c.strip() for c in args.collectors.split(",")] if args.collectors else None
    try:
        doc = build_snapshot(names, ctx=_ctx(args))
    except SnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.output:
        try:
            save_snapshot(doc, args.output)
        except OSError as exc:
            print(f"error: cannot save snapshot to {args.output}: {exc}", file=sys.stderr)
            return 2
    if args.json:
        print(_dump(doc))
    else:
        print(render_summary(doc))
        if args.output:
            print(f"saved to {args.output}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    doc = load_snapshot(args.file)
    if args.collector:
        res = doc["collectors"].get(args.collector)
        if res is None:
            print(f"error: snapshot has no collector {args.collector!r}", file=sys.stderr)
            return 2
        print(_dump(res) if args.json else render_collector(args.collector, res))
        return 0
    if args.json:
        print(_dump(summarize(doc)))
    else:
        print(render_summary(doc))
        if args.full:
            for name, res in doc["collectors"].items():
                print()
                print(render_collector(name, res))
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    d = diff_snapshots(load_snapshot(args.old), load_snapshot(args.new))
    print(_dump(d) if args.json else render_diff_text(d))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    snap = load_snapshot(args.snapshot) if args.snapshot else None
    insp = Inspector(snapshot=snap, ctx=_ctx(args), live=snap is None)
    parts = args.expr
    try:
        if len(parts) == 2 and parts[0] in QUESTIONS:
            q, val = parts
            if q == "port":
                result: Any = insp.port_owner(int(val))
            elif q == "service":
                result = insp.service_status(val)
            elif q == "package":
                result = insp.package_info(val)
            elif q == "process":
                result = insp.find_processes(val)
            elif q == "alive":
                result = insp.process_alive(pid=int(val)) if val.isdigit() else insp.process_alive(name=val)
            elif q == "runtime":
                insp.ctx.options["runtimes"] = [val]
                result = insp.runtime_version(val)
            elif q == "env":
                result = insp.env_var(val)
            else:
                result = insp.sqlite_schema(val)
        elif len(parts) == 1:
            result = insp.query(parts[0])
        else:
            print("error: give a path expression or one of: " + ", ".join(f"{k} <arg>" for k in QUESTIONS), file=sys.stderr)
            return 2
    except (QueryError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json or not isinstance(result, (str, int, float, bool)) :
        print(_dump(result))
    else:
        print(result)
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    checks: list[dict[str, Any]] = []
    if args.checks:
        checks.extend(load_checks(args.checks))
    for p in args.port or []:
        host, _, port_s = p.rpartition(":")
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        try:
            port_num = int(port_s)
        except ValueError as exc:
            raise HealthCheckError(f"invalid --port value {p!r}") from exc
        if not 0 <= port_num <= 65535:
            raise HealthCheckError(f"invalid --port {port_num}: must be 0..65535")
        checks.append({"type": "port", "port": port_num, "host": host or "127.0.0.1", "timeout": args.timeout_check})
    for u in args.http or []:
        checks.append({"type": "http", "url": u, "timeout": args.timeout_check})
    for f in args.file or []:
        spec: dict[str, Any] = {"type": "file", "path": f}
        if args.max_age is not None:
            spec["max_age"] = args.max_age
        checks.append(spec)
    for pr in args.process or []:
        checks.append({"type": "process", "pid": int(pr)} if pr.isdigit() else {"type": "process", "name": pr})
    for s in args.service or []:
        checks.append({"type": "service", "name": s})
    for c in args.cmd or []:
        try:
            argv = split_command(c)
        except ValueError as exc:
            raise HealthCheckError(f"invalid --cmd {c!r}: {exc}") from exc
        checks.append({"type": "command", "argv": argv})
    if not checks:
        print("error: no checks given (use --port/--http/--file/--process/--service/--cmd/--checks)", file=sys.stderr)
        return 2
    insp = Inspector(ctx=_ctx(args)) if any(isinstance(c, dict) and c.get("type") in ("process", "service") for c in checks) else None
    report = run_checks(checks, insp)
    if args.json:
        print(_dump(report))
    else:
        for c in report["checks"]:
            print(f"{'PASS' if c['ok'] else 'FAIL'}  {c['name']}: {c['detail']}")
        print(f"{report['passed']}/{len(report['checks'])} checks passed")
    return 0 if report["ok"] else 1


def cmd_deps(args: argparse.Namespace) -> int:
    from .collectors.dependencies import analyze_dependencies
    from .models import to_jsonable

    report = to_jsonable(analyze_dependencies(Path(args.root), python=args.python, max_depth=args.depth))
    if not args.installed:
        report.pop("installed", None)
    if args.json:
        print(_dump(report))
    else:
        print(render_deps(report))
        if args.declared:
            print(_table([[d["ecosystem"], d["name"], d["spec"], d["kind"], d.get("locked_version") or "", d["source"]] for d in report["declared"]],
                         ["ECO", "NAME", "SPEC", "KIND", "LOCKED", "SOURCE"]))
    levels = {"error": ("error",), "warning": ("error", "warning"), "never": ()}
    failing = [i for i in report["issues"] if i["severity"] in levels[args.fail_on]]
    return 1 if failing else 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    session = ToolSession(root=Path(args.root).resolve(), snapshot_path=Path(args.snapshot) if args.snapshot else None,
                          mask_secrets=not args.no_mask)
    return serve(session)


def cmd_tools(args: argparse.Namespace) -> int:
    print(_dump(catalog(args.format)))
    return 0


def cmd_collectors(args: argparse.Namespace) -> int:
    rows = [{"name": n, "description": DESCRIPTIONS[n]} for n in COLLECTORS]
    if args.json:
        print(_dump(rows))
    else:
        for r in rows:
            print(f"{r['name']:<13} {r['description']}")
    return 0


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-state-inspector", description="Universal State Inspector: structured machine/project state for agents.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser, root: bool = True) -> None:
        if root:
            sp.add_argument("--root", default=".", help="project root (default: cwd)")
        sp.add_argument("--json", action="store_true", help="machine-readable JSON output")
        sp.add_argument("--no-psutil", action="store_true", help="do not use psutil even if installed")
        sp.add_argument("--no-mask", action="store_true", help="do not mask secrets")
        sp.add_argument("--timeout", type=float, default=8.0, help="per-command timeout in seconds")

    sp = sub.add_parser("snapshot", help="collect a snapshot")
    sp.add_argument("-c", "--collectors", help="comma separated collectors (default all): " + ",".join(COLLECTORS))
    sp.add_argument("-o", "--output", help="save snapshot JSON to this file")
    sp.add_argument("--python", help="interpreter whose installed packages are checked")
    common(sp)
    sp.set_defaults(func=cmd_snapshot)

    sp = sub.add_parser("show", help="show a saved snapshot")
    sp.add_argument("file")
    sp.add_argument("--collector", choices=list(COLLECTORS))
    sp.add_argument("--full", action="store_true", help="render every collector")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("diff", help="diff two snapshots")
    sp.add_argument("old")
    sp.add_argument("new")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser("query", help="ask a question or evaluate a path expression",
                        description="Questions: " + "; ".join(f"{k} <arg>: {v}" for k, v in QUESTIONS.items())
                        + ". Otherwise EXPR is a path expression like 'processes[name~python].pid'.")
    sp.add_argument("expr", nargs="+")
    sp.add_argument("--snapshot", help="answer from a saved snapshot instead of live state")
    sp.add_argument("--python")
    common(sp)
    sp.set_defaults(func=cmd_query)

    sp = sub.add_parser("health", help="run health checks (exit 1 if any fails)")
    sp.add_argument("--port", action="append", help="[host:]port that must accept TCP connections")
    sp.add_argument("--http", action="append", help="URL that must return HTTP 200")
    sp.add_argument("--file", action="append", help="file that must exist (see --max-age)")
    sp.add_argument("--max-age", type=float, help="max file age in seconds for --file checks")
    sp.add_argument("--process", action="append", help="process name regex or pid that must be alive")
    sp.add_argument("--service", action="append", help="service that must be running")
    sp.add_argument("--cmd", action="append", help="command that must exit 0")
    sp.add_argument("--checks", help="JSON file with a list of check specs")
    sp.add_argument("--timeout-check", type=float, default=2.0)
    common(sp)
    sp.set_defaults(func=cmd_health)

    sp = sub.add_parser("deps", help="dependency report: declared vs installed")
    sp.add_argument("--root", default=".")
    sp.add_argument("--python", help="interpreter to inspect (default: project venv or current)")
    sp.add_argument("--depth", type=int, default=2, help="manifest search depth")
    sp.add_argument("--declared", action="store_true", help="also list declared dependencies")
    sp.add_argument("--installed", action="store_true", help="include installed packages in --json output")
    sp.add_argument("--fail-on", choices=["error", "warning", "never"], default="error")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_deps)

    sp = sub.add_parser("serve", help="JSON-RPC 2.0 (MCP-style) server on stdio")
    sp.add_argument("--root", default=".")
    sp.add_argument("--snapshot", help="answer queries from this snapshot by default")
    sp.add_argument("--no-mask", action="store_true")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("tools", help="print the agent tool catalog")
    sp.add_argument("--format", choices=["mcp", "openai"], default="mcp")
    sp.set_defaults(func=cmd_tools)

    sp = sub.add_parser("collectors", help="list collectors")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_collectors)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (SnapshotError, HealthCheckError, ToolError, QueryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:  # pragma: no cover
        return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
