"""Command line interface: ``irontools-skill-compiler`` / ``python -m skill_compiler``."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .codegen import read_program
from .compiler import CompileOptions, compile_traces
from .gate import run_tests
from .library import Library, diff_programs
from .program import LoopSpec, Program
from .values import describe


class CLIError(Exception):
    pass


def _json(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _program_lines(p: Program) -> list[str]:
    lines = []
    for i, s in enumerate(p.steps, start=1):
        opt = f"  [optional if {describe(s.condition)}]" if s.optional else ""
        if isinstance(s, LoopSpec):
            lines.append(f"  {i}. for item in {describe(s.over)}:{opt}  (iterations seen: {s.iterations})")
            for b in s.body:
                lines.append(f"       {b.var} = {b.tool}({', '.join(f'{k}={describe(v)}' for k, v in b.args.items())})")
        else:
            lines.append(f"  {i}. {s.var} = {s.tool}({', '.join(f'{k}={describe(v)}' for k, v in s.args.items())}){opt}")
    lines.append(f"  return {describe(p.returns)}")
    return lines


def cmd_compile(args: argparse.Namespace) -> int:
    opts = CompileOptions(name=args.name, description=args.description, include_llm=not args.no_llm,
                          min_traces=args.min_traces, min_consistency=args.min_consistency,
                          detect_loops=not args.no_loops)
    res = compile_traces(args.traces, opts)
    pkg = None
    if res.program is not None and (res.ok or args.force):
        pkg = res.write(args.output)
    publish = None
    if args.publish and pkg is not None and res.ok:
        publish = Library(args.publish).publish(pkg, timeout=args.timeout)
    if args.json:
        d = res.to_dict()
        d["package"] = str(pkg) if pkg else None
        d["publish"] = publish.to_dict() if publish else None
        _json(d)
    else:
        for label in res.accepted:
            print(f"accepted  {label}")
        for label, reasons in res.rejected.items():
            print(f"rejected  {label}: {'; '.join(reasons)}")
        if res.alignment:
            print("alignment (x = present in trace):")
            for row in res.alignment:
                print(f"  {row}")
        if res.program is not None:
            p = res.program
            print(f"skill {p.name}: {len(p.parameters)} parameter(s) "
                  f"[{', '.join(x.name + ('' if x.required else '?') for x in p.parameters)}]")
            print("\n".join(_program_lines(p)))
            q = res.quality
            print(f"quality {q.get('score')} ({q.get('grade')}): coverage {q.get('coverage')}, "
                  f"generality {q.get('generality')}, consistency {q.get('consistency')}")
            for c in res.checks:
                print(f"self-check {c.trace}: {'ok' if c.ok else 'FAIL - ' + str(c.error)}")
            for w in p.warnings:
                print(f"warning: {w}")
        for r in res.reasons:
            print(f"REJECTED: {r}")
        if pkg:
            print(f"wrote {pkg}")
        if publish:
            print(f"publish: {publish.status} {publish.version or ''} {publish.reason or ''}".rstrip())
    if not res.ok:
        return 1
    if publish is not None and publish.status == "rejected":
        return 1
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    res = run_tests(args.package, timeout=args.timeout, dry_run=args.dry_run)
    if args.json:
        d = res.to_dict()
        if args.verbose:
            d["output"] = res.output
        _json(d)
    else:
        if args.verbose or (not res.ok and not res.dry_run):
            print(res.output.rstrip())
        print(res.summary())
    return 0 if (res.ok or res.dry_run) else 1


def cmd_publish(args: argparse.Namespace) -> int:
    res = Library(args.library).publish(args.package, force=args.force, timeout=args.timeout)
    if args.json:
        _json(res.to_dict())
    else:
        if res.status == "published":
            print(f"published {res.name} {res.version}" + (f" ({res.bump} bump from {res.previous})" if res.previous else ""))
            for c in res.changes:
                print(f"  - {c}")
        elif res.status == "unchanged":
            print(f"unchanged: {res.name} {res.version} ({res.reason})")
        else:
            print(f"REJECTED {res.name}: {res.reason}")
            if res.gate is not None and res.gate.output:
                print(res.gate.output.rstrip()[-2000:])
    return 1 if res.status == "rejected" else 0


def cmd_list(args: argparse.Namespace) -> int:
    entries = Library(args.library).entries()
    if args.json:
        _json(entries)
        return 0
    if not entries:
        print("library is empty")
        return 0
    print(f"{'name':<40} {'latest':<9} {'quality':>7}  versions")
    for e in entries:
        print(f"{e['name']:<40} {e['latest']:<9} {str(e['quality']):>7}  {', '.join(e['versions'])}")
    return 0


def _resolve(ref: str, library: str | None) -> Path:
    p = Path(ref)
    if (p / "skill.json").exists():
        return p
    if library:
        name, _, ver = ref.partition("@")
        try:
            return Library(library).path_of(name, ver or None)
        except KeyError as exc:
            raise CLIError(str(exc.args[0])) from None
    raise CLIError(f"{ref!r} is not a skill package directory (pass --library to look it up by name)")


def cmd_show(args: argparse.Namespace) -> int:
    pkg = _resolve(args.skill, args.library)
    program = read_program(pkg)
    if args.json:
        _json(json.loads((pkg / "skill.json").read_text(encoding="utf-8")))
        return 0
    if args.markdown:
        text = (pkg / "SKILL.md").read_text(encoding="utf-8")
        print(text, end="" if text.endswith("\n") else "\n")
        return 0
    print(f"{program.name} {program.version}  ({pkg})")
    print(program.description)
    print("parameters:")
    for p in program.parameters:
        print(f"  {p.name}: {p.schema.get('type')}{'' if p.required else ' (optional)'}  e.g. {p.examples[:2]}")
    print("procedure:")
    print("\n".join(_program_lines(program)))
    q = program.quality
    if q:
        print(f"quality: {q.get('score')} ({q.get('grade')})  sources: {', '.join(program.source_traces)}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    a = read_program(_resolve(args.a, args.library))
    b = read_program(_resolve(args.b, args.library))
    level, changes = diff_programs(a, b)
    if args.json:
        _json({"a": f"{a.name}@{a.version}", "b": f"{b.name}@{b.version}", "bump": level, "changes": changes})
    else:
        print(f"{a.name}@{a.version} -> {b.name}@{b.version}: " + (f"{level} change" if level else "equivalent"))
        for c in changes:
            print(f"  - {c}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-skill-compiler",
                                description="Compile successful agent runs (IronTrace) into reusable, tested skills.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("compile", help="compile traces into a skill package")
    sp.add_argument("traces", nargs="+", help="IronTrace files or directories")
    sp.add_argument("-o", "--output", default="skills", help="output directory (package goes in <output>/<name>)")
    sp.add_argument("--name", help="skill name (default: from the goal)")
    sp.add_argument("--description")
    sp.add_argument("--no-llm", action="store_true", help="ignore llm_call events")
    sp.add_argument("--no-loops", action="store_true", help="disable for-each detection")
    sp.add_argument("--min-traces", type=int, default=1)
    sp.add_argument("--min-consistency", type=float, default=0.5)
    sp.add_argument("--force", action="store_true", help="write the package even if compilation was rejected")
    sp.add_argument("--publish", metavar="LIBRARY", help="gate and publish to this library on success")
    sp.add_argument("--timeout", type=float, default=120.0)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_compile)

    sp = sub.add_parser("test", help="run a package's generated tests (validation gate)")
    sp.add_argument("package")
    sp.add_argument("--timeout", type=float, default=120.0)
    sp.add_argument("--dry-run", action="store_true", help="print the command without running it")
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_test)

    sp = sub.add_parser("publish", help="gate a package and publish it with a semantic version")
    sp.add_argument("package")
    sp.add_argument("--library", required=True)
    sp.add_argument("--force", action="store_true", help="publish a patch even if nothing changed")
    sp.add_argument("--timeout", type=float, default=120.0)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_publish)

    sp = sub.add_parser("list", help="list skills in a library")
    sp.add_argument("--library", required=True)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("show", help="show a skill (package dir, or NAME[@VERSION] with --library)")
    sp.add_argument("skill")
    sp.add_argument("--library")
    sp.add_argument("--markdown", action="store_true", help="print SKILL.md")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("diff", help="structural diff of two skills")
    sp.add_argument("a")
    sp.add_argument("b")
    sp.add_argument("--library")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_diff)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # never crash on characters the console cannot show
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except CLIError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (FileNotFoundError, json.JSONDecodeError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
