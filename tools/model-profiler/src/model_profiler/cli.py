"""Command-line interface: ``irontools-model-profiler`` / ``python -m model_profiler``."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .metrics import ALL, CostModel, aggregate, categories_of, compare_models, models_of
from .providers import ProviderError, list_models, load_mock_profiles
from .report import render_html, render_json, render_markdown
from .routing import Weights, build_routing_table
from .runner import RunConfig, Runner
from .store import ItemResult, load_meta, load_results
from .suites import GENERATORS, builtin_suite, builtin_suites, load_jsonl, save_jsonl


def _split_multi(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        out.extend(x.strip() for x in v.split(",") if x.strip())
    return out


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


# --------------------------------------------------------------------------- commands


def cmd_models(args: argparse.Namespace) -> int:
    profiles = load_mock_profiles(args.mock_profiles) if args.mock_profiles else None
    try:
        names = list_models(args.provider, args.base_url, timeout=args.timeout, api_key=_api_key(args),
                            mock_profiles=profiles)
    except ProviderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json({"provider": args.provider, "models": names})
    else:
        if not names:
            print(f"no models reported by {args.provider}")
        for n in names:
            print(n)
    return 0


def cmd_suites(args: argparse.Namespace) -> int:
    names = _split_multi(args.suite) or list(GENERATORS)
    suites = builtin_suites(names, seed=args.seed) if not args.custom else []
    for path in args.custom or []:
        suites.append(load_jsonl(path))
    if args.export:
        n = save_jsonl((item for s in suites for item in s.items), args.export)
        print(f"wrote {n} items to {args.export}")
        return 0
    if args.show:
        suite = next((s for s in suites if s.name == args.show), None) or builtin_suite(args.show, args.seed)
        if args.json:
            _print_json([i.to_dict() for i in suite.items])
            return 0
        print(f"{suite.name}: {suite.description} ({len(suite)} items)\n")
        for item in suite.items:
            first = item.prompt.splitlines()[0]
            print(f"  {item.id:<28} [{item.scorer.get('type')}] {first[:90]}")
        return 0
    rows = [{"name": s.name, "category": s.category, "items": len(s), "description": s.description} for s in suites]
    if args.json:
        _print_json(rows)
    else:
        print(f"{'suite':<16}{'items':>6}  description")
        for r in rows:
            print(f"{r['name']:<16}{r['items']:>6}  {r['description']}")
    return 0


def _api_key(args: argparse.Namespace) -> str | None:
    return getattr(args, "api_key", None) or os.environ.get("IRONTOOLS_API_KEY")


def _summary_rows(results: list[ItemResult]) -> tuple[list[str], list[str], dict[tuple[str, str], Any]]:
    metrics = aggregate(results, n_resamples=500)
    return models_of(metrics), categories_of(metrics), metrics


def cmd_run(args: argparse.Namespace) -> int:
    models = _split_multi(args.model)
    if not models:
        print("error: at least one --model is required", file=sys.stderr)
        return 2
    profiles: dict[str, Any] = {}
    if args.mock_profiles:
        profiles = {k: v.to_dict() for k, v in load_mock_profiles(args.mock_profiles).items()}
    cfg = RunConfig(models=models, suites=_split_multi(args.suite), custom=args.custom or [], limit=args.limit,
                    concurrency=args.concurrency, retries=args.retries, retry_backoff=args.backoff,
                    timeout=args.timeout, warmup=args.warmup, seed=args.seed, allow_exec=not args.no_exec,
                    exec_timeout=args.exec_timeout, max_tokens=args.max_tokens, out=args.out, run_id=args.run_id,
                    resume=args.resume, max_calls=args.max_calls, mock_profiles=profiles,
                    ollama_url=args.ollama_url, openai_url=args.openai_url,
                    anthropic_url=args.anthropic_url, gemini_url=args.gemini_url, api_key=_api_key(args))
    try:
        runner = Runner(cfg, progress=None if (args.quiet or args.json) else _progress)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        plan = runner.plan()
        if args.json:
            _print_json(plan)
        else:
            print(f"dry run: {plan['calls']} calls = {len(plan['models'])} model(s) x {plan['items']} item(s)")
            for cat, n in sorted(plan["per_category"].items()):
                print(f"  {cat:<16}{n:>4} items")
        return 0
    try:
        summary = runner.run()
    except FileExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted; resume with --resume and the same --out", file=sys.stderr)
        return 130
    if not (args.quiet or args.json):
        print()
    models_, cats, metrics = _summary_rows(summary.results)
    if args.json:
        _print_json({"run_id": summary.run_id, "run_dir": str(summary.run_dir), "status": summary.status,
                     "new_results": summary.new_results, "skipped": summary.skipped,
                     "warmup_errors": summary.warmup_errors,
                     "accuracy": {f"{m}|{c}": round(x.accuracy, 4) for (m, c), x in metrics.items()}})
        return 0
    print(f"run {summary.run_id} -> {summary.run_dir}  [{summary.status}; {summary.new_results} new, "
          f"{summary.skipped} resumed, {summary.elapsed_s:.1f}s]")
    for m, err in summary.warmup_errors.items():
        print(f"  warning: warmup failed for {m}: {err}")
    width = max([len(m) for m in models_] + [8])
    print(f"\n{'model':<{width}}  " + "  ".join(f"{c[:11]:>11}" for c in cats) + f"  {'overall':>8}  {'p50':>8}")
    for m in models_:
        cells = "  ".join(f"{metrics[(m, c)].accuracy:>11.0%}" if (m, c) in metrics else f"{'-':>11}" for c in cats)
        o = metrics[(m, ALL)]
        print(f"{m:<{width}}  {cells}  {o.accuracy:>8.0%}  {o.latency_p50_ms:>6.0f}ms")
    print(f"\nnext: python -m model_profiler report {summary.run_dir} --format html --out report.html")
    return 0


def _progress(res: ItemResult, done: int, total: int) -> None:
    mark = "." if res.passed else ("E" if not res.ok else "x")
    sys.stdout.write(mark)
    if done % 60 == 0 or done == total:
        sys.stdout.write(f" {done}/{total}\n")
    sys.stdout.flush()


def _load_run(run_dir: str, cost_file: str | None) -> tuple[list[ItemResult], dict[str, Any], Any]:
    results = load_results(run_dir)
    meta = load_meta(run_dir)
    cost = CostModel.load(cost_file) if cost_file else None
    return results, meta, aggregate(results, cost_model=cost, seed=meta.get("config", {}).get("seed", 0))


def cmd_report(args: argparse.Namespace) -> int:
    try:
        results, meta, metrics = _load_run(args.run_dir, args.cost)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    routing = build_routing_table(metrics, weights=Weights.parse(args.weights), min_accuracy=args.min_accuracy,
                                  results=results)
    if args.format == "html":
        text = render_html(metrics, results, meta=meta, routing=routing)
    elif args.format == "json":
        text = render_json(metrics, meta=meta, routing=routing)
    else:
        text = render_markdown(metrics, results, meta=meta, routing=routing)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text, encoding="utf-8")
        print(f"wrote {args.format} report to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_route(args: argparse.Namespace) -> int:
    try:
        results, meta, metrics = _load_run(args.run_dir, args.cost)
        weights = Weights.parse(args.weights)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    table = build_routing_table(metrics, weights=weights, min_accuracy=args.min_accuracy, results=results,
                                seed=meta.get("config", {}).get("seed", 0))
    if args.out:
        table.save_json(args.out)
    if args.python:
        table.save_python(args.python)
    if args.category:
        model = table.route(args.category)
        if args.json:
            _print_json({"category": args.category, "model": model})
        else:
            print(model or "")
        return 0 if model else 1
    if args.json:
        print(table.to_json())
        return 0
    print(f"default: {table.default}")
    for c, r in sorted(table.routes.items()):
        sig = "" if r.significant is None else ("  (significant)" if r.significant else "  (not significant)")
        print(f"  {c:<16} -> {r.model:<24} acc {r.accuracy:>5.0%}  p50 {r.latency_p50_ms:>7.0f}ms{sig}")
    for path in (args.out, args.python):
        if path:
            print(f"wrote {path}")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    try:
        results = load_results(args.run_dir)
        cmp = compare_models(results, args.model_a, args.model_b, category=args.category, metric=args.metric,
                             seed=args.seed)
    except (FileNotFoundError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json({c: {**r.to_dict(), "verdict": r.verdict(args.model_a, args.model_b)} for c, r in cmp.items()})
        return 0
    print(f"A = {args.model_a}\nB = {args.model_b}\n")
    print(f"{'category':<16}{'n':>4}{'A':>7}{'B':>7}{'A-B':>8}  {'95% CI':<17}{'W/L/T':<10}{'p(sign)':>8}  verdict")
    for c, r in cmp.items():
        label = "overall" if c == ALL else c
        print(f"{label:<16}{r.n:>4}{r.mean_a:>7.0%}{r.mean_b:>7.0%}{r.diff:>+8.2f}  "
              f"[{r.ci_low:+.2f}, {r.ci_high:+.2f}]  {f'{r.wins_a}/{r.wins_b}/{r.ties}':<10}{r.p_sign:>8.3f}  "
              f"{r.verdict('A', 'B')}")
    return 0


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-model-profiler",
                                description="Find the best local model per task category, with statistics.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    m = sub.add_parser("models", help="list models available from a provider")
    m.add_argument("--provider", default="mock", choices=["ollama", "openai", "anthropic", "gemini", "mock"])
    m.add_argument("--base-url", help="server URL (or $OLLAMA_HOST / $OPENAI_BASE_URL / $ANTHROPIC_BASE_URL / $GEMINI_BASE_URL)")
    m.add_argument("--timeout", type=float, default=10.0)
    m.add_argument("--api-key", help="API key override (otherwise uses provider env var or $IRONTOOLS_API_KEY)")
    m.add_argument("--mock-profiles", help="JSON file with extra mock model profiles")
    m.add_argument("--json", action="store_true")
    m.set_defaults(func=cmd_models)

    s = sub.add_parser("suites", help="list, show or export benchmark suites")
    s.add_argument("--suite", action="append", help="suite name(s), comma separated (default: all built-ins)")
    s.add_argument("--custom", action="append", help="custom suite JSONL file(s) to load/validate")
    s.add_argument("--show", help="print the items of one suite")
    s.add_argument("--export", help="write the selected suites to a JSONL file")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_suites)

    r = sub.add_parser("run", help="run benchmarks against one or more models")
    r.add_argument("--model", "-m", action="append", help="model spec provider:model or provider://model[@url]; repeatable")
    r.add_argument("--suite", "-s", action="append", help="built-in suite name(s); default all")
    r.add_argument("--custom", action="append", help="custom suite JSONL file(s)")
    r.add_argument("--limit", type=int, help="max items per suite")
    r.add_argument("--concurrency", type=int, default=4)
    r.add_argument("--retries", type=int, default=2)
    r.add_argument("--backoff", type=float, default=0.5, help="base retry backoff in seconds (doubles)")
    r.add_argument("--timeout", type=float, default=120.0, help="per-call timeout in seconds")
    r.add_argument("--warmup", type=int, default=1, help="untimed warmup calls per model")
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--max-tokens", type=int, default=1024)
    r.add_argument("--exec-timeout", type=float, default=10.0, help="timeout for code-exec scoring")
    r.add_argument("--no-exec", action="store_true", help="never execute generated code (code items score 0)")
    r.add_argument("--out", help="run directory (default runs/<run-id>)")
    r.add_argument("--run-id")
    r.add_argument("--resume", action="store_true", help="continue an interrupted run in --out")
    r.add_argument("--max-calls", type=int, help="stop after this many new evaluations")
    r.add_argument("--mock-profiles", help="JSON file with mock model profiles")
    r.add_argument("--ollama-url")
    r.add_argument("--openai-url")
    r.add_argument("--anthropic-url")
    r.add_argument("--gemini-url")
    r.add_argument("--api-key")
    r.add_argument("--dry-run", action="store_true", help="show what would run without calling models")
    r.add_argument("--quiet", "-q", action="store_true")
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=cmd_run)

    rp = sub.add_parser("report", help="render a Markdown/HTML/JSON report for a run")
    rp.add_argument("run_dir")
    rp.add_argument("--format", choices=["md", "html", "json"], default="md")
    rp.add_argument("--out")
    rp.add_argument("--cost", help="cost model JSON")
    rp.add_argument("--weights", help="routing weights, e.g. quality=1,latency=0.2,cost=0")
    rp.add_argument("--min-accuracy", type=float, default=0.0)
    rp.set_defaults(func=cmd_report)

    rt = sub.add_parser("route", help="build a routing table (best model per category)")
    rt.add_argument("run_dir")
    rt.add_argument("--weights", help="e.g. quality=1,latency=0.2,cost=0")
    rt.add_argument("--min-accuracy", type=float, default=0.0)
    rt.add_argument("--cost", help="cost model JSON")
    rt.add_argument("--out", help="write routing table JSON")
    rt.add_argument("--python", help="write a standalone Python module exposing route(category)")
    rt.add_argument("--category", help="print only the model routed for this category")
    rt.add_argument("--json", action="store_true")
    rt.set_defaults(func=cmd_route)

    c = sub.add_parser("compare", help="paired significance test between two models")
    c.add_argument("run_dir")
    c.add_argument("model_a")
    c.add_argument("model_b")
    c.add_argument("--category")
    c.add_argument("--metric", choices=["passed", "score"], default="passed")
    c.add_argument("--seed", type=int, default=0)
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_compare)
    return p


def _utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):  # pragma: no cover - non-standard streams
            pass


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
