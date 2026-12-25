"""Command-line interface: ``irontools-code-indexer`` / ``python -m code_indexer``."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .formats import REPORT_FORMATS, format_cycles, format_dead
from .graph import Graph
from .indexer import CodeIndex
from .search import Searcher

DEFAULT_DB = ".code-index.db"


class CliError(Exception):
    pass


def _db_path(args) -> str:
    return args.db or os.environ.get("CODE_INDEXER_DB") or DEFAULT_DB


def _open(args, must_exist: bool = True, read_only: bool | None = None) -> CodeIndex:
    path = _db_path(args)
    if must_exist and not Path(path).is_file():
        raise CliError(f"index not found: {path} (run `index` first or pass --db)")
    return CodeIndex(path, read_only=must_exist if read_only is None else read_only)


def _check_depth(depth: int) -> int:
    if depth < 0:
        raise CliError(f"depth must be >= 0, got {depth}")
    return depth


def _emit(args, data, text_fn) -> None:
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2, default=str))
    else:
        text_fn(data)


def _resolve_symbols(g: Graph, spec: str, repo: str | None) -> list:
    syms = g.find(spec, repo)
    if not syms:
        raise CliError(f"no symbol matches {spec!r}")
    return syms


def _resolve_modules(g: Graph, spec: str, repo: str | None) -> list:
    mods = g.find_module(spec, repo)
    if not mods:
        raise CliError(f"no module matches {spec!r}")
    return mods


def _note_ambiguous(args, items, what: str) -> None:
    if len(items) > 1 and not getattr(args, "json", False):
        print(f"# {spec_list(items)} ({len(items)} {what} matched; showing all)", file=sys.stderr)


def spec_list(items) -> str:
    return ", ".join(getattr(i, "location", None) or f"{i.repo}:{i.path}" for i in items)


# ---------------------------------------------------------------------------------------- commands

def cmd_index(args) -> int:
    idx = _open(args, must_exist=False)
    removed_repos: list[str] = []
    missing_repos: list[str] = []
    try:
        if args.remove:
            for name in args.remove:
                if idx.remove_repo(name):
                    removed_repos.append(name)
                else:
                    missing_repos.append(name)
            if not args.paths:
                def remove_text(_):
                    for name in removed_repos:
                        print(f"removed {name}")
                    for name in missing_repos:
                        print(f"no such repo: {name}", file=sys.stderr)
                _emit(args, {"removed": removed_repos, "not_found": missing_repos}, remove_text)
                return 0
        if not args.paths:
            raise CliError("give at least one repository path")
        roots = []
        for p in args.paths:
            if "=" in p and not Path(p).exists():
                name, path = p.split("=", 1)
                roots.append((path, name))
            else:
                roots.append(p)
        stats = idx.index(
            roots,
            excludes=args.exclude or (),
            full=args.full,
            respect_gitignore=not args.no_gitignore,
        )
    finally:
        idx.close()

    data = stats.to_dict()
    if args.remove:
        data["removed_repos"] = removed_repos
        data["not_found_repos"] = missing_repos

    def text(d):
        for name in removed_repos:
            print(f"removed {name}")
        for name in missing_repos:
            print(f"no such repo: {name}", file=sys.stderr)
        print(f"indexed {', '.join(d['repos'])}: +{d['added']} added, ~{d['updated']} updated, -{d['removed']} removed, "
              f"{d['unchanged']} unchanged; {d['symbols']} symbols in {d['seconds']}s -> {_db_path(args)}")
        for e in d["errors"]:
            print(f"  warning: {e}")
    _emit(args, data, text)
    return 0


def cmd_search(args) -> int:
    with _open(args) as idx:
        hits = Searcher(idx).search(" ".join(args.query), limit=args.limit, kinds=args.kind, repo=args.repo,
                                    lang=args.lang, alpha=args.alpha, use_synonyms=not args.no_synonyms,
                                    use_fts=not args.no_fts, snippet_lines=args.snippet)

    def text(_):
        if not hits:
            print("no results")
        for i, h in enumerate(hits, 1):
            print(f"{i:2}. {h.qualname}  [{h.kind}]  {h.location}  score={h.score:.3f}")
            if h.signature:
                print(f"      {h.signature}")
            if h.docstring:
                print(f"      \"{h.docstring.strip().splitlines()[0][:100]}\"")
            for ln, src in h.snippet:
                print(f"      {ln:4} | {src}")
    _emit(args, [h.to_dict() for h in hits], text)
    return 0 if hits else 1


def cmd_def(args) -> int:
    with _open(args) as idx:
        g = Graph(idx)
        defs = g.definition(args.symbol, args.repo)
    if not defs:
        raise CliError(f"no symbol matches {args.symbol!r}")

    def text(ds):
        for d in ds:
            print(f"{d['display']}  [{d['kind']}]  {d['location']}-{d['end_line']}")
            if d["signature"]:
                print(f"  {d['signature']}")
            if d["docstring"]:
                for line in d["docstring"].strip().splitlines()[:6]:
                    print(f"  | {line}")
            if d["bases"]:
                print(f"  bases: {', '.join(d['bases'])}")
            if d["subclasses"]:
                print(f"  subclasses: {', '.join(d['subclasses'])}")
            if d["members"]:
                print(f"  members: {', '.join(d['members'])}")
    _emit(args, defs, text)
    return 0


def cmd_refs(args) -> int:
    with _open(args) as idx:
        g = Graph(idx)
        syms = _resolve_symbols(g, args.symbol, args.repo)
        result = {s.display + "@" + s.location: g.references(s.id) for s in syms}

    def text(res):
        for key, refs in res.items():
            print(f"{key}: {len(refs)} reference(s)")
            for r in refs:
                conf = "" if (r["confidence"] or 1) >= 0.9 else f"  (confidence {r['confidence']:.1f})"
                print(f"  {r['repo']}:{r['path']}:{r['line']}  {r['kind']:9} {r['text']}  in {r['scope']}{conf}")
    _emit(args, result, text)
    return 0


def _calls(args, reverse: bool) -> int:
    depth = _check_depth(args.depth)
    with _open(args) as idx:
        g = Graph(idx)
        syms = _resolve_symbols(g, args.symbol, args.repo)
        ids = [s.id for s in syms]
        res = g.callers(ids, depth) if reverse else g.callees(ids, depth, include_unresolved=args.unresolved)

    def text(rows):
        label = "callers" if reverse else "callees"
        print(f"{label} of {', '.join(s.display for s in syms)} (depth {depth}): {len(rows)}")
        for r in rows:
            if r.get("unresolved"):
                print(f"  {'  ' * (r['depth'] - 1)}{r['display']}  (unresolved, line {r['call_line']})")
            else:
                print(f"  {'  ' * (r['depth'] - 1)}{r['display']}  [{r['kind']}]  {r['location']}")
    _emit(args, res, text)
    return 0


def cmd_callers(args) -> int:
    return _calls(args, True)


def cmd_callees(args) -> int:
    return _calls(args, False)


def cmd_deps(args) -> int:
    depth = _check_depth(args.depth)
    with _open(args) as idx:
        g = Graph(idx)
        mods = _resolve_modules(g, args.module, args.repo)
        ids = [m.file_id for m in mods]
        rows = g.deps(ids, depth, reverse=args.reverse)
        external = g.external_deps(ids) if args.external else []

    def text(_):
        what = "dependents" if args.reverse else "dependencies"
        print(f"{what} of {', '.join(m.module for m in mods)} (depth {depth}): {len(rows)}")
        for r in rows:
            names = f"  ({', '.join(r['names'])})" if r["names"] else ""
            print(f"  {'  ' * (r['depth'] - 1)}{r['module']}  {r['repo']}:{r['path']}{names}")
        if external:
            print(f"external: {', '.join(external)}")
    _emit(args, {"modules": rows, "external": external}, text)
    return 0


def cmd_path(args) -> int:
    with _open(args) as idx:
        g = Graph(idx)
        src = _resolve_modules(g, args.source, None)
        dst = _resolve_modules(g, args.target, None)
        chain = g.path([m.file_id for m in src], [m.file_id for m in dst])
    data = [m.to_dict() for m in chain] if chain else None

    def text(d):
        if d is None:
            print(f"no import path from {args.source} to {args.target}")
        else:
            print(" -> ".join(m["module"] for m in d))
    _emit(args, data, text)
    return 0 if chain else 1


def cmd_impact(args) -> int:
    depth = _check_depth(args.depth)
    with _open(args) as idx:
        g = Graph(idx)
        syms = [] if args.module else g.find(args.target, args.repo)
        mods = g.find_module(args.target, args.repo) if (args.module or not syms) else []
        if not syms and not mods:
            raise CliError(f"no symbol or module matches {args.target!r}")
        res = g.impact([s.id for s in syms], [m.file_id for m in mods], depth=depth)
        res["target"] = [s.display for s in syms] + [m.module for m in mods]

    def text(r):
        print(f"impact of changing {', '.join(r['target'])}:")
        print(f"  symbols affected: {len(r['symbols'])}")
        for s in r["symbols"]:
            print(f"    [{s['distance']}] {s['display']}  [{s['kind']}]  {s['location']}")
        print(f"  modules affected: {len(r['modules'])}")
        for m in r["modules"]:
            print(f"    {m}")
        if r["tests"]:
            print(f"  tests to run: {', '.join(r['tests'])}")
    _emit(args, res, text)
    return 0


def cmd_cycles(args) -> int:
    with _open(args) as idx:
        g = Graph(idx)
        comps = g.cycles(args.repo)
        data = [{"modules": [m.to_dict() for m in c], "path": [m.module for m in g.cycle_path(c)]} for c in comps]

    fmt = "json" if args.json else args.format
    print(format_cycles(data, fmt, version=__version__))
    return 1 if (args.fail and comps) else 0


def cmd_dead(args) -> int:
    with _open(args) as idx:
        g = Graph(idx)
        syms = g.dead(args.repo, include_public=args.include_public, include_tests=args.include_tests)
        data = [s.to_dict() for s in syms]

    fmt = "json" if args.json else args.format
    print(format_dead(data, fmt, version=__version__))
    return 1 if (args.fail and syms) else 0


def cmd_stats(args) -> int:
    with _open(args) as idx:
        g = Graph(idx)
        st = g.stats()
        st["cross_repo"] = g.cross_repo()

    def text(s):
        print(f"index: {_db_path(args)}  ({s['db_bytes']} bytes, fts5={'yes' if s['fts5'] else 'no'}, embedder={s['embedder']})")
        for r in s["repos"]:
            print(f"  repo {r['name']}: {r['files']} files, {r['symbols']} symbols  ({r['root']})")
        print(f"files: {s['files']} ({', '.join(f'{k} {v}' for k, v in s['languages'].items())}), lines: {s['lines']}")
        print(f"symbols: {s['symbols']} ({', '.join(f'{k} {v}' for k, v in s['kinds'].items())})")
        rr = s["references"]
        print(f"references: {rr['total']} ({rr['resolved']} resolved)")
        print(f"calls: {s['calls']['total']} ({s['calls']['resolved']} resolved)")
        im = s["imports"]
        print(f"imports: {im['total']} ({im['internal']} internal, {im['external']} external)")
        print(f"inheritance edges: {s['inheritance_edges']}")
        print(f"cross-repo edges: {len(s['cross_repo'])}")
        for e in s["cross_repo"]:
            print(f"  {e['kind']}: {e['src_repo']}:{e['src_path']}:{e['line']} -> {e['dst_repo']}:{e['dst_path']}  ({e['raw']})")
        for e in s["parse_errors"]:
            print(f"  parse error: {e}")
    _emit(args, st, text)
    return 0


def cmd_export(args) -> int:
    depth = _check_depth(args.depth)
    fmt = "json" if args.json else args.format
    with _open(args) as idx:
        g = Graph(idx)
        focus: list[int] = []
        if args.focus:
            if args.kind == "modules":
                focus = [m.file_id for m in _resolve_modules(g, args.focus, args.repo)]
            else:
                focus = [s.id for s in _resolve_symbols(g, args.focus, args.repo)]
        out = g.export(args.kind, fmt, repo=args.repo, focus=focus, depth=depth)
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(out)
    return 0


# ---------------------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-code-indexer",
                                description="Semantic code indexer: search and graph queries "
                                "over Python, JS/TS, Go, Rust, Java, and C# repositories.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", help=f"index database (default: $CODE_INDEXER_DB or {DEFAULT_DB})")
    common.add_argument("--json", action="store_true", help="machine-readable JSON output")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("index", parents=[common], help="index or incrementally re-index repositories")
    s.add_argument("paths", nargs="*", help="repository roots; NAME=PATH sets the repo name")
    s.add_argument("--exclude", action="append", help="glob of files to skip (repeatable)")
    s.add_argument("--no-gitignore", action="store_true", help="do not skip files matched by .gitignore")
    s.add_argument("--full", action="store_true", help="re-parse every file even if unchanged")
    s.add_argument("--remove", action="append", metavar="NAME", help="drop a repository from the index")
    s.set_defaults(func=cmd_index)

    s = sub.add_parser("search", parents=[common], help="semantic search for symbols")
    s.add_argument("query", nargs="+")
    s.add_argument("-n", "--limit", type=int, default=10)
    s.add_argument("--kind", action="append", help="restrict to symbol kind (function, method, class, ...)")
    s.add_argument("--repo")
    s.add_argument("--lang", choices=["python", "javascript", "typescript", "go", "rust", "java", "csharp"])
    s.add_argument("--alpha", type=float, default=0.3, help="vector weight in [0,1] (0 = lexical only)")
    s.add_argument("--no-synonyms", action="store_true")
    s.add_argument("--no-fts", action="store_true", help="do not use the FTS5 prefilter")
    s.add_argument("--snippet", type=int, default=4, help="source lines per hit (0 = none)")
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("def", parents=[common], help="show where a symbol is defined")
    s.add_argument("symbol")
    s.add_argument("--repo")
    s.set_defaults(func=cmd_def)

    s = sub.add_parser("refs", parents=[common], help="list references to a symbol")
    s.add_argument("symbol")
    s.add_argument("--repo")
    s.set_defaults(func=cmd_refs)

    for name, fn, hlp in (("callers", cmd_callers, "who calls this symbol (transitively)"),
                          ("callees", cmd_callees, "what this symbol calls (transitively)")):
        s = sub.add_parser(name, parents=[common], help=hlp)
        s.add_argument("symbol")
        s.add_argument("-d", "--depth", type=int, default=1)
        s.add_argument("--repo")
        if name == "callees":
            s.add_argument("--unresolved", action="store_true", help="also list calls that could not be resolved")
        s.set_defaults(func=fn)

    s = sub.add_parser("deps", parents=[common], help="module import dependencies")
    s.add_argument("module")
    s.add_argument("-d", "--depth", type=int, default=1)
    s.add_argument("--reverse", action="store_true", help="modules that depend on this one")
    s.add_argument("--external", action="store_true", help="also list external (unindexed) imports")
    s.add_argument("--repo")
    s.set_defaults(func=cmd_deps)

    s = sub.add_parser("path", parents=[common], help="shortest import path between two modules")
    s.add_argument("source")
    s.add_argument("target")
    s.set_defaults(func=cmd_path)

    s = sub.add_parser("impact", parents=[common], help="what is affected if a symbol or module changes")
    s.add_argument("target")
    s.add_argument("--module", action="store_true", help="treat TARGET as a module")
    s.add_argument("-d", "--depth", type=int, default=5)
    s.add_argument("--repo")
    s.set_defaults(func=cmd_impact)

    s = sub.add_parser("cycles", parents=[common], help="detect import cycles (Tarjan SCC)")
    s.add_argument("--repo")
    s.add_argument("--format", choices=list(REPORT_FORMATS), default="text", help="output format")
    s.add_argument("--fail", action="store_true", help="exit 1 when cycles exist (CI)")
    s.set_defaults(func=cmd_cycles)

    s = sub.add_parser("dead", parents=[common], help="dead-code candidates (unreferenced private symbols)")
    s.add_argument("--repo")
    s.add_argument("--include-public", action="store_true")
    s.add_argument("--include-tests", action="store_true")
    s.add_argument("--format", choices=list(REPORT_FORMATS), default="text", help="output format")
    s.add_argument("--fail", action="store_true", help="exit 1 when candidates exist (CI)")
    s.set_defaults(func=cmd_dead)

    s = sub.add_parser("stats", parents=[common], help="index statistics and cross-repo edges")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("export", parents=[common], help="export a graph as DOT, mermaid or JSON")
    s.add_argument("--kind", choices=["modules", "calls", "classes"], default="modules")
    s.add_argument("--format", choices=["dot", "mermaid", "json"], default="dot")
    s.add_argument("--focus", help="symbol or module to centre the graph on")
    s.add_argument("-d", "--depth", type=int, default=2)
    s.add_argument("--repo")
    s.add_argument("-o", "--output")
    s.set_defaults(func=cmd_export)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # UTF-8 output everywhere (also on Windows pipes); never crash on encoding
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    try:
        return int(args.func(args) or 0)
    except CliError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (FileNotFoundError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except sqlite3.Error as e:
        print(f"error: database error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
