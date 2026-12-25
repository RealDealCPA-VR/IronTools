"""Command-line interface: analyze, distill, report, verify."""
from __future__ import annotations

import argparse
import json
import keyword
import re
import sys
from pathlib import Path

from . import __version__, distill
from .codegen import render_module
from .evaluate import NORMALIZERS
from .planner import Plan, Settings, analyze
from .report import render_markdown, render_text
from .synthesizers import SYNTHESIZERS
from .trace import TraceError, expand
from .verify import module_command, verify


def _stdout_utf8() -> bool:
    enc = getattr(sys.stdout, "encoding", None) or ""
    return enc.lower().replace("_", "-") in ("utf-8", "utf8")


def _dump_json(obj: object) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=not _stdout_utf8())


def _settings(args: argparse.Namespace) -> Settings:
    only = None
    if getattr(args, "only", None):
        only = [s.strip() for s in args.only.split(",") if s.strip()]
        bad = [s for s in only if s not in SYNTHESIZERS]
        if bad:
            raise ValueError(f"unknown synthesizer(s): {', '.join(bad)} (known: {', '.join(SYNTHESIZERS)})")
    return Settings(threshold=args.threshold, min_confidence=args.min_confidence, min_examples=args.min_examples,
                    normalize=args.normalize, synthesizers=only)


def _check_paths(paths: list[str]) -> None:
    missing = [p for p in paths if not Path(p).exists()]
    if missing:
        raise FileNotFoundError(f"no such file or directory: {', '.join(missing)}")
    if not expand(paths):
        raise ValueError("no .jsonl traces found")


def _check_module_name(name: str) -> None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or keyword.iskeyword(name):
        raise ValueError(f"invalid Python module name: {name!r}")


def cmd_analyze(args: argparse.Namespace) -> int:
    _check_paths(args.traces)
    plan = analyze(args.traces, _settings(args), args.prices)
    if args.json:
        print(_dump_json(plan.to_dict()))
    else:
        print(render_text(plan))
    return 0


def cmd_distill(args: argparse.Namespace) -> int:
    _check_paths(args.traces)
    _check_module_name(args.module_name)
    out = Path(args.out)
    names = [out / f"{args.module_name}.py", out / "report.md", out / "plan.json"]
    if args.dry_run:
        plan = analyze(args.traces, _settings(args), args.prices)
        info = {"dry_run": True, "would_write": [str(p) for p in names], "replaced": len(plan.replaced),
                "kept": len(plan.kept)}
        print(_dump_json(info) if args.json else
              "dry run; would write:\n" + "\n".join(f"  {p}" for p in names)
              + f"\n{len(plan.replaced)} call-site(s) replaced, {len(plan.kept)} kept")
        return 0
    plan, written = distill(args.traces, out, _settings(args), args.prices, args.module_name)
    t = plan.totals()
    if args.json:
        print(_dump_json({"written": [str(p) for p in written], "replaced": len(plan.replaced),
                          "kept": len(plan.kept), "totals": t.to_dict()}))
    else:
        print(render_text(plan))
        print()
        for p in written:
            print(f"wrote {p}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    plan = Plan.load(args.plan)
    if args.module:
        mod_path = Path(args.module)
        mod_path.parent.mkdir(parents=True, exist_ok=True)
        mod_path.write_text(render_module(plan, mod_path.stem), encoding="utf-8", newline="\n")
    if args.json:
        text = _dump_json({"call_sites": len(plan.sites), "replaced": [s.name for s in plan.replaced],
                           "kept": {s.name: s.reason for s in plan.kept}, "totals": plan.totals().to_dict()})
    else:
        text = render_markdown(plan) if args.format == "markdown" else render_text(plan)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + ("" if text.endswith("\n") else "\n"), encoding="utf-8", newline="\n")
        print(f"wrote {args.out}")
    else:
        print(text)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    _check_paths(args.traces)
    if not args.plan and not args.module:
        raise ValueError("verify needs --plan PLAN or --module FILE")
    if not (0.0 <= args.threshold <= 1.0):
        raise ValueError(f"threshold must be between 0.0 and 1.0 (got {args.threshold})")
    if args.timeout <= 0:
        raise ValueError(f"timeout must be > 0 (got {args.timeout})")
    plan = Plan.load(args.plan) if args.plan else None
    if args.module and not Path(args.module).is_file():
        raise FileNotFoundError(f"no such module: {args.module}")
    if args.dry_run:
        if args.module:
            cmd = module_command(args.module)
            shown = [c if "\n" not in c else "<harness>" for c in cmd]
            print(_dump_json({"dry_run": True, "backend": "module", "command": shown, "timeout": args.timeout})
                  if args.json else "dry run; would execute (no shell, temp cwd, timeout "
                  f"{args.timeout:g}s): " + " ".join(shown))
        else:
            files = [str(p) for p in expand(args.traces)]
            print(_dump_json({"dry_run": True, "backend": "plan", "plan": str(args.plan), "traces": files})
                  if args.json else f"dry run; would verify {len(files)} trace(s) in-process against {args.plan}")
        return 0
    report = verify(args.traces, plan=plan, module=args.module, threshold=args.threshold,
                    normalize=args.normalize, timeout=args.timeout)
    print(_dump_json(report.to_dict()) if args.json else report.render())
    return 0 if report.ok else 1


