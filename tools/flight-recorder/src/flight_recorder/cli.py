"""Command line interface: ``irontools-flight-recorder`` / ``python -m flight_recorder``."""
from __future__ import annotations

import argparse
import glob
import importlib
import importlib.util
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from . import __version__
from .demo import SCENARIOS, record_demo
from .diff import diff_runs
from .html import render_html
from .importers import IMPORT_FORMATS, import_file
from .redact import Redactor
from .replay import replay
from .stats import aggregate_stats, render_stats, run_stats
from .storage import ORDER_COLUMNS, RunStore, safe_filename
from .timeline import build_tree, render_timeline
from .trace import Run, TraceError, load_run, short, to_jsonable
from .validate import validate_events, validate_file

DEFAULT_STORE = ".flight-recorder"


def _default_store() -> str:
    return os.environ.get("FLIGHT_RECORDER_STORE") or DEFAULT_STORE


def _expand_path_args(items: Sequence[str], *, allow_dirs: bool = True) -> list[str]:
    """Expand shell globs (needed on Windows PowerShell/cmd) and optional directories."""
    out: list[str] = []
    for raw in items:
        p = Path(raw)
        if p.exists():
            if allow_dirs and p.is_dir():
                out.extend(str(f) for f in sorted(p.rglob("*.jsonl")) if f.is_file())
            else:
                out.append(raw)
            continue
        if glob.has_magic(raw):
            matches = sorted(glob.glob(raw, recursive=True))
            if matches:
                for m in matches:
                    mp = Path(m)
                    if allow_dirs and mp.is_dir():
                        out.extend(str(f) for f in sorted(mp.rglob("*.jsonl")) if f.is_file())
                    elif mp.is_file():
                        out.append(m)
                continue
        out.append(raw)
    return out


class CLIError(Exception):
    pass


def _print_json(obj: Any) -> None:
    print(json.dumps(to_jsonable(obj), indent=2, ensure_ascii=False))


def _unicode_ok() -> bool:
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        "├─└│✓✗→".encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def _load(ref: str, store_dir: str | None) -> Run:
    p = Path(ref)
    if p.exists() and p.is_file():
        return load_run(p)
    store_path = Path(store_dir or _default_store())
    if not store_path.exists():
        raise CLIError(f"{ref!r} is not a file and store {store_path} does not exist")
    store = RunStore(store_path, create=False)
    if len(store) == 0:
        store.reindex()
    try:
        return store.load(ref)
    except KeyError as exc:
        raise CLIError(str(exc.args[0])) from None


def _load_agent(spec: str) -> Callable[..., Any]:
    """Load ``package.module:function`` or ``path/to/file.py:function``."""
    target, sep, func = spec.rpartition(":")
    if not sep or not target or not func or any(ch in func for ch in ("/", "\\")):
        raise CLIError(f"--agent must look like module:function or file.py:function, got {spec!r}")
    if target.endswith(".py") or Path(target).exists():
        path = Path(target)
        if not path.is_file():
            raise CLIError(f"agent file {path} not found")
        mod_name = f"_fr_agent_{abs(hash(str(path.resolve())))}"
        spec_obj = importlib.util.spec_from_file_location(mod_name, path)
        if spec_obj is None or spec_obj.loader is None:
            raise CLIError(f"cannot import {path}")
        module = importlib.util.module_from_spec(spec_obj)
        sys.modules[mod_name] = module
        try:
            spec_obj.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(mod_name, None)
            raise CLIError(f"failed to load agent file {path}: {exc}") from None
    else:
        try:
            module = importlib.import_module(target)
        except Exception as exc:
            raise CLIError(f"cannot import {target}: {exc}") from None
    fn = getattr(module, func, None)
    if not callable(fn):
        raise CLIError(f"{target} has no callable {func!r}")
    return fn


