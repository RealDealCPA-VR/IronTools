"""Command-line interface: ``python -m scenario_generator <command> ...`` / ``irontools-scenario-generator``."""
from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .business import PACKS, generate as business_generate, list_packs
from .edge import EDGE_CATEGORIES, from_schema, summarize
from .io import FORMATS, read_records, read_scenarios, write
from .mutate import OPERATORS, generate_mutants
from .pairwise import PairwiseError, coverage, generate_pairwise, load_params, to_scenarios
from .prompts import PERSONAS, TASKS, VARIANTS, generate_prompts, load_tasks
from .runner import (
    ORACLES,
    CallableTarget,
    CommandTarget,
    irontrace,
    render_markdown,
    results_jsonl,
    run_scenarios,
    split_command,
)
from .schema import SchemaError, load_schema, validate
from .synth import Scenario

USAGE_ERROR = 2


def _csv(v: str | None) -> list[str] | None:
    return [x.strip() for x in v.split(",") if x.strip()] if v else None


def _seed(v: str) -> int | str:
    try:
        return int(v)
    except ValueError:
        return v


def _add_output(p: argparse.ArgumentParser) -> None:
    p.add_argument("--seed", type=_seed, default=0, help="random seed (int or string); same seed = same output")
    p.add_argument("--out", "-o", help="output file (default: stdout); format from extension unless --format")
    p.add_argument("--format", "-f", choices=FORMATS, help="jsonl (default), json or csv (nested fields flattened)")
    p.add_argument("--json", action="store_true", help="print a JSON summary (with --out) or a JSON document (without)")


def _emit(items: list[Any], args: argparse.Namespace, summary: dict[str, Any]) -> int:
    if args.json and not args.out:
        print(json.dumps({"summary": summary, "items": [i.to_dict() if isinstance(i, Scenario) else i for i in items]},
                         ensure_ascii=False, indent=2))
        return 0
    write(items, args.out, args.format)
    if args.out:
        summary = {**summary, "out": str(args.out)}
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(f"wrote {summary.get('count', len(items))} item(s) to {args.out}", file=sys.stderr)
    return 0


# ------------------------------------------------------------------------------------------------------------
def cmd_from_schema(args: argparse.Namespace) -> int:
    items = from_schema(args.schema, valid=args.valid, seed=args.seed, edge=not args.no_edge,
                        categories=_csv(args.categories), fields=_csv(args.fields))
    return _emit(items, args, summarize(items))


def cmd_business(args: argparse.Namespace) -> int:
    items = business_generate(args.pack, n=args.n, seed=args.seed, anomalies=_csv(args.anomalies), rate=args.rate)
    counts: dict[str, int] = {}
    for s in items:
        counts[s.category] = counts.get(s.category, 0) + 1
    return _emit(items, args, {"count": len(items), "pack": args.pack, "by_label": counts})


def cmd_prompts(args: argparse.Namespace) -> int:
    custom = load_tasks(args.tasks_file) if args.tasks_file else None
    tasks = _csv(args.tasks)
    if custom and not tasks:
        tasks = [t.name for t in custom]
    items = generate_prompts(tasks=tasks, personas=_csv(args.personas), variants=_csv(args.variants), seed=args.seed,
                             per_combo=args.per_combo, custom_tasks=custom)
    counts: dict[str, int] = {}
    for s in items:
        counts[s.category] = counts.get(s.category, 0) + 1
    return _emit(items, args, {"count": len(items), "by_variant": counts})


def cmd_pairwise(args: argparse.Namespace) -> int:
    params, constraints, include = load_params(args.params)
    rows = generate_pairwise(params, strength=args.strength, constraints=constraints, seed=args.seed, include=include)
    cov = coverage(rows, params, args.strength, constraints)
    summary = {"count": len(rows), "strength": args.strength, "exhaustive": cov["exhaustive_rows"],
               "feasible_tuples": cov["feasible_tuples"], "coverage": round(cov["ratio"], 4),
               "constraint_violations": len(cov["constraint_violations"])}
    items: list[Any] = rows if args.rows else to_scenarios(rows, args.seed, args.strength)
    rc = _emit(items, args, summary)
    if not args.json:
        print(f"{len(rows)} rows cover {cov['covered']}/{cov['feasible_tuples']} feasible {args.strength}-tuples "
              f"(exhaustive: {cov['exhaustive_rows']} rows)", file=sys.stderr)
    return rc if cov["ratio"] == 1.0 and not cov["constraint_violations"] else 1


def cmd_mutate(args: argparse.Namespace) -> int:
    records = read_scenarios(args.records) if args.scenarios else read_records(args.records)
    items = generate_mutants(records, n=args.n, seed=args.seed, operators=_csv(args.operators), stack=args.stack)
    counts: dict[str, int] = {}
    for s in items:
        counts[s.category] = counts.get(s.category, 0) + 1
    return _emit(items, args, {"count": len(items), "records": len(records), "by_operator": counts})


