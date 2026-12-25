"""Command-line interface: ``irontools-knowledge-compiler`` / ``python -m knowledge_compiler``."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .compiler import load
from .diffing import diff_bundles, diff_lock, lock_data
from .executor import RunOptions, TraceWriter, run_procedure
from .exporters import to_mcp, to_openai, to_python
from .model import Bundle
from .params import BindingError, parse_assignments
from .render import bind_parameters, render_procedure
from .toolcall import ToolCallError, build_cli_argv, build_http_request, call_cli_tool, call_http_tool
from .validate import validate_bundle


def _print_json(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n")


def _params(args: argparse.Namespace) -> dict[str, Any]:
    raw: dict[str, Any] = {}
    if getattr(args, "params_json", None):
        try:
            loaded = json.loads(Path(args.params_json).read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise BindingError(f"invalid --params-json file: {e}") from e
        if not isinstance(loaded, dict):
            raise BindingError("--params-json must contain a JSON object")
        raw.update(loaded)
    raw.update(parse_assignments(getattr(args, "param", None) or []))
    return raw


def _load(sources: Sequence[str], fmt: str | None = None) -> Bundle:
    return load(list(sources), fmt)


# ------------------------------------------------------------------------------ commands

def cmd_compile(a: argparse.Namespace) -> int:
    b = _load(a.sources, a.doc_format)
    if a.output:
        b.save(a.output)
    if a.lock:
        Path(a.lock).write_text(json.dumps(lock_data(b), indent=2) + "\n", encoding="utf-8")
    if a.json:
        _print_json(b.to_dict() if not a.output else {"output": a.output, "procedures": len(b.procedures), "tools": len(b.tools)})
        return 0
    print(f"compiled {len(b.sources)} document(s): {len(b.procedures)} procedure(s), {len(b.tools)} tool(s)")
    for t in b.tools:
        print(f"  {t.kind:9} {t.name}  ({len(t.parameters)} params, risk {t.risk})")
    if a.output:
        print(f"wrote {a.output}")
    return 0


def cmd_list(a: argparse.Namespace) -> int:
    b = _load(a.sources)
    tools = [t for t in b.tools if not a.kind or t.kind == a.kind]
    if a.json:
        _print_json([{"name": t.name, "kind": t.kind, "risk": t.risk, "parameters": [p.name for p in t.parameters],
                      "source": t.source, "line": t.line, "description": t.description} for t in tools])
        return 0
    if not tools:
        print("(no tools)")
    width = max((len(t.name) for t in tools), default=10)
    for t in tools:
        params = ", ".join(p.name + ("" if p.required and p.default is None else "?") for p in t.parameters)
        print(f"{t.name:<{width}}  {t.kind:9}  risk={t.risk:<8}  {t.source}:{t.line}  ({params})")
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    b = _load(a.sources)
    try:
        proc = b.procedure(a.name)
    except KeyError:
        proc = None
    if proc is not None:
        if a.json:
            _print_json(proc.to_dict())
            return 0
        print(f"# {proc.title}  [{proc.id}]  risk={proc.risk} confidence={proc.confidence:.2f}")
        print(f"source: {proc.source}:{proc.line}  hash: {proc.hash}")
        if proc.description:
            print(proc.description)
        if proc.parameters:
            print("\nParameters:")
            for p in proc.parameters:
                flags = []
                if p.required and p.default is None:
                    flags.append("required")
                if p.default is not None:
                    flags.append(f"default={p.default!r}")
                if p.secret:
                    flags.append("secret")
                if p.enum:
                    flags.append(f"enum={p.enum}")
                fmt = f"/{p.format}" if p.format else ""
                print(f"  {p.name}: {p.type}{fmt} {' '.join(flags)}  {p.description}  {p.placeholders}")
        if proc.preconditions:
            print("\nPreconditions:")
            for pc in proc.preconditions:
                print(f"  - {pc.text}" + (f"  [command: {pc.command}]" if pc.command else ""))
        if proc.warnings:
            print("\nWarnings:")
            for w in proc.warnings:
                print(f"  ! {w}")
        print("\nSteps:")
        for s in proc.steps:
            print(f"  {s.index}. {s.text.splitlines()[0] if s.text else '(no text)'}  [risk {s.risk}]")
            for c in s.commands:
                label = c.kind if c.kind != "shell" else (c.lang or "sh")
                body = c.code if c.kind not in ("write_file", "append_file") else f"{c.path} ({len(c.code)} chars)"
                for k, line in enumerate(body.split("\n")):
                    print(f"       {'[' + label + ']' if k == 0 else ' ' * (len(label) + 2)} {line}")
                for e in c.expect:
                    print(f"       expect: {e.describe()}")
            for e in s.expectations:
                print(f"       expect: {e.describe()}")
            if s.captures:
                print(f"       captures -> {s.captures}")
            for w in s.warnings:
                print(f"       ! {w}")
        return 0
    try:
        tool = b.tool(a.name)
    except KeyError as e:
        print(str(e).strip("'\""), file=sys.stderr)
        return 2
    if a.json:
        d = tool.to_dict()
        d["inputSchema"] = tool.input_schema()
        _print_json(d)
        return 0
    print(f"# {tool.name}  [{tool.kind}]  risk={tool.risk}")
    print(tool.description)
    if tool.http:
        print(f"{tool.http['method']} {tool.http.get('base_url') or ''}{tool.http['path']}")
    if tool.cli:
        print(f"usage: {tool.cli.get('usage')}")
    print(json.dumps(tool.input_schema(), indent=2))
    return 0


def cmd_validate(a: argparse.Namespace) -> int:
    b = _load(a.sources)
    bindings = _params(a) if (a.param or a.params_json) else None
    try:
        rep = validate_bundle(b, bindings, a.check_commands, a.name)
    except KeyError as e:
        print(str(e).strip("'\""), file=sys.stderr)
        return 2
    if a.json:
        d = rep.to_dict()
        d["ok"] = rep.ok(a.strict)
        _print_json(d)
    else:
        print(rep.format_text(a.min_severity))
    return 0 if rep.ok(a.strict) else 1


def cmd_render(a: argparse.Namespace) -> int:
    b = _load(a.sources)
    try:
        proc = b.procedure(a.name)
        values = bind_parameters(proc.parameters, _params(a))
    except (KeyError, BindingError) as e:
        print(str(e).strip("'\""), file=sys.stderr)
        return 2
    r = render_procedure(proc, values)
    if a.json:
        _print_json(r.to_dict(params=proc.parameters))
    else:
        print(r.to_text())
    if r.unbound and not a.allow_unbound:
        print(f"error: unbound parameters: {', '.join(r.unbound)} (use --param name=value)", file=sys.stderr)
        return 1
    return 0


def cmd_run(a: argparse.Namespace) -> int:
    b = _load(a.sources)
    try:
        proc = b.procedure(a.name)
        raw = _params(a)
        if a.dry_run:
            r = render_procedure(proc, bind_parameters(proc.parameters, raw))
            if a.json:
                _print_json({"dry_run": True, **r.to_dict(params=proc.parameters)})
            else:
                print(r.to_text())
            return 1 if r.unbound else 0
        opts = RunOptions(timeout=a.timeout, allow_risk=a.allow_risk, allow_shell=a.allow_shell,
                          stop_on_failure=not a.keep_going, workdir=a.workdir, env_allow=tuple(a.env_allow or ()),
                          keep_sandbox=a.keep_sandbox, check_preconditions=not a.no_preconditions)
        trace = TraceWriter(f"kc-{proc.id}") if a.trace else None
        log = run_procedure(proc, raw, opts, trace)
    except (KeyError, BindingError) as e:
        print(str(e).strip("'\""), file=sys.stderr)
        return 2
    if a.log:
        Path(a.log).write_text(log.to_json(), encoding="utf-8")
    if trace and a.trace:
        trace.write(a.trace)
    if a.json:
        sys.stdout.write(log.to_json() + "\n")
    else:
        print(log.summary())
    return 0 if log.ok else 1


def cmd_export(a: argparse.Namespace) -> int:
    b = _load(a.sources)
    if a.format == "mcp":
        text = json.dumps(to_mcp(b), indent=2, ensure_ascii=False)
    elif a.format == "openai":
        text = json.dumps(to_openai(b), indent=2, ensure_ascii=False)
    elif a.format == "bundle":
        text = b.to_json()
    else:
        text = to_python(b)
    if a.output:
        Path(a.output).write_text(text + ("" if text.endswith("\n") else "\n"), encoding="utf-8")
        print(f"wrote {a.output} ({len(b.tools)} tools, format {a.format})")
    else:
        sys.stdout.write(text + ("" if text.endswith("\n") else "\n"))
    return 0


def _load_side(path: str) -> tuple[Bundle | None, dict | None]:
    p = Path(path)
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError(f"{path} is not a knowledge-compiler bundle or lock file")
        if data.get("format") == "knowledge-compiler/lock":
            return None, data
        return Bundle.from_dict(data), None
    return load([path]), None


def cmd_diff(a: argparse.Namespace) -> int:
    old_b, old_lock = _load_side(a.old)
    new_b, new_lock = _load_side(a.new)
    if new_lock is not None or new_b is None:
        print("error: the NEW argument to diff must be a bundle, document, or directory (not a lock file)", file=sys.stderr)
        return 2
    d = diff_lock(old_lock, new_b) if old_lock is not None else diff_bundles(old_b, new_b)  # type: ignore[arg-type]
    revalidation = None
    if a.validate and d.affected_tools():
        rep = validate_bundle(Bundle(procedures=[p for p in new_b.procedures if p.id in d.affected_tools()],
                                     tools=[t for t in new_b.tools if t.name in d.affected_tools()]))
        revalidation = rep
    if a.json:
        out = d.to_dict()
        if revalidation is not None:
            out["validation"] = revalidation.to_dict()
        _print_json(out)
    else:
        print(d.format_text())
        if revalidation is not None:
            print("\nre-validation of changed tools:")
            print(revalidation.format_text("warning"))
    if a.exit_code and d.changed:
        return 1
    if revalidation is not None and not revalidation.ok():
        return 1
    return 0


def cmd_call(a: argparse.Namespace) -> int:
    b = _load(a.sources)
    try:
        tool = b.tool(a.name)
        args = _params(a)
        if tool.kind == "http":
            if not a.execute:
                _print_json(build_http_request(tool, args, a.base_url).to_dict())
                return 0
            res = call_http_tool(tool, args, a.base_url, a.timeout)
            _print_json(res)
            return 0 if res["ok"] else 1
        if tool.kind == "cli":
            if not a.execute:
                _print_json({"argv": build_cli_argv(tool, args)})
                return 0
            cres = call_cli_tool(tool, args, a.timeout, allow_risk=a.allow_risk)
            _print_json(cres.to_dict())
            return 0 if cres.returncode == 0 else 1
        print(f"{tool.name} is a procedure; use `render` or `run`", file=sys.stderr)
        return 2
    except (KeyError, BindingError, ToolCallError) as e:
        print(str(e).strip("'\""), file=sys.stderr)
        return 2


# ------------------------------------------------------------------------------ parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="irontools-knowledge-compiler",
                                description="Compile technical documentation into callable tools and validated procedures.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def params_opts(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("-p", "--param", action="append", metavar="NAME=VALUE", help="bind a parameter (repeatable)")
        sp.add_argument("--params-json", metavar="FILE", help="JSON object of parameter values")

    sp = sub.add_parser("compile", help="compile docs into a bundle")
    sp.add_argument("sources", nargs="+", help="documents, directories or bundle JSON")
    sp.add_argument("-o", "--output", help="write bundle JSON here")
    sp.add_argument("--lock", help="write a name->hash lock file for change detection")
    sp.add_argument("--doc-format", choices=["markdown", "rst", "text"], help="force document format")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_compile)

    sp = sub.add_parser("list", help="list compiled tools")
    sp.add_argument("sources", nargs="+")
    sp.add_argument("--kind", choices=["procedure", "http", "cli"])
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("show", help="show a procedure or tool in detail")
    sp.add_argument("name")
    sp.add_argument("sources", nargs="+")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("validate", help="validate procedures and tools")
    sp.add_argument("sources", nargs="+")
    sp.add_argument("--name", help="validate only this procedure/tool")
    params_opts(sp)
    sp.add_argument("--strict", action="store_true", help="treat warnings as failures")
    sp.add_argument("--check-commands", action="store_true", help="report commands missing from PATH")
    sp.add_argument("--min-severity", choices=["error", "warning", "info"], default="info")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_validate)

    sp = sub.add_parser("render", help="render a procedure's exact commands (dry run)")
    sp.add_argument("name")
    sp.add_argument("sources", nargs="+")
    params_opts(sp)
    sp.add_argument("--allow-unbound", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_render)

    sp = sub.add_parser("run", help="execute a procedure in a sandbox")
    sp.add_argument("name")
    sp.add_argument("sources", nargs="+")
    params_opts(sp)
    sp.add_argument("--dry-run", action="store_true", help="render only")
    sp.add_argument("--timeout", type=float, default=60.0, help="per-step timeout in seconds")
    sp.add_argument("--allow-risk", action="store_true", help="run steps assessed high/critical risk")
    sp.add_argument("--allow-shell", action="store_true", help="allow lines that need a real shell")
    sp.add_argument("--keep-going", action="store_true", help="continue after a failed step")
    sp.add_argument("--workdir", help="run here instead of a fresh temp directory")
    sp.add_argument("--keep-sandbox", action="store_true")
    sp.add_argument("--env-allow", action="append", metavar="VAR", help="inherit this environment variable")
    sp.add_argument("--no-preconditions", action="store_true", help="skip command-availability checks")
    sp.add_argument("--log", help="write the JSON run log here")
    sp.add_argument("--trace", help="write an IronTrace JSONL file here")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("export", help="export tools for MCP, OpenAI or Python")
    sp.add_argument("sources", nargs="+")
    sp.add_argument("-f", "--format", choices=["mcp", "openai", "python", "bundle"], required=True)
    sp.add_argument("-o", "--output")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("diff", help="detect changed tools between two compilations")
    sp.add_argument("old", help="old bundle JSON, lock JSON, document or directory")
    sp.add_argument("new", help="new bundle JSON, document or directory")
    sp.add_argument("--validate", action="store_true", help="re-validate changed tools")
    sp.add_argument("--exit-code", action="store_true", help="exit 1 when anything changed")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser("call", help="build or perform a call to an HTTP or CLI tool")
    sp.add_argument("name")
    sp.add_argument("sources", nargs="+")
    params_opts(sp)
    sp.add_argument("--execute", action="store_true", help="actually perform the call")
    sp.add_argument("--base-url")
    sp.add_argument("--timeout", type=float, default=30.0)
    sp.add_argument("--allow-risk", action="store_true")
    sp.set_defaults(func=cmd_call)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
            except (ValueError, OSError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (OSError, BindingError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
