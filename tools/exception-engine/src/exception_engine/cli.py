"""Command line interface: ``irontools-exception-engine`` / ``python -m exception_engine``."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .models import ErrorEvent, ExceptionInfo, SEVERITIES, severity_rank
from .normalize import annotate
from .parsers import FORMATS, iter_parse_file, iter_paths, parse_file
from .remediation import build_runbook, classify, execute_runbook
from .report import FORMATS as OUTPUT_FORMATS, fmt_ts, render_clusters, render_report_format, render_rule_tests
from .rules import RuleError, RuleSet, generate_rules, run_cases, self_test
from .store import Store, sparkline
from .testgen import generate_test, parse_tool_map

DEFAULT_DB = ".exception-engine.db"


def _out(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str, ensure_ascii=False))


def _write_or_print(text: str, out: str | None) -> None:
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _remediation_id(ev: ErrorEvent) -> str | None:
    fc = classify(ev)
    return fc.id if fc else None


def _open(args: argparse.Namespace) -> Store:
    return Store(args.db)


def _load_events(paths: list[str], fmt: str, source: str | None) -> list[ErrorEvent]:
    events: list[ErrorEvent] = []
    for p in iter_paths(paths):
        events.extend(parse_file(p, fmt=fmt, source=source))
    return events


# --------------------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------------------
def cmd_ingest(args: argparse.Namespace) -> int:
    per_file = []
    total = {"seen": 0, "added": 0, "duplicates": 0, "new_clusters": 0}
    with _open(args) as store:
        for p in iter_paths(args.paths):
            events = iter_parse_file(p, fmt=args.format, source=args.source)
            res = store.add(events, remediation_for=_remediation_id)
            per_file.append({"file": str(p), **res.to_dict()})
            for k, v in res.to_dict().items():
                total[k] += v
        stats = store.stats()
    if args.json:
        _out({"files": per_file, "total": total, "clusters": stats["clusters"]})
    else:
        for f in per_file:
            print(f"{f['file']}: {f['seen']} errors, {f['added']} new, {f['duplicates']} duplicate, "
                  f"{f['new_clusters']} new clusters")
        print(f"total: {total['added']} occurrences added, {total['new_clusters']} new clusters "
              f"({stats['clusters']} clusters in {args.db})")
    return 0


def cmd_clusters(args: argparse.Namespace) -> int:
    fmt = "json" if args.json else args.format
    need_examples = 1 if fmt in ("sarif", "junit") else 0
    with _open(args) as store:
        clusters = store.clusters(
            sort=args.sort,
            limit=args.limit,
            offset=args.offset,
            examples=need_examples,
            min_count=args.min_count,
        )
        trends = {c.fingerprint: store.trend(c.fingerprint) for c in clusters}
    _write_or_print(render_clusters(clusters, trends, fmt), args.out)
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    with _open(args) as store:
        c = store.cluster(args.fingerprint, examples=args.examples)
        trend = store.trend(c.fingerprint)
        related = store.related(c.fingerprint)
    if args.json:
        _out({**c.to_dict(), "trend": trend, "related": [r.fingerprint for r in related]})
        return 0
    print(f"cluster {c.fingerprint}")
    print(f"  type:       {c.exc_type}")
    print(f"  template:   {c.template}")
    print(f"  signature:  {c.stack_signature or '-'}")
    print(f"  count:      {c.count}   first {fmt_ts(c.first_seen)}   last {fmt_ts(c.last_seen)}")
    print(f"  sources:    {', '.join(c.sources)}")
    print(f"  class:      {c.remediation or '-'}")
    print(f"  trend:      {trend['direction']} {sparkline(trend['series'][-30:])}")
    if related:
        print("  related:    " + ", ".join(f"{r.fingerprint} ({r.count}x: {r.template[:40]})" for r in related[:5]))
    for i, ex in enumerate(c.examples, 1):
        print(f"\n  example {i}: {ex.location}  ts={fmt_ts(ex.ts)}  source={ex.source}")
        print(f"    {ex.exc_type}: {ex.message[:300]}")
        for ch in reversed(ex.chain):
            print(f"    caused by {ch.exc_type}: {ch.message[:160]}")
        for f in ex.frames[-5:]:
            print(f"      at {f.filename}:{f.lineno} in {f.function}")
        if ex.context.get("tool"):
            print(f"    tool {ex.context['tool']} args={json.dumps(ex.context.get('args'), default=str)[:200]}")
    return 0


def cmd_gen_tests(args: argparse.Namespace) -> int:
    tool_map = parse_tool_map(args.tool_map)
    results = []
    with _open(args) as store:
        if args.fingerprints:
            clusters = [store.cluster(fp, examples=args.examples) for fp in args.fingerprints]
        else:
            clusters = store.clusters(examples=args.examples, min_count=args.min_count)
        for c in clusters:
            gt = generate_test(c, args.out, project_root=args.project_root, tool_map=tool_map)
            store.record_artifact("test", c.fingerprint, str(gt.path), gt.to_dict())
            results.append(gt)
    if args.json:
        _out([g.to_dict() for g in results])
    else:
        for g in results:
            kind = f"reproduction via {g.strategy} -> {g.target}" if g.reproducible else "xfail scaffold"
            print(f"{g.path}  [{kind}]")
        n = sum(g.reproducible for g in results)
        print(f"{len(results)} test files written ({n} reproductions, {len(results) - n} scaffolds)")
    return 0


def cmd_gen_rules(args: argparse.Namespace) -> int:
    with _open(args) as store:
        clusters = store.clusters(examples=5, min_count=args.min_count)
        rs = generate_rules(clusters, include_class_rules=args.with_class_rules)
        if args.merge and Path(args.merge).exists():
            rs = RuleSet.load(args.merge).merge(rs)
        checks = self_test(rs, clusters)
        rs.save(args.out)
        store.record_artifact("rules", None, str(args.out), {"rules": len(rs)})
    failed = [c for c in checks if not c.passed]
    if args.json:
        _out({"out": str(args.out), "rules": len(rs), "self_test": [c.to_dict() for c in checks]})
    else:
        print(f"wrote {len(rs)} rules to {args.out}; self-test {len(checks) - len(failed)}/{len(checks)} passed")
        for c in failed:
            print(f"  FAIL {c.name}: {c.detail}")
    return 1 if failed else 0


def cmd_match(args: argparse.Namespace) -> int:
    rules = RuleSet.load(args.rules)
    rows: list[dict[str, Any]] = []
    unmatched: list[ErrorEvent] = []
    if args.paths:
        events = _load_events(args.paths, args.format, args.source)
        weights = [1] * len(events)
    else:
        with _open(args) as store:
            clusters = store.clusters(examples=1)
        events = [c.examples[0] for c in clusters if c.examples]
        weights = [c.count for c in clusters if c.examples]
    worst = -1
    for ev, w in zip(events, weights):
        matches = rules.match(ev)
        if not matches:
            unmatched.append(ev)
            continue
        hits = matches[:1] if args.first else matches
        for m in hits:
            rows.append({**m.to_dict(), "occurrences": w})
            worst = max(worst, severity_rank(m.rule.severity))
    failing = args.fail_on is not None and worst >= severity_rank(args.fail_on)
    if args.json:
        _out({"matches": rows, "unmatched": [{"fingerprint": e.fingerprint, "exc_type": e.exc_type,
                                              "message": e.message[:200], "location": e.location} for e in unmatched],
              "events": len(events), "failing": failing})
    else:
        for r in rows:
            print(f"[{r['severity']:<8}] {r['rule']:<22} {r['exc_type']}: {r['message'][:80]}  ({r['location']}, x{r['occurrences']})")
        for e in unmatched:
            print(f"[{'none':<8}] {'-':<22} {e.exc_type}: {e.message[:80]}  ({e.location})")
        print(f"{len(events)} errors evaluated, {len(events) - len(unmatched)} matched, {len(unmatched)} unmatched")
        if failing:
            print(f"FAIL: at least one match with severity >= {args.fail_on}")
    return 1 if failing else 0


def cmd_test_rules(args: argparse.Namespace) -> int:
    rules = RuleSet.load(args.rules)
    data = json.loads(Path(args.cases).read_text(encoding="utf-8-sig"))
    cases = data.get("cases", []) if isinstance(data, dict) else data
    if not isinstance(cases, list):
        raise ValueError(f"{args.cases}: expected a list of cases or {{\"cases\": [...]}}")
    results = run_cases(rules, cases)
    failed = [r for r in results if not r.passed]
    fmt = "json" if args.json else args.format
    _write_or_print(render_rule_tests(results, fmt, cases_uri=args.cases), args.out)
    return 1 if failed else 0


def cmd_remediate(args: argparse.Namespace) -> int:
    if args.fingerprint:
        with _open(args) as store:
            target: Any = store.cluster(args.fingerprint, examples=3)
    elif args.type:
        target = annotate(ErrorEvent(ExceptionInfo(args.type, args.message or "")))
    elif args.cls:
        target = annotate(ErrorEvent(ExceptionInfo("", args.message or "")))
    else:
        raise ValueError("remediate: give a FINGERPRINT, --type, or --class")
    rb = build_runbook(target, class_id=args.cls)
    text = rb.to_json() if args.format == "json" else rb.to_markdown()
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    exec_results = None
    if args.execute:
        exec_results = execute_runbook(rb, dry_run=not args.no_dry_run, allow_network=args.allow_network,
                                       allow_commands=args.allow_commands)
    if args.json:
        _out({"runbook": rb.to_dict(),
              "execution": [r.to_dict() for r in exec_results] if exec_results is not None else None,
              "dry_run": not args.no_dry_run})
        return 0
    if not args.out:
        print(text)
    else:
        print(f"wrote runbook {rb.id} to {args.out}")
    if exec_results is not None:
        mode = "DRY RUN" if not args.no_dry_run else "EXECUTED"
        print(f"\n## Executor ({mode})")
        for r in exec_results:
            out = f" -> {json.dumps(r.output, default=str)[:300]}" if r.output is not None else ""
            print(f"  {r.index}. [{r.status}] {r.title}" + (f" ({r.reason})" if r.reason else "") + out)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    rules = RuleSet.load(args.rules) if args.rules else None
    fmt = "json" if args.json else args.format
    with _open(args) as store:
        text = render_report_format(store, fmt, rules=rules, top=args.top, title=args.title)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        if not args.json:
            print(f"wrote report to {args.out}")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


# --------------------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-exception-engine",
                                description="Convert operational failures into regression tests, rules and runbooks.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--db", default=os.environ.get("EXCEPTION_ENGINE_DB", DEFAULT_DB),
                   help=f"SQLite store (default: $EXCEPTION_ENGINE_DB or {DEFAULT_DB})")
    sub = p.add_subparsers(dest="command", required=True)

    def add_json(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", help="machine-readable output")

    s = sub.add_parser("ingest", help="parse failure data and store it")
    s.add_argument("paths", nargs="+", help="files or directories (logs, tracebacks, JSON, IronTrace)")
    s.add_argument("--format", choices=FORMATS, default="auto")
    s.add_argument("--source", help="override the source label")
    add_json(s)
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser("clusters", help="list failure groups")
    s.add_argument("--sort", choices=["count", "last_seen", "first_seen", "type"], default="count")
    s.add_argument("--limit", type=int)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--min-count", type=int, default=1)
    s.add_argument("--format", choices=list(OUTPUT_FORMATS), default="text")
    s.add_argument("--out")
    add_json(s)
    s.set_defaults(func=cmd_clusters)

    s = sub.add_parser("show", help="show one failure group")
    s.add_argument("fingerprint", help="fingerprint or unique prefix")
    s.add_argument("--examples", type=int, default=3)
    add_json(s)
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("gen-tests", help="generate pytest regression tests")
    s.add_argument("fingerprints", nargs="*", help="clusters (default: all)")
    s.add_argument("--out", required=True, help="output directory")
    s.add_argument("--project-root", help="where the failing code lives (for frame-based reproductions)")
    s.add_argument("--tool-map", action="append", metavar="TOOL=MODULE:FUNC",
                   help="map an IronTrace tool name to a Python callable (repeatable)")
    s.add_argument("--min-count", type=int, default=1)
    s.add_argument("--examples", type=int, default=5, help="examples to consider per cluster")
    add_json(s)
    s.set_defaults(func=cmd_gen_tests)

    s = sub.add_parser("gen-rules", help="derive rules from clusters")
    s.add_argument("--out", required=True)
    s.add_argument("--min-count", type=int, default=1)
    s.add_argument("--with-class-rules", action="store_true", help="also add one broad rule per knowledge-base class")
    s.add_argument("--merge", help="existing rule file to keep (its rules win on id clashes)")
    add_json(s)
    s.set_defaults(func=cmd_gen_rules)

    s = sub.add_parser("match", help="evaluate rules against errors (files, or stored clusters)")
    s.add_argument("--rules", required=True)
    s.add_argument("paths", nargs="*")
    s.add_argument("--format", choices=FORMATS, default="auto")
    s.add_argument("--source")
    s.add_argument("--first", action="store_true", help="only report the most severe match per error")
    s.add_argument("--fail-on", choices=SEVERITIES, help="exit 1 if any match has at least this severity")
    add_json(s)
    s.set_defaults(func=cmd_match)

    s = sub.add_parser("test-rules", help="run rule test cases")
    s.add_argument("--rules", required=True)
    s.add_argument("--cases", required=True)
    s.add_argument("--format", choices=list(OUTPUT_FORMATS), default="text")
    s.add_argument("--out")
    add_json(s)
    s.set_defaults(func=cmd_test_rules)

    s = sub.add_parser("remediate", help="runbook for a cluster (or an ad-hoc error)")
    s.add_argument("fingerprint", nargs="?")
    s.add_argument("--type", help="ad-hoc exception type instead of a cluster")
    s.add_argument("--message", help="ad-hoc exception message")
    s.add_argument("--class", dest="cls", help="force a knowledge-base class")
    s.add_argument("--format", choices=["md", "json"], default="md")
    s.add_argument("--out")
    s.add_argument("--execute", action="store_true", help="run safe automatable steps (dry run unless --no-dry-run)")
    s.add_argument("--no-dry-run", action="store_true")
    s.add_argument("--allow-network", action="store_true", help="permit network probes (tcp/dns)")
    s.add_argument("--allow-commands", action="store_true", help="permit argv command steps flagged safe")
    add_json(s)
    s.set_defaults(func=cmd_remediate)

    s = sub.add_parser("report", help="incident report (md, text, json, sarif, junit, github-summary)")
    s.add_argument("--out")
    s.add_argument("--rules")
    s.add_argument("--top", type=int, default=10)
    s.add_argument("--title", default="Incident report")
    s.add_argument("--format", choices=list(OUTPUT_FORMATS), default="md")
    add_json(s)
    s.set_defaults(func=cmd_report)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (KeyError, OSError, sqlite3.Error, RuleError, ValueError) as exc:
        msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(f"error: {msg}", file=sys.stderr)
        return 2