def cmd_validate(args: argparse.Namespace) -> int:
    schema = load_schema(args.schema)
    scenarios = read_scenarios(args.records)
    bad = []
    label_mismatch = []
    for sc in scenarios:
        errs = validate(sc.input, schema)
        if errs:
            bad.append({"id": sc.id, "errors": errs[:5]})
        if "valid" in sc.expected and sc.expected["valid"] != (not errs):
            label_mismatch.append(sc.id)
    summary = {"count": len(scenarios), "valid": len(scenarios) - len(bad), "invalid": len(bad),
               "label_mismatches": label_mismatch, "invalid_records": bad[: args.show]}
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"{summary['valid']}/{summary['count']} valid, {summary['invalid']} invalid"
              + (f", {len(label_mismatch)} label mismatch(es)" if label_mismatch else ""))
        for b in bad[: args.show]:
            print(f"  {b['id']}: {b['errors'][0]}")
    if args.expect_labels:
        return 1 if label_mismatch else 0
    return 1 if bad else 0


def _make_target(args: argparse.Namespace) -> CallableTarget | CommandTarget:
    if bool(args.target) == bool(args.command or args.cmd):
        raise ValueError("give exactly one of --target MODULE:FUNC or --command/--cmd")
    if args.target:
        return CallableTarget(args.target, sys_path=args.sys_path or [], timeout=args.timeout,
                              pass_scenario=args.pass_scenario, reject_exceptions=_csv(args.reject_exceptions) or [])
    argv = list(args.cmd or []) or split_command(args.command)
    argv = [sys.executable if a in ("{python}", "${python}") else a for a in argv]
    return CommandTarget(argv, timeout=args.timeout, cwd=args.cwd, pass_scenario=args.pass_scenario,
                         reject_codes=[int(x) for x in (_csv(args.reject_codes) or [])])


def cmd_run(args: argparse.Namespace) -> int:
    scenarios = read_scenarios(args.scenarios)
    if args.only:
        wanted = set(args.only)
        scenarios = [s for s in scenarios if s.id in wanted]
    if args.category:
        cats = set(_csv(args.category) or [])
        scenarios = [s for s in scenarios if s.category in cats]
    if args.limit is not None:
        if args.limit < 0:
            raise ValueError("--limit must be >= 0")
        scenarios = scenarios[: args.limit]
    target = _make_target(args)

    def progress(r: Any) -> None:
        if args.verbose and r.status != "ok":
            print(f"  {r.status:<8} {r.id}: {r.reason}", file=sys.stderr)

    report = run_scenarios(scenarios, target, oracle=args.oracle, minimize_failures=not args.no_minimize,
                           max_minimize_tests=args.max_minimize_tests, fail_fast=args.fail_fast, on_result=progress)
    for path, text in ((args.results, results_jsonl(report)), (args.report, render_markdown(report, args.scenarios)),
                       (args.trace, irontrace(report))):
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text, encoding="utf-8", newline="\n")
    if args.json:
        print(json.dumps(report.summary(), ensure_ascii=False, indent=2, default=str))
    else:
        if not args.report:
            print(render_markdown(report, args.scenarios, max_details=args.details))
        else:
            c = report.counts
            print(f"{len(report.results)} scenarios: ok {c['ok']}, fail {c['fail']}, mismatch {c['mismatch']}, "
                  f"timeout {c['timeout']}, error {c['error']} -> {args.report}")
    return 0 if report.passed else 1


def cmd_packs(args: argparse.Namespace) -> int:
    info = {"business_packs": list_packs(), "edge_categories": EDGE_CATEGORIES,
            "prompt": {"tasks": {k: t.template for k, t in TASKS.items()},
                       "personas": {k: v["style"] for k, v in PERSONAS.items()}, "variants": VARIANTS},
            "mutation_operators": {k: v[0] for k, v in OPERATORS.items()}, "oracles": list(ORACLES)}
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print("Business packs (scenario-generator business PACK):")
    for name, p in info["business_packs"].items():
        print(f"  {name:<10} {p['description']}")
        for a, d in p["anomalies"].items():
            print(f"      - {a:<26} {d}")
    print("\nSchema edge-case categories (from-schema --categories):")
    for k, d in EDGE_CATEGORIES.items():
        print(f"  {k:<20} {d}")
    print("\nPrompt variants (prompts --variants):")
    for k, d in VARIANTS.items():
        print(f"  {k:<15} {d}")
    print("Personas: " + ", ".join(PERSONAS))
    print("Tasks:    " + ", ".join(TASKS))
    print("\nMutation operators (mutate --operators):")
    for k, d in info["mutation_operators"].items():
        print(f"  {k:<10} {d}")
    print("\nRunner oracles: " + ", ".join(ORACLES))
    return 0