# ------------------------------------------------------------------ commands
def cmd_record_demo(args: argparse.Namespace) -> int:
    scenarios = sorted(SCENARIOS) if args.scenario == "all" else [args.scenario]
    store = RunStore(args.store) if args.store else None
    if store is None and len(scenarios) > 1 and Path(args.out).suffix == ".jsonl":
        raise CLIError("--out must be a directory (not a .jsonl file) when --scenario all")
    results = []
    for sc in scenarios:
        path: Path | None = None
        if store is None:
            out = Path(args.out)
            if len(scenarios) > 1 or out.suffix != ".jsonl":
                path = out / f"{SCENARIOS[sc]['run_id']}.jsonl"
            else:
                path = out
        run = record_demo(sc, path=path, store=store)
        dest = path if path is not None else store.path_for(run.run_id)  # type: ignore[union-attr]
        results.append({"scenario": sc, "run_id": run.run_id, "status": run.status, "path": str(dest),
                        "events": len(run.events)})
    if args.json:
        _print_json(results)
    else:
        for r in results:
            print(f"recorded {r['scenario']:<8} {r['run_id']}  [{r['status']}]  {r['events']} events -> {r['path']}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    if args.limit is not None and args.limit < 0:
        raise CLIError("--limit must be >= 0")
    if args.offset < 0:
        raise CLIError("--offset must be >= 0")
    if args.min_duration is not None and (not math.isfinite(args.min_duration) or args.min_duration < 0):
        raise CLIError("--min-duration must be a non-negative finite number")
    root = Path(args.store or _default_store())
    if not root.exists():
        raise CLIError(f"store {root} does not exist (record a run or pass --store)")
    store = RunStore(root, create=False)
    if args.reindex or len(store) == 0:
        store.reindex()
    rows = store.list_runs(status=args.status, agent=args.agent, goal_contains=args.goal,
                           min_duration_ms=args.min_duration, has_errors=args.errors,
                           order_by=args.order, descending=args.desc, limit=args.limit, offset=args.offset)
    if args.json:
        _print_json([r.to_dict() for r in rows])
        return 0
    if not rows:
        print("no runs")
        return 0
    print(f"{'run_id':<28} {'status':<9} {'dur ms':>9} {'tools':>5} {'llm':>4} {'err':>4} {'tokens':>7}  goal")
    for r in rows:
        print(f"{r.run_id[:28]:<28} {r.status:<9} {r.duration_ms:>9.1f} {r.n_tool_calls:>5} {r.n_llm_calls:>4} "
              f"{r.n_errors:>4} {r.tokens_in + r.tokens_out:>7}  {r.goal[:60]}")
    print(f"{len(rows)} run(s)")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    if args.limit < 0:
        raise CLIError("--limit must be >= 0")
    run = _load(args.run, args.store)
    if args.json:
        _print_json({
            "run_id": run.run_id, "goal": run.goal, "agent": run.agent, "status": run.status,
            "inputs": run.inputs, "outcome": run.outcome, "duration_ms": run.duration_ms,
            "truncated": run.truncated, "events": [e.to_dict() for e in run.events],
        })
        return 0
    print(f"run       {run.run_id}")
    print(f"goal      {run.goal}")
    print(f"agent     {run.agent}")
    print(f"status    {run.status}" + ("  (truncated)" if run.truncated else ""))
    print(f"inputs    {short(run.inputs, 100)}")
    print(f"outcome   {short(run.outcome, 100)}")
    if run.end and run.end.data.get("summary"):
        print(f"summary   {run.end.data['summary']}")
    print(f"duration  {run.duration_ms:.1f} ms   events {len(run.events)}")
    events = run.events if args.all else run.events[: args.limit]
    print()
    for e in events:
        payload = {k: v for k, v in e.data.items() if k != "traceback"}
        print(f"  {e.seq:>4}  +{(e.ts - run.started) * 1000:>9.1f}ms  {e.type:<12} {short(payload, 90)}")
    if len(events) < len(run.events):
        print(f"  ... {len(run.events) - len(events)} more (use --all)")
    return 0


def cmd_timeline(args: argparse.Namespace) -> int:
    if args.depth is not None and args.depth < 1:
        raise CLIError("--depth must be >= 1")
    run = _load(args.run, args.store)
    if args.json:
        _print_json(build_tree(run).to_dict())
        return 0
    charset = "ascii" if args.ascii or not _unicode_ok() else "unicode"
    print(render_timeline(run, charset=charset, show_outputs=not args.no_outputs, max_depth=args.depth,
                          color=args.color))
    return 0


def cmd_html(args: argparse.Namespace) -> int:
    run = _load(args.run, args.store)
    out = Path(args.output or f"{safe_filename(run.run_id)}.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(run), encoding="utf-8", newline="\n")
    if args.json:
        _print_json({"run_id": run.run_id, "path": str(out), "bytes": out.stat().st_size})
    else:
        print(f"wrote {out} ({out.stat().st_size} bytes)")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    a = _load(args.a, args.store)
    b = _load(args.b, args.store)
    d = diff_runs(a, b)
    if args.json:
        _print_json(d.to_dict())
    else:
        print(d.render(show_same=args.all, color=args.color))
    return 1 if (args.exit_code and not d.identical) else 0


def cmd_stats(args: argparse.Namespace) -> int:
    if args.runs:
        expanded = _expand_path_args(args.runs, allow_dirs=True)
        if not expanded:
            raise CLIError("no runs matched")
        runs = [_load(r, args.store) for r in expanded]
    else:
        root = Path(args.store or _default_store())
        if not root.exists():
            raise CLIError(f"no runs given and store {root} does not exist")
        store = RunStore(root, create=False)
        if len(store) == 0:
            store.reindex()
        runs = list(store.runs())
        if not runs:
            raise CLIError("store contains no runs")
    stats = run_stats(runs[0]) if len(runs) == 1 else aggregate_stats(runs)
    if args.json:
        _print_json(stats)
    else:
        print(render_stats(stats))
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    files = [Path(f) for f in _expand_path_args(args.files, allow_dirs=True)]
    if not files:
        raise CLIError("no files to validate")
    reports = [validate_file(p, strict_types=args.strict_types) for p in files]
    if args.json:
        _print_json([r.to_dict() for r in reports])
    else:
        for r in reports:
            print(r.render() if (r.issues or args.verbose) else
                  f"{r.path}: valid ({r.n_events} events)")
    return 0 if all(r.ok for r in reports) else 1


def cmd_replay_check(args: argparse.Namespace) -> int:
    run = _load(args.run, args.store)
    agent = _load_agent(args.agent)
    report = replay(run, agent, mode="lenient" if args.lenient else "strict",
                    live_fallback=args.live_fallback, path=args.out)
    if args.json:
        _print_json(report.to_dict())
    else:
        print(report.render())
        if args.out:
            print(f"replayed run written to {args.out}")
    return 0 if report.ok else 1


def cmd_import(args: argparse.Namespace) -> int:
    src = Path(args.input)
    if not src.is_file():
        raise CLIError(f"input file not found: {src}")
    store = RunStore(args.store) if args.store else None
    out = None if (args.output is None or args.output == "-") else Path(args.output)
    redactor = Redactor.disabled() if args.no_redact else Redactor()
    run, detected, written = import_file(
        src,
        fmt=args.format,
        output=out,
        store=store,
        run_id=args.run_id,
        agent=args.agent,
        goal=args.goal,
        redactor=redactor,
    )
    rep = validate_events((i, e.to_dict()) for i, e in enumerate(run.events, start=1))
    if args.json:
        _print_json({
            "format": detected,
            "run_id": run.run_id,
            "agent": run.agent,
            "goal": run.goal,
            "status": run.status,
            "events": len(run.events),
            "path": str(written) if written is not None else None,
            "valid": rep.ok,
            "errors": len(rep.errors),
            "warnings": len(rep.warnings),
        })
        return 0
    if written is None:
        sys.stdout.write(run.to_jsonl())
        return 0
    print(f"imported {detected:<11} {run.run_id}  [{run.status}]  {len(run.events)} events -> {written}")
    return 0


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="irontools-flight-recorder",
        description="Agent Flight Recorder: record, inspect, diff and replay IronTrace agent runs.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def add_common(sp: argparse.ArgumentParser, store: bool = True) -> None:
        if store:
            sp.add_argument("--store", help=f"run store directory (default: {DEFAULT_STORE} or $FLIGHT_RECORDER_STORE)")
        sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("record-demo", help="record the deterministic demo agent")
    sp.add_argument("--scenario", choices=sorted(SCENARIOS) + ["all"], default="success")
    sp.add_argument("--out", default="runs", help="output .jsonl file or directory (ignored with --store)")
    add_common(sp)
    sp.set_defaults(func=cmd_record_demo)

    sp = sub.add_parser("list", help="list runs in a store")
    add_common(sp)
    sp.add_argument("--status", choices=["success", "failure", "aborted", "incomplete"])
    sp.add_argument("--agent")
    sp.add_argument("--goal", help="substring of the goal (case-insensitive)")
    sp.add_argument("--min-duration", type=float, help="minimum duration in ms")
    sp.add_argument("--errors", action="store_true", default=None, help="only runs with error events")
    sp.add_argument("--order", default="started", choices=sorted(ORDER_COLUMNS))
    sp.add_argument("--desc", action="store_true")
    sp.add_argument("--limit", type=int)
    sp.add_argument("--offset", type=int, default=0, help="skip the first N runs")
    sp.add_argument("--reindex", action="store_true", help="rebuild the index from files first")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("show", help="run summary and event listing")
    sp.add_argument("run", help="trace file or run id")
    sp.add_argument("--limit", type=int, default=40)
    sp.add_argument("--all", action="store_true")
    add_common(sp)
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("timeline", help="indented span tree with durations")
    sp.add_argument("run")
    sp.add_argument("--ascii", action="store_true")
    sp.add_argument("--no-outputs", action="store_true")
    sp.add_argument("--depth", type=int)
    sp.add_argument("--color", action="store_true")
    add_common(sp)
    sp.set_defaults(func=cmd_timeline)

    sp = sub.add_parser("html", help="write a self-contained HTML timeline")
    sp.add_argument("run")
    sp.add_argument("-o", "--output")
    add_common(sp)
    sp.set_defaults(func=cmd_html)

    sp = sub.add_parser("diff", help="aligned diff of two runs")
    sp.add_argument("a")
    sp.add_argument("b")
    sp.add_argument("--all", action="store_true", help="also show identical steps")
    sp.add_argument("--color", action="store_true")
    sp.add_argument("--exit-code", action="store_true", help="exit 1 when runs differ")
    add_common(sp)
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser("stats", help="token/latency/error statistics")
    sp.add_argument("runs", nargs="*", help="trace files or run ids (default: whole store)")
    add_common(sp)
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("validate", help="validate IronTrace files")
    sp.add_argument("files", nargs="+", help="files or directories")
    sp.add_argument("--strict-types", action="store_true", help="unknown event types are errors")
    sp.add_argument("-v", "--verbose", action="store_true")
    add_common(sp, store=False)
    sp.set_defaults(func=cmd_validate)

    sp = sub.add_parser("replay-check", help="replay a run against an agent and report divergence")
    sp.add_argument("run")
    sp.add_argument("--agent", required=True, help="module:function or path/to/file.py:function")
    sp.add_argument("--lenient", action="store_true", help="continue past divergences")
    sp.add_argument("--live-fallback", action="store_true", help="(lenient) execute real tools when unmatched")
    sp.add_argument("--out", help="write the replayed run to this file")
    add_common(sp)
    sp.set_defaults(func=cmd_replay_check)

    sp = sub.add_parser("import", help="convert external agent logs (OTel/OpenAI/Anthropic/Gemini/Claude Code/LangGraph) to IronTrace v1")
    sp.add_argument("input", help="input JSON or JSONL log file")
    sp.add_argument("--format", choices=list(IMPORT_FORMATS), default="auto",
                    help="input log format (default: auto)")
    sp.add_argument("-o", "--output", help="output IronTrace .jsonl file (default: stdout unless --store)")
    sp.add_argument("--run-id", help="override the imported run_id")
    sp.add_argument("--agent", help="override the imported agent name")
    sp.add_argument("--goal", help="override the imported goal")
    sp.add_argument("--no-redact", action="store_true", help="disable secret redaction during import")
    add_common(sp)
    sp.set_defaults(func=cmd_import)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # never crash on characters the console cannot show
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except CLIError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (TraceError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
