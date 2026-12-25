"""Command-line interface: ``irontools-context-optimizer`` / ``python -m context_optimizer``."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .chunking import ChunkOptions, chunk_source
from .compress import render
from .evaluate import evaluate, format_table, load_dataset
from .model import LEVEL_BY_NAME, LEVEL_NAMES
from .optimizer import STRATEGIES, ContextOptimizer
from .pack import pack_order
from .scoring import Weights
from .sources import load_sources, source_from_text
from .tokens import get_estimator


class CliError(Exception):
    pass


def _optimizer(args) -> ContextOptimizer:
    return ContextOptimizer(estimator=get_estimator(args.estimator), weights=Weights.parse(getattr(args, "weights", None)),
                            chunk_options=ChunkOptions(max_tokens=args.max_chunk_tokens),
                            dedup_threshold=getattr(args, "dedup_threshold", 0.7), seed=getattr(args, "seed", 0))


def _task(args) -> str:
    if args.task_file:
        return Path(args.task_file).read_text(encoding="utf-8").strip()
    if args.task is None:
        raise CliError("give a task (positional) or --task-file")
    return args.task


def _pool(args, co: ContextOptimizer):
    paths = list(args.sources or [])
    if args.task_file and args.task:  # with --task-file the first positional is a source, not the task
        paths.insert(0, args.task)
    stdin_name = getattr(args, "stdin_source", None)
    if not paths and not stdin_name:
        raise CliError("give at least one source file or directory (or --stdin-source)")
    sources = load_sources(paths, base=args.base, excludes=args.exclude or ()) if paths else []
    if stdin_name:
        sources.append(source_from_text(sys.stdin.read(), path=stdin_name, order=len(sources)))
    if not sources:
        raise CliError("no readable sources found")
    return co.chunk(sources)


def _select(args):
    co = _optimizer(args)
    task = _task(args)
    chunks = _pool(args, co)
    levels = None
    if args.levels is not None:
        parts = [x.strip() for x in args.levels.split(",") if x.strip()]
        if not parts:
            raise CliError("levels must not be empty")
        bad = [x for x in parts if x not in LEVEL_BY_NAME]
        if bad:
            raise CliError(f"unknown compression level(s): {', '.join(bad)} (valid: {', '.join(LEVEL_BY_NAME)})")
        levels = [LEVEL_BY_NAME[x] for x in parts]
    sel = co.optimize(task, chunks, args.budget, mode=args.mode, strategy=args.strategy, threshold=args.threshold,
                      min_relevance=args.min_relevance, levels=levels, dedup=not args.no_dedup)
    return co, sel


def _write(path: str | None, text: str) -> None:
    if path:
        Path(path).write_text(text, encoding="utf-8")
        print(f"wrote {path}", file=sys.stderr)
    else:
        sys.stdout.write(text)


# ---------------------------------------------------------------------------------------- commands

def cmd_select(args) -> int:
    co, sel = _select(args)
    if args.json:
        print(json.dumps(co.manifest(sel), indent=2))
        return 0
    print(f"selected {len(sel.chunks)}/{len(sel.all_chunks)} chunks, {sel.tokens_used}/{sel.budget} tokens "
          f"(pool {sel.total_tokens}, saved {sel.savings:.0%}) [{sel.strategy}]")
    for c in pack_order(sel):
        d = sel.decisions[c.id]
        print(f"  {c.id:45} {LEVEL_NAMES[d.level]:10} {d.tokens:5} tok  score {d.score:.3f}  {d.reason}")
    return 0


def cmd_pack(args) -> int:
    co, sel = _select(args)
    md = co.pack(sel, header=not args.no_header)
    man = co.manifest(sel) if (args.manifest or args.json) else None
    if args.manifest and man is not None:
        Path(args.manifest).write_text(json.dumps(man, indent=2), encoding="utf-8")
        print(f"wrote {args.manifest}", file=sys.stderr)
    if args.json:
        if args.output:
            _write(args.output, md)
            print(json.dumps(man, indent=2))
        else:
            print(json.dumps({"markdown": md, "manifest": man}, indent=2))
        return 0
    _write(args.output, md)
    return 0


def cmd_explain(args) -> int:
    co, sel = _select(args)
    if args.json:
        m = co.manifest(sel)
        print(json.dumps({"included": m["included"], "excluded": m["excluded"]}, indent=2))
    else:
        sys.stdout.write(co.explain(sel))
    return 0


def cmd_eval(args) -> int:
    co = _optimizer(args)
    tasks, base = load_dataset(args.dataset)
    if args.task_id:
        tasks = [t for t in tasks if t.id in args.task_id]
        if not tasks:
            raise CliError(f"no task with id {args.task_id}")
    if args.budget is not None:
        for t in tasks:
            t.budget = args.budget
    strategies = [s.strip() for s in args.strategies.split(",")]
    for s in strategies:
        if s not in STRATEGIES:
            raise CliError(f"unknown strategy {s!r} ({', '.join(STRATEGIES)})")
    report = evaluate(co, tasks, base, strategies, mode=args.mode, oracle=args.oracle)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        sys.stdout.write(format_table(report, per_task=args.per_task))
    return 0


def cmd_chunk(args) -> int:
    co = _optimizer(args)
    chunks = co.chunk(load_sources(args.sources, base=args.base, excludes=args.exclude or ()))
    rows = []
    for c in chunks:
        toks = {LEVEL_NAMES[lv]: co.estimator.count(render(c, lv)) for lv in range(4)}
        rows.append({"id": c.id, "kind": c.kind, "lang": c.lang, "title": c.title, "symbol": c.symbol,
                     "lines": [c.start_line, c.end_line] if c.start_line else None, "tokens": toks,
                     "defines": c.defines, "companions": c.companions,
                     **({"text": render(c, LEVEL_BY_NAME[args.show])} if args.show else {})})
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    for r in rows:
        t = r["tokens"]
        print(f"{r['id']:45} {r['kind']:11} full {t['full']:5}  stripped {t['stripped']:5}  "
              f"signatures {t['signatures']:5}  summary {t['summary']:4}  {r['title'][:60]}")
        if args.show:
            print("    " + r["text"].replace("\n", "\n    "))
    print(f"{len(rows)} chunks, {sum(r['tokens']['full'] for r in rows)} tokens at full level")
    return 0


def cmd_tokens(args) -> int:
    est = get_estimator(args.estimator)
    rows = []
    if not args.sources or args.sources == ["-"]:
        text = sys.stdin.read()
        rows.append({"path": "<stdin>", "chars": len(text), "tokens": est.count(text)})
    else:
        for s in load_sources(args.sources, base=args.base, excludes=args.exclude or ()):
            if not s.text and s.data:
                chunks = chunk_source(s)
                chars = sum(len(c.text) for c in chunks)
                toks = sum(est.count(c.text) for c in chunks)
            else:
                chars = len(s.text)
                toks = est.count(s.text)
            rows.append({"path": s.path, "chars": chars, "tokens": toks})
    total = sum(r["tokens"] for r in rows)
    if args.json:
        print(json.dumps({"estimator": est.name, "files": rows, "total": total}, indent=2))
        return 0
    for r in rows:
        print(f"{r['tokens']:8}  {r['path']}")
    print(f"{total:8}  total ({est.name})")
    return 0


# ---------------------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-context-optimizer",
                                description="Pick the smallest sufficient context for a task under a token budget.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable JSON output")
    common.add_argument("--estimator", default="heuristic", help="heuristic | chars[:N] | tiktoken | auto")
    common.add_argument("--max-chunk-tokens", type=int, default=350, help="split larger code/doc units")
    common.add_argument("--base", help="display paths relative to this directory")
    common.add_argument("--exclude", action="append", help="glob of files to skip (repeatable)")

    sel = argparse.ArgumentParser(add_help=False)
    sel.add_argument("task", nargs="?", help="task description")
    sel.add_argument("sources", nargs="*", help="files and directories forming the candidate pool")
    sel.add_argument("--task-file", help="read the task description from a file")
    sel.add_argument("-b", "--budget", type=int, default=4000, help="token budget (default 4000)")
    sel.add_argument("--mode", choices=["budget", "minimal"], default="budget",
                     help="budget: use the budget while it helps; minimal: stop at diminishing returns")
    sel.add_argument("--threshold", type=float, default=0.1, help="minimal mode: relative marginal-gain cutoff")
    sel.add_argument("--min-relevance", type=float, default=0.08)
    sel.add_argument("--strategy", choices=list(STRATEGIES), default="optimizer")
    sel.add_argument("--levels", help="allowed compression levels, e.g. full,stripped,signatures,summary")
    sel.add_argument("--weights", help="scoring weights, e.g. bm25=0.5,mentions=0.8,prior.log=0.6")
    sel.add_argument("--no-dedup", action="store_true", help="keep near-duplicate chunks")
    sel.add_argument("--dedup-threshold", type=float, default=0.7)
    sel.add_argument("--stdin-source", metavar="NAME", help="also read one source from stdin under this name")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("select", parents=[common, sel], help="choose chunks and print the selection")
    s.set_defaults(func=cmd_select)
    s = sub.add_parser("pack", parents=[common, sel], help="write the packed context (markdown) and manifest")
    s.add_argument("-o", "--output", help="markdown output file (default stdout)")
    s.add_argument("--manifest", help="write the manifest JSON here")
    s.add_argument("--no-header", action="store_true")
    s.set_defaults(func=cmd_pack)
    s = sub.add_parser("explain", parents=[common, sel], help="why each chunk was included or excluded")
    s.set_defaults(func=cmd_explain)

    s = sub.add_parser("eval", parents=[common], help="evaluate strategies on a labelled dataset")
    s.add_argument("dataset")
    s.add_argument("--strategies", default="optimizer,bm25,random,full")
    s.add_argument("--mode", choices=["budget", "minimal"], help="override every task's mode")
    s.add_argument("--budget", type=int, help="override every task's budget")
    s.add_argument("--task-id", action="append", help="only these task ids")
    s.add_argument("--oracle", action="store_true", help="also compute the ddmin minimal sufficient subset")
    s.add_argument("--per-task", action="store_true")
    s.add_argument("--seed", type=int, default=0, help="seed for the random strategy")
    s.add_argument("--weights")
    s.set_defaults(func=cmd_eval)

    s = sub.add_parser("chunk", parents=[common], help="show how sources are chunked")
    s.add_argument("sources", nargs="+")
    s.add_argument("--show", choices=list(LEVEL_BY_NAME), help="print each chunk at this level")
    s.set_defaults(func=cmd_chunk)

    s = sub.add_parser("tokens", parents=[common], help="estimate tokens of files (or stdin)")
    s.add_argument("sources", nargs="*")
    s.set_defaults(func=cmd_tokens)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    for stream in (sys.stdin, sys.stdout, sys.stderr):  # UTF-8 everywhere (also on Windows pipes)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
    try:
        return int(args.func(args) or 0)
    except (CliError, ImportError, OSError, ValueError, KeyError) as e:
        msg = e.args[0] if isinstance(e, KeyError) and e.args else e
        print(f"error: {msg}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
