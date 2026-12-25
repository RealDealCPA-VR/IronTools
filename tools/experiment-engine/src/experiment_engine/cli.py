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
from .report import FORMATS, leaderboard, render, render_compare, render_gate, render_html, render_markdown
from .selection import _fmt
from .spec import SpecError, load_experiment, validate


def _print_json(data: Any) -> None:
    print(json.dumps(clean_json(data), indent=2, default=repr))


def _write_or_print(text: str, out: str | None) -> None:
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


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
    fmt = "json" if args.json else args.format
    quiet_progress = args.quiet or fmt in ("json", "sarif", "junit")
    engine = Engine(exp, progress=None if quiet_progress else _progress)
    if args.dry_run:
        try:
            problems = validate(exp)
            plan = engine.plan()
        except Exception as exc:  # noqa: BLE001
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if fmt == "json":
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
        if args.report.endswith((".html", ".htm")):
            rep_fmt = "html"
        elif args.report.endswith(".sarif"):
            rep_fmt = "sarif"
        elif args.report.endswith(".xml"):
            rep_fmt = "junit"
        else:
            rep_fmt = "md"
        text = render(results, rep_fmt, artifact_uri=args.experiment)
        Path(args.report).write_text(text, encoding="utf-8")
    d = results["decision"]
    if fmt == "json":
        _print_json({"results": out, "status": d["status"], "winner": d["winner"], "tied": d["tied"],
                     "ranking": d["ranking"], "justification": d["justification"], "elapsed_s": results["elapsed_s"]})
        return 0
    if fmt != "text":
        sys.stdout.write(render(results, fmt, artifact_uri=args.experiment))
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
    if args.json:
        fmt = "json"
    else:
        fmt = args.format or ("html" if args.out and args.out.endswith((".html", ".htm")) else "md")
    text = render(results, fmt, artifact_uri=args.results)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {fmt} report to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    try:
        results = load_results(args.results)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    d = results["decision"]
    gate_map = d.get("gate", {})
    reasons: list[str] = []
    if not results.get("input_integrity", True):
        reasons.append("input integrity mismatch detected")
    if d.get("status") == "no_eligible":
        reasons.append("no eligible candidate passed the correctness gate")
    if args.require_winner and d.get("status") != "winner":
        reasons.append(f"expected a single winner, got status={d.get('status')}")
    if args.fail_on_gated:
        gated = [name for name, g in gate_map.items() if not g.get("passed", True)]
        if gated:
            reasons.append(f"gated-out candidates: {', '.join(sorted(gated))}")
    if args.candidate:
        if args.candidate not in gate_map:
            reasons.append(f"candidate {args.candidate!r} not found in results")
        elif not gate_map[args.candidate].get("passed", True):
            reasons.append(f"candidate {args.candidate!r} failed the correctness gate")
    passed = not reasons
    fmt = "json" if args.json else args.format
    _write_or_print(
        render_gate(results, fmt, passed=passed, reasons=reasons, artifact_uri=args.results, candidate=args.candidate),
        args.out,
    )
    return 0 if passed else 1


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
    fmt = "json" if args.json else args.format
    _write_or_print(render_compare(cmp, fmt, artifact_uri=args.new), args.out)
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
    r.add_argument("--format", choices=list(FORMATS), default="text")
    r.add_argument("--json", action="store_true", help="shorthand for --format json")
    r.set_defaults(func=cmd_run)

    rp = sub.add_parser("report", help="render a report from a results file")
    rp.add_argument("results")
    rp.add_argument("--format", choices=["text", "json", "md", "html", "sarif", "junit", "github-summary"])
    rp.add_argument("--json", action="store_true", help="shorthand for --format json")
    rp.add_argument("--out")
    rp.set_defaults(func=cmd_report)

    g = sub.add_parser("gate", help="check correctness/winner gates on a results file")
    g.add_argument("results")
    g.add_argument("--require-winner", action="store_true", help="fail unless a single statistical winner emerged")
    g.add_argument("--fail-on-gated", action="store_true", help="fail if any candidate was gated out")
    g.add_argument("--candidate", help="require a specific candidate to pass the correctness gate")
    g.add_argument("--format", choices=list(FORMATS), default="text")
    g.add_argument("--json", action="store_true", help="shorthand for --format json")
    g.add_argument("--out")
    g.set_defaults(func=cmd_gate)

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
    c.add_argument("--format", choices=list(FORMATS), default="text")
    c.add_argument("--out")
    c.add_argument("--json", action="store_true", help="shorthand for --format json")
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
