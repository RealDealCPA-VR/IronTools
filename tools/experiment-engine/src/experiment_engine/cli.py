"""Command-line interface: ``irontools-experiment-engine`` / ``python -m experiment_engine``."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .compare import compare_results
from .engine import Engine, clean_json, load_results, save_results
from .report import leaderboard, render_html, render_markdown
from .selection import _fmt
from .spec import SpecError, load_experiment, validate


def _print_json(data: Any) -> None:
    print(json.dumps(clean_json(data), indent=2, default=repr))


def _progress(unit: dict[str, Any], done: int, total: int) -> None:
    recs = unit["records"]
    mark = "." if all(r["ok"] and r["correct"] for r in recs) else ("E" if any(not r["ok"] for r in recs) else "x")
    sys.stderr.write(mark)
    if done % 50 == 0 or done == total:
        sys.stderr.write(f" {done}/{total}\n")
    sys.stderr.flush()


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        exp = load_experiment(args.experiment)
    except SpecError as exc:
        print(f"invalid: {exc}", file=sys.stderr)
        return 1
    problems = validate(exp, deep=not args.shallow)
    if args.json:
        _print_json({"valid": not problems, "problems": problems, "candidates": [c.name for c in exp.candidates]})
        return 0 if not problems else 1
    if problems:
        print(f"{args.experiment}: {len(problems)} problem(s)")
        for p in problems:
            print(f"  - {p}")
        return 1
    plan = Engine(exp).plan() if not args.shallow else None
    print(f"{args.experiment}: valid ({len(exp.candidates)} candidates"
          + (f", {plan['cases']} cases, up to {plan['max_trials']} trials" if plan else "") + ")")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    try:
        exp = load_experiment(args.experiment)
    except SpecError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.trials is not None:
        exp.trials = args.trials
    if args.warmup is not None:
        exp.warmup = args.warmup
    if args.seed is not None:
        exp.seed = args.seed
    if args.workers is not None:
        exp.execution.workers = args.workers
    if args.mode:
        exp.execution.mode = args.mode
    if args.timeout is not None:
        exp.timeout = args.timeout
    if args.tournament:
        exp.tournament.enabled = True
    if args.keep_workdirs:
        exp.execution.keep_workdirs = True
    engine = Engine(exp, progress=None if (args.quiet or args.json) else _progress)
    if args.dry_run:
        try:
            problems = validate(exp)
            plan = engine.plan()
        except Exception as exc:  # noqa: BLE001
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _print_json({**plan, "problems": problems})
        else:
            print(f"dry run of {plan['experiment']}: {len(plan['candidates'])} candidates x {plan['cases']} cases "
                  f"= {plan['units']} units, up to {plan['max_trials']} timed trials ({plan['execution']} mode)")
            for c in exp.candidates:
                what = c.target if c.kind == "python" else " ".join(c.command)
                print(f"  {c.name:<20} {c.kind:<8} {what}")
            if plan["tournament_rounds"]:
                print(f"  tournament rounds (trials per round): {plan['tournament_rounds']}")
            for p in problems:
                print(f"  problem: {p}")
        return 0 if not problems else 1
    try:
        results = engine.run()
    except SpecError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out = args.out or str(Path(args.experiment).with_suffix("")) + ".results.json"
    save_results(results, out)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        text = render_html(results) if args.report.endswith((".html", ".htm")) else render_markdown(results)
        Path(args.report).write_text(text, encoding="utf-8")
    d = results["decision"]
    if args.json:
        _print_json({"results": out, "status": d["status"], "winner": d["winner"], "tied": d["tied"],
                     "ranking": d["ranking"], "justification": d["justification"], "elapsed_s": results["elapsed_s"]})
        return 0
    print()
    _print_board(results)
    print()
    print(d["justification"])
    print(f"\nresults: {out}" + (f"\nreport:  {args.report}" if args.report else ""))
    return 0


def _print_board(results: dict[str, Any]) -> None:
    rows = leaderboard(results)
    width = max([len(r["candidate"]) for r in rows] + [9])
    print(f"{'#':>2}  {'candidate':<{width}}  {'status':<22}{'correct':>8}  {'wall Σ':>10}  {'relative':>8}  {'peak mem':>10}")
    for r in rows:
        rel = f"{r['relative_speed']:.2f}x" if r["relative_speed"] is not None else "—"
        wall = _fmt(r["wall_time_total"], "wall_time") if r["wall_time_total"] is not None else "—"
        mem = _fmt(r["peak_memory"], "peak_memory") if r["peak_memory"] is not None else "—"
        print(f"{r['rank']:>2}  {r['candidate']:<{width}}  {r['status']:<22}{r['correctness']:>8.1%}  {wall:>10}  {rel:>8}  {mem:>10}")


def cmd_report(args: argparse.Namespace) -> int:
    try:
        results = load_results(args.results)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    fmt = args.format or ("html" if args.out and args.out.endswith((".html", ".htm")) else "md")
    text = render_html(results) if fmt == "html" else render_markdown(results)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {fmt} report to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_leaderboard(args: argparse.Namespace) -> int:
    try:
        results = load_results(args.results)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json(leaderboard(results))
    else:
        _print_board(results)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    try:
        old, new = load_results(args.old), load_results(args.new)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    cmp = compare_results(old, new, alpha=args.alpha, min_effect=args.min_effect, min_change=args.min_change)
    if args.json:
        _print_json(cmp)
    else:
        print(f"comparable cases: {cmp['comparable_cases']}")
        if cmp["mismatched_inputs"]:
            print(f"WARNING: inputs differ for cases {', '.join(cmp['mismatched_inputs'])} (excluded)")
        for k, (a, b) in cmp["environment_changes"].items():
            print(f"environment: {k}: {a} -> {b}")
        print(f"winner: {cmp['winner_old'] or cmp['status_old']} -> {cmp['winner_new'] or cmp['status_new']}"
              + ("  (CHANGED)" if cmp["winner_changed"] else ""))
        print(f"\n{'candidate':<22}{'metric':<14}{'new/old':>9}{'p':>9}{'delta':>8}  verdict")
        for r in cmp["rows"]:
            ratio = f"{r['ratio']:.3f}" if isinstance(r.get("ratio"), (int, float)) else "—"
            p = f"{r['p_value']:.3g}" if r.get("p_value") is not None else "—"
            dl = f"{r['delta']:+.2f}" if r.get("delta") is not None else "—"
            print(f"{r['candidate']:<22}{r['metric']:<14}{ratio:>9}{p:>9}{dl:>8}  {r['verdict']}")
    if args.fail_on_regression and cmp["regressions"]:
        return 3
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-experiment-engine",
                                description="Run competing implementations on identical benchmarks and pick the winner.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="check an experiment definition")
    v.add_argument("experiment")
    v.add_argument("--shallow", action="store_true", help="do not import candidates or build cases")
    v.add_argument("--json", action="store_true")
    v.set_defaults(func=cmd_validate)

    r = sub.add_parser("run", help="run an experiment")
    r.add_argument("experiment")
    r.add_argument("--out", help="results JSON (default: <experiment>.results.json)")
    r.add_argument("--report", help="also write a report (.html or .md)")
    r.add_argument("--trials", type=int)
    r.add_argument("--warmup", type=int)
    r.add_argument("--seed", type=int)
    r.add_argument("--workers", type=int)
    r.add_argument("--timeout", type=float, help="per-trial timeout in seconds")
    r.add_argument("--mode", choices=["process", "thread", "serial"])
    r.add_argument("--tournament", action="store_true", help="successive halving across candidates")
    r.add_argument("--keep-workdirs", action="store_true")
    r.add_argument("--dry-run", action="store_true", help="validate and show the plan without running anything")
    r.add_argument("--quiet", "-q", action="store_true")
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=cmd_run)

    rp = sub.add_parser("report", help="render a report from a results file")
    rp.add_argument("results")
    rp.add_argument("--format", choices=["md", "html"])
    rp.add_argument("--out")
    rp.set_defaults(func=cmd_report)

    lb = sub.add_parser("leaderboard", help="print the ranked leaderboard")
    lb.add_argument("results")
    lb.add_argument("--json", action="store_true")
    lb.set_defaults(func=cmd_leaderboard)

    c = sub.add_parser("compare", help="compare two results files (re-run comparison)")
    c.add_argument("old")
    c.add_argument("new")
    c.add_argument("--alpha", type=float, default=0.05)
    c.add_argument("--min-effect", type=float, default=0.147, help="minimum |Cliff's delta| to report a change")
    c.add_argument("--min-change", type=float, default=0.05, help="minimum relative change of the median (0.05 = 5%%)")
    c.add_argument("--fail-on-regression", action="store_true", help="exit 3 if any regression is detected")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_compare)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):  # pragma: no cover
            pass
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
