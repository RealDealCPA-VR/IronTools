"""Command line interface: ``irontools-objective-verifier`` / ``python -m objective_verifier``."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .compare import CompareError
from .crosscheck import cross_check
from .engine import PARTIAL, verify
from .jsonpath import JsonPathError
from .nl import StubJudge, compile_objective
from .report import (
    FORMATS,
    explain_objective,
    render,
    render_compile,
    render_crosscheck_format,
    render_junit,
)
from .spec import SpecError, load_objective

USAGE_ERROR = 4


def _write_or_print(text: str, out: str | None) -> None:
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    else:
        print(text)


def _judge(args: argparse.Namespace) -> StubJudge | None:
    path = getattr(args, "judge_answers", None)
    if not path:
        return None
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SpecError(f"judge answers file {path!r} must contain a JSON object")
    parsed: dict[str, tuple[bool | None, float]] = {}
    for k, v in data.items():
        if isinstance(v, list):
            if len(v) != 2:
                raise SpecError(f"judge answer for {k!r} must be [passed, confidence]")
            passed = None if v[0] is None else bool(v[0])
            parsed[k] = (passed, float(v[1]))
        else:
            parsed[k] = (None if v is None else bool(v), 0.7)
    return StubJudge(parsed)


def _text_arg(args: argparse.Namespace) -> str | None:
    if getattr(args, "file", None):
        return Path(args.file).read_text(encoding="utf-8")
    return getattr(args, "text", None)


def cmd_verify(args: argparse.Namespace) -> int:
    if args.text and args.spec:
        raise SpecError("verify takes either a SPEC file or --text, not both")
    if args.text:
        compiled = compile_objective(args.text, db=args.db, trace=args.trace, root=args.root, use_judge=args.use_judge)
        obj: Any = compiled.objective
        fmt_eff = "json" if args.json else args.format
        if compiled.unparsed and fmt_eff not in ("json", "sarif", "junit"):
            print("note: unparsed clauses were not verified: " + "; ".join(compiled.unparsed), file=sys.stderr)
    elif args.spec:
        obj = load_objective(args.spec, root=args.root)
        if args.trace:
            obj.vars.setdefault("trace", args.trace)
        if args.db:
            obj.vars.setdefault("db", args.db)
    else:
        raise SpecError("verify needs a SPEC file or --text")
    result = verify(obj, allow_python=args.allow_python, judge=_judge(args), timeout=args.timeout)
    fmt = "json" if args.json else args.format
    _write_or_print(render(result, fmt), args.out)
    if args.junit:
        Path(args.junit).parent.mkdir(parents=True, exist_ok=True)
        Path(args.junit).write_text(render_junit(result), encoding="utf-8")
    if args.out and not args.json:
        print(f"{result.verdict} (confidence {result.confidence:.2f}) -> {args.out}")
    if args.accept_partial and result.verdict == PARTIAL:
        return 0
    return result.exit_code


def cmd_compile(args: argparse.Namespace) -> int:
    text = _text_arg(args)
    if not text:
        raise SpecError("compile needs TEXT or --file")
    res = compile_objective(text, title=args.title, db=args.db, trace=args.trace, root=args.root,
                            use_judge=args.use_judge)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(res.objective.to_json() + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(render_compile(res))
        if args.out:
            print(f"\nwrote spec to {args.out}")
        else:
            print("\n" + res.objective.to_json())
    return 1 if (args.strict and res.unparsed) else 0


def cmd_explain(args: argparse.Namespace) -> int:
    if args.text and args.spec:
        raise SpecError("explain takes either a SPEC file or --text, not both")
    if args.text:
        res = compile_objective(args.text, db=args.db, trace=args.trace, root=args.root)
        obj = res.objective
        extra = ("\n\nUnparsed (would not be verified):\n" + "\n".join(f"  - {u}" for u in res.unparsed)) if res.unparsed else ""
    elif args.spec:
        obj = load_objective(args.spec, root=args.root)
        extra = ""
    else:
        raise SpecError("explain needs a SPEC file or --text")
    from .checks import validate_objective

    validate_objective(obj)
    if args.json:
        print(obj.to_json())
    else:
        print(explain_objective(obj) + extra)
    return 0


def cmd_check_trace(args: argparse.Namespace) -> int:
    objective: Any = None
    if args.spec:
        objective = load_objective(args.spec, root=args.root)
        if args.trace:
            objective.vars.setdefault("trace", args.trace)
    elif args.objective:
        objective = args.objective
    if not args.trace and not args.claim:
        raise SpecError("check-trace needs a TRACE file and/or --claim")
    res = cross_check(claim_text=args.claim, trace=args.trace, objective=objective, root=args.root,
                      allow_python=args.allow_python, judge=_judge(args))
    fmt = "json" if args.json else args.format
    _write_or_print(render_crosscheck_format(res, fmt, trace_uri=args.trace), args.out)
    if res.discrepancy:
        return 1
    return 3 if res.status == "unverifiable" else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-objective-verifier",
                                description="Decide whether an objective was achieved, from evidence rather than claims.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--root", help="directory that relative paths and commands resolve against")
        sp.add_argument("--db", help="default SQLite database for table clauses (sets vars.db)")
        sp.add_argument("--trace", help="IronTrace file for trace clauses (sets vars.trace)")

    s = sub.add_parser("verify", help="run the checks and print a verdict")
    s.add_argument("spec", nargs="?", help="objective spec (JSON)")
    s.add_argument("--text", help="natural-language objective instead of a spec")
    common(s)
    s.add_argument("--format", choices=list(FORMATS), default="md")
    s.add_argument("--json", action="store_true", help="shorthand for --format json")
    s.add_argument("--out", help="write the report here")
    s.add_argument("--junit", help="also write JUnit XML here")
    s.add_argument("--allow-python", action="store_true", help="enable python predicate checks")
    s.add_argument("--use-judge", action="store_true", help="turn unparsed NL clauses into judge checks")
    s.add_argument("--judge-answers", help="JSON {regex: [passed, confidence]} for the offline stub judge")
    s.add_argument("--accept-partial", action="store_true", help="exit 0 on PARTIAL")
    s.add_argument("--timeout", type=float, default=60.0, help="default command timeout (s)")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("compile", help="compile natural language into a spec")
    s.add_argument("text", nargs="?")
    s.add_argument("--file", help="read the objective text from a file")
    s.add_argument("--title")
    common(s)
    s.add_argument("--out", help="write the spec JSON here")
    s.add_argument("--use-judge", action="store_true")
    s.add_argument("--strict", action="store_true", help="exit 1 if any clause is unparsed")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_compile)

    s = sub.add_parser("explain", help="show what would be checked, without running anything")
    s.add_argument("spec", nargs="?")
    s.add_argument("--text")
    common(s)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_explain)

    s = sub.add_parser("check-trace", help="cross-check an agent's claims against evidence")
    s.add_argument("trace", nargs="?", help="IronTrace JSONL of the agent run")
    s.add_argument("--claim", help="claim text (e.g. the agent's final message)")
    s.add_argument("--spec", help="objective spec to verify")
    s.add_argument("--objective", help="objective in natural language")
    s.add_argument("--root")
    s.add_argument("--out")
    s.add_argument("--format", choices=list(FORMATS), default="md")
    s.add_argument("--allow-python", action="store_true")
    s.add_argument("--judge-answers")
    s.add_argument("--json", action="store_true", help="shorthand for --format json")
    s.set_defaults(func=cmd_check_trace)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (SpecError, CompareError, JsonPathError, OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return USAGE_ERROR