# ------------------------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="irontools-scenario-generator",
                                 description="Generate realistic, labelled edge cases and run them against a target.")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("from-schema", help="valid records + targeted edge cases from a JSON Schema")
    p.add_argument("schema")
    p.add_argument("--valid", type=int, default=5, help="number of valid baseline records (default 5)")
    p.add_argument("--no-edge", action="store_true", help="only valid records")
    p.add_argument("--categories", help=f"comma list of edge categories ({', '.join(EDGE_CATEGORIES)})")
    p.add_argument("--fields", help="comma list of field names / dotted paths to target")
    _add_output(p)
    p.set_defaults(func=cmd_from_schema)

    p = sub.add_parser("business", help="business scenario pack with labelled anomalies")
    p.add_argument("pack", help=f"one of: {', '.join(PACKS)}")
    p.add_argument("--n", type=int, default=20, help="number of cases (default 20)")
    p.add_argument("--anomalies", help="comma list of anomaly labels (default: all for the pack)")
    p.add_argument("--rate", type=float, default=0.5, help="share of anomalous cases (default 0.5)")
    _add_output(p)
    p.set_defaults(func=cmd_business)

    p = sub.add_parser("prompts", help="persona-based agent prompt scenarios with expected behaviours")
    p.add_argument("--tasks", help=f"comma list ({', '.join(TASKS)})")
    p.add_argument("--tasks-file", help="JSON file with custom tasks [{name, template, slots, vague, translations}]")
    p.add_argument("--personas", help=f"comma list ({', '.join(PERSONAS)})")
    p.add_argument("--variants", help=f"comma list ({', '.join(VARIANTS)})")
    p.add_argument("--per-combo", type=int, default=1, help="scenarios per task×variant×persona (default 1)")
    _add_output(p)
    p.set_defaults(func=cmd_prompts)

    p = sub.add_parser("pairwise", help="pairwise / t-wise covering array from a parameter file")
    p.add_argument("params", help='JSON: {"parameters": {name: [values]}, "constraints": [...], "include": [...]}')
    p.add_argument("--strength", "-t", type=int, default=2, help="interaction strength t (default 2)")
    p.add_argument("--rows", action="store_true", help="emit plain rows instead of scenario records")
    _add_output(p)
    p.set_defaults(func=cmd_pairwise)

    p = sub.add_parser("mutate", help="mutation fuzzing of example records")
    p.add_argument("records", help="JSONL / JSON / CSV of example records (or scenarios with --scenarios)")
    p.add_argument("--n", type=int, default=20, help="mutants per record (default 20)")
    p.add_argument("--operators", help=f"comma list ({', '.join(OPERATORS)})")
    p.add_argument("--stack", type=int, default=1, help="mutations applied per mutant (default 1)")
    p.add_argument("--scenarios", action="store_true", help="input file holds scenarios: mutate their 'input'")
    _add_output(p)
    p.set_defaults(func=cmd_mutate)

    p = sub.add_parser("validate", help="validate records/scenario inputs against a schema")
    p.add_argument("schema")
    p.add_argument("records")
    p.add_argument("--expect-labels", action="store_true", help="exit 1 only if expected.valid labels disagree")
    p.add_argument("--show", type=int, default=10, help="invalid records to show (default 10)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("run", help="run scenarios against a callable or command; report and minimize failures")
    p.add_argument("scenarios", help="scenario file (JSONL/JSON/CSV)")
    p.add_argument("--target", help="Python callable: module:function or path/to/file.py:function")
    p.add_argument("--sys-path", action="append", help="extra import path for --target (repeatable)")
    p.add_argument("--command", help="command reading JSON on stdin (shlex-split; {python} = this interpreter)")
    p.add_argument("--cmd", action="append", help="command argv, one element per flag (alternative to --command)")
    p.add_argument("--cwd", help="working directory for --command")
    p.add_argument("--oracle", choices=ORACLES, default="auto", help="how to judge results (default auto)")
    p.add_argument("--timeout", type=float, default=5.0, help="per-scenario timeout in seconds (default 5)")
    p.add_argument("--reject-exceptions", default="ValueError", help="exceptions that mean 'rejected' (default ValueError)")
    p.add_argument("--reject-codes", default="1", help="exit codes that mean 'rejected' for commands (default 1)")
    p.add_argument("--pass-scenario", action="store_true", help="pass the whole scenario instead of its input")
    p.add_argument("--no-minimize", action="store_true", help="skip delta-debugging minimization of crashes")
    p.add_argument("--max-minimize-tests", type=int, default=300)
    p.add_argument("--only", action="append", help="run only this scenario id (repeatable)")
    p.add_argument("--category", help="comma list of categories to run")
    p.add_argument("--limit", type=int, help="run at most N scenarios")
    p.add_argument("--fail-fast", action="store_true")
    p.add_argument("--results", help="write per-scenario results JSONL")
    p.add_argument("--report", help="write the markdown report here (otherwise printed)")
    p.add_argument("--trace", help="write an IronTrace JSONL of the run")
    p.add_argument("--details", type=int, default=30, help="failure details in the printed report (default 30)")
    p.add_argument("--json", action="store_true", help="print the summary as JSON")
    p.add_argument("--verbose", "-v", action="store_true", help="print failures as they happen (stderr)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("packs", help="list packs, anomalies, edge categories, prompt variants, operators")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_packs)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return USAGE_ERROR
    try:
        return args.func(args)
    except (SchemaError, PairwiseError, KeyError, ValueError, OSError, ImportError, TypeError,
            json.JSONDecodeError) as exc:
        msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        print(f"error: {msg}", file=sys.stderr)
        return USAGE_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