def _tuning(p: argparse.ArgumentParser) -> None:
    p.add_argument("--threshold", type=float, default=1.0, help="accuracy needed to replace a call (default 1.0)")
    p.add_argument("--min-confidence", type=float, default=0.5, help="confidence needed (default 0.5)")
    p.add_argument("--min-examples", type=int, default=2, help="examples needed per call-site (default 2)")
    p.add_argument("--normalize", choices=NORMALIZERS, default="strip", help="response comparison (default strip)")
    p.add_argument("--prices", help="price table JSON: {model: {input, output}} in USD per 1M tokens")
    p.add_argument("--only", help="comma-separated synthesizers to use (default: all)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="irontools-workflow-distiller",
                                 description="Replace deterministic LLM calls in agent workflows with verified code.")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("analyze", help="find call-sites and replacement candidates")
    p.add_argument("traces", nargs="+", help="IronTrace .jsonl files or directories")
    _tuning(p)
    p.add_argument("--json", action="store_true", help="print the full plan as JSON")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("distill", help="write the distilled module, report.md and plan.json")
    p.add_argument("traces", nargs="+")
    p.add_argument("-o", "--out", default="distilled", help="output directory (default ./distilled)")
    p.add_argument("--module-name", default="distilled_workflow", help="generated module name")
    p.add_argument("--dry-run", action="store_true", help="analyse and list files without writing")
    _tuning(p)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_distill)

    p = sub.add_parser("report", help="render a plan.json as markdown or text")
    p.add_argument("plan")
    p.add_argument("--format", choices=["markdown", "text"], default="markdown")
    p.add_argument("-o", "--out", help="write to a file instead of stdout")
    p.add_argument("--module", help="also (re)generate the distilled module at this path")
    p.add_argument("--json", action="store_true", help="summary as JSON")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("verify", help="measure agreement on held-out traces")
    p.add_argument("traces", nargs="+")
    p.add_argument("--plan", help="plan.json (evaluated in-process)")
    p.add_argument("--module", help="generated module (run in a subprocess)")
    p.add_argument("--threshold", type=float, default=1.0, help="agreement needed to pass (default 1.0)")
    p.add_argument("--normalize", choices=NORMALIZERS, default=None)
    p.add_argument("--timeout", type=float, default=60.0, help="subprocess timeout in seconds")
    p.add_argument("--dry-run", action="store_true", help="show the module command without running it")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify)
    return ap


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (TraceError, ValueError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
