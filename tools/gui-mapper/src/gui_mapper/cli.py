"""Command line interface: ``irontools-gui-mapper`` / ``python -m gui_mapper``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.uia import CaptureError
from .graph import build_graph, load_session, render_graph
from .interface import class_name_for, render_interface, synthesize_interface, to_mcp_tools, to_openai_tools, to_python_stub
from .loader import FORMATS, load_tree
from .model import UITree
from .render import render_tree, tree_stats
from .roles import CANONICAL_ROLES, normalize_role, role_table
from .selectors import SelectorError, generate_selectors, resolve, selector_report
from .uidiff import diff_trees, render_diff


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)


def _write_or_print(args: argparse.Namespace, text: str) -> None:
    if getattr(args, "output", None):
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(text)


def _load(args: argparse.Namespace, path: str | None = None) -> UITree:
    return load_tree(
        path or args.input,
        getattr(args, "format", "auto") or "auto",
        target=getattr(args, "target", None),
        timeout=getattr(args, "timeout", 15.0) or 15.0,
    )


def _import(args: argparse.Namespace) -> int:
    tree = _load(args)
    if args.output:
        tree.save(args.output)
        st = tree_stats(tree)
        print(f"{tree.platform}: {st['elements']} elements ({st['interactive']} interactive) -> {args.output}", file=sys.stderr)
    else:
        print(_dump(tree.to_dict()))
    return 0


def cmd_import_html(args: argparse.Namespace) -> int:
    args.format = "html"
    return _import(args)


def cmd_import_json(args: argparse.Namespace) -> int:
    args.format = {"auto": "auto", "generic": "generic", "uia": "uia", "ax": "ax", "atspi": "atspi", "cdp": "cdp", "tree": "tree"}[args.platform]
    return _import(args)


def cmd_capture(args: argparse.Namespace) -> int:
    plat = args.platform
    if plat == "auto":
        if getattr(args, "url", None):
            plat = "cdp"
        else:
            plat = "uia" if sys.platform == "win32" else "ax" if sys.platform == "darwin" else "atspi"
    if plat == "cdp":
        from .adapters.cdp import capture_cdp

        tree = capture_cdp(
            args.url or "cdp://127.0.0.1:9222",
            target=args.target or args.title or None,
            max_depth=args.depth,
            max_nodes=args.max_nodes,
            timeout=args.timeout,
        )
    elif plat == "uia":
        from .adapters.uia import capture_uia

        tree = capture_uia(title=args.title or "", process=args.process or "", max_depth=args.depth, max_nodes=args.max_nodes, timeout=args.timeout)
    elif plat == "ax":
        from .adapters.macos import capture_ax

        tree = capture_ax(args.app or args.process or args.title or "", max_depth=args.depth, max_nodes=args.max_nodes, timeout=args.timeout)
    else:
        from .adapters.atspi import capture_atspi

        tree = capture_atspi(args.app or args.process or args.title or "", max_depth=args.depth, max_nodes=args.max_nodes)
    if args.output:
        tree.save(args.output)
        print(f"captured {tree.count()} elements from {tree.title!r} -> {args.output}", file=sys.stderr)
    elif args.json:
        print(_dump(tree.to_dict()))
    else:
        print(render_tree(tree, max_depth=args.show_depth))
    return 0


def cmd_tree(args: argparse.Namespace) -> int:
    tree = _load(args)
    if args.json:
        print(_dump({**tree.to_dict(), "stats": tree_stats(tree)}))
    else:
        print(render_tree(tree, max_depth=args.depth, interactive_only=args.interactive, show_paths=args.paths))
    return 0


def cmd_selectors(args: argparse.Namespace) -> int:
    if args.limit < 1:
        raise ValueError("--limit must be at least 1")
    tree = _load(args)
    if args.for_selector:
        hits = resolve(tree, args.for_selector)
        if len(hits) != 1:
            print(f"error: {args.for_selector!r} matches {len(hits)} elements", file=sys.stderr)
            return 1
        cands = generate_selectors(tree, hits[0][0], limit=args.limit)
        data: Any = [c.to_dict() for c in cands]
        text = "\n".join(f"{c.score:>4}  {c.kind:<18} {c.selector}" for c in cands)
    else:
        data = selector_report(tree, interactive_only=not args.all, limit=args.limit)
        text = "\n".join(f"{r['score']:>4}  {r['best']:<60} {r['element']}" for r in data)
    print(_dump(data) if args.json else text)
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    tree = _load(args)
    hits = resolve(tree, args.selector)
    data = [{"path": "/" + "/".join(map(str, p)), "element": e.label(), **e.to_dict()} for p, e in hits]
    for d in data:
        d.pop("children", None)
    if args.json:
        print(_dump(data))
    else:
        from .render import describe

        print("\n".join(f"/{'/'.join(map(str, p))}  {describe(e)}" for p, e in hits) or "(no match)")
    if not hits:
        return 1
    return 0 if len(hits) == 1 or not args.unique else 3


def cmd_interface(args: argparse.Namespace) -> int:
    iface = synthesize_interface(_load(args))
    _write_or_print(args, _dump(iface) if args.json else render_interface(iface))
    return 0


def cmd_export_tools(args: argparse.Namespace) -> int:
    iface = synthesize_interface(_load(args))
    if args.format_out == "mcp":
        text = _dump(to_mcp_tools(iface))
    elif args.format_out == "openai":
        text = _dump(to_openai_tools(iface))
    else:
        code = to_python_stub(iface, args.class_name)
        if args.json:
            cls = args.class_name or class_name_for(iface.get("app", ""))
            text = _dump({"class_name": cls, "app": iface.get("app", ""), "code": code})
        else:
            text = code
    _write_or_print(args, text)
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    if not (0.0 <= args.merge <= 1.0):
        raise ValueError("--merge must be between 0.0 and 1.0")
    g = build_graph(load_session(args.session), merge_threshold=args.merge)
    if args.path:
        path = g.shortest_path(args.path[0], args.path[1])
        if path is None:
            print(f"no path from {args.path[0]!r} to {args.path[1]!r}", file=sys.stderr)
            return 1
        if args.json:
            _write_or_print(args, _dump(path))
        else:
            text = "\n".join(f"{g.nodes[e['from']]['name']}  --[{e['action']}]-->  {g.nodes[e['to']]['name']}" for e in path)
            _write_or_print(args, text)
        return 0
    if args.format_out == "mermaid":
        _write_or_print(args, _dump({**g.to_dict(), "mermaid": g.to_mermaid()}) if args.json else g.to_mermaid())
    elif args.format_out == "json" or args.json:
        _write_or_print(args, _dump(g.to_dict()))
    else:
        _write_or_print(args, render_graph(g))
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    if not (0.0 <= args.threshold <= 1.0):
        raise ValueError("--threshold must be between 0.0 and 1.0")
    d = diff_trees(_load(args, args.old), _load(args, args.new), threshold=args.threshold)
    print(_dump(d) if args.json else render_diff(d))
    return 1 if args.fail_on_broken and d["broken_selectors"] else 0


def cmd_roles(args: argparse.Namespace) -> int:
    if args.raw:
        role = normalize_role(args.raw, args.platform, args.subrole)
        if args.json:
            out: dict[str, Any] = {"raw": args.raw, "platform": args.platform, "role": role}
            if args.subrole:
                out["subrole"] = args.subrole
            print(_dump(out))
        else:
            print(role)
        return 0
    table = role_table()
    if args.json:
        print(_dump(table))
    else:
        for r in CANONICAL_ROLES:
            t = table[r]
            print(f"{r:<18} uia={','.join(t['uia']) or '-'}  ax={','.join(t['ax']) or '-'}  atspi={','.join(t['atspi']) or '-'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable JSON output")

    p = argparse.ArgumentParser(prog="irontools-gui-mapper", description="Map any GUI into one accessibility model, selectors, typed tools and navigation graphs.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, help_: str, func, with_input: bool = True, with_format: bool = True):  # type: ignore[no-untyped-def]
        sp = sub.add_parser(name, help=help_, parents=[common])
        sp.set_defaults(func=func)
        if with_input:
            sp.add_argument("input", help="HTML file, tree JSON, platform dump, or cdp://host:port URL")
            if with_format:
                sp.add_argument("--format", choices=FORMATS, default="auto", help="input format (default: detect)")
                sp.add_argument("--target", help="CDP page target filter (URL/title substring) for cdp:// inputs")
                sp.add_argument("--timeout", type=float, default=15.0, help="timeout in seconds for live cdp:// inputs")
        return sp

    sp = add("import-html", "convert an HTML page to a UI tree", cmd_import_html, with_format=False)
    sp.add_argument("-o", "--output")
    sp = add("import-json", "convert a JSON dump (generic, UIA, AX, AT-SPI, CDP) to a UI tree", cmd_import_json, with_format=False)
    sp.add_argument("--platform", choices=["auto", "generic", "uia", "ax", "atspi", "cdp", "tree"], default="auto")
    sp.add_argument("-o", "--output")

    sp = add("capture", "capture a live window or browser tab (CDP / Windows UIA / macOS AX / Linux AT-SPI)", cmd_capture, with_input=False)
    sp.add_argument("--url", help="CDP endpoint URL (e.g. cdp://127.0.0.1:9222)")
    sp.add_argument("--target", help="CDP target filter (URL or title substring)")
    sp.add_argument("--title", help="window title substring (UIA / CDP)")
    sp.add_argument("--process", help="process name or PID (UIA)")
    sp.add_argument("--app", help="application name (AX / AT-SPI)")
    sp.add_argument("--platform", choices=["auto", "uia", "ax", "atspi", "cdp"], default="auto")
    sp.add_argument("--depth", type=int, default=25)
    sp.add_argument("--max-nodes", type=int, default=4000)
    sp.add_argument("--timeout", type=float, default=60.0)
    sp.add_argument("--show-depth", type=int, default=None)
    sp.add_argument("-o", "--output")

    sp = add("tree", "print the normalized tree", cmd_tree)
    sp.add_argument("--depth", type=int)
    sp.add_argument("--interactive", action="store_true", help="only controls and containers")
    sp.add_argument("--paths", action="store_true", help="prefix index paths")

    sp = add("selectors", "ranked, verified selectors for controls", cmd_selectors)
    sp.add_argument("--all", action="store_true", help="every element, not only interactive ones")
    sp.add_argument("--for", dest="for_selector", help="all candidates for the element this selector matches")
    sp.add_argument("--limit", type=int, default=4)

    sp = add("resolve", "find the elements a selector matches", cmd_resolve)
    sp.add_argument("selector")
    sp.add_argument("--unique", action="store_true", help="exit 3 when more than one element matches")

    sp = add("interface", "synthesize the typed action interface", cmd_interface)
    sp.add_argument("-o", "--output")

    sp = add("export-tools", "export actions as MCP / OpenAI tools or a Python client", cmd_export_tools)
    sp.add_argument("--to", dest="format_out", choices=["mcp", "openai", "python"], default="mcp")
    sp.add_argument("--class-name")
    sp.add_argument("-o", "--output")

    sp = add("graph", "navigation graph from an interaction session", cmd_graph, with_input=False)
    sp.add_argument("session", help="session JSON or IronTrace JSONL")
    sp.add_argument("--to", dest="format_out", choices=["text", "json", "mermaid"], default="text")
    sp.add_argument("--path", nargs=2, metavar=("FROM", "TO"), help="shortest action path between two screens")
    sp.add_argument("--merge", type=float, default=1.0, help="merge screens with Jaccard similarity >= this")
    sp.add_argument("-o", "--output")

    sp = add("diff", "diff two UI versions; report broken selectors", cmd_diff, with_input=False)
    sp.add_argument("old")
    sp.add_argument("new")
    sp.add_argument("--format", choices=FORMATS, default="auto")
    sp.add_argument("--target", help="CDP page target filter for cdp:// inputs")
    sp.add_argument("--timeout", type=float, default=15.0, help="timeout in seconds for live cdp:// inputs")
    sp.add_argument("--threshold", type=float, default=0.55, help="similarity needed to pair renamed controls")
    sp.add_argument("--fail-on-broken", action="store_true", help="exit 1 when selectors break")

    sp = add("roles", "show the canonical role table or normalize one native role", cmd_roles, with_input=False)
    sp.add_argument("raw", nargs="?")
    sp.add_argument("--platform", default="generic")
    sp.add_argument("--subrole")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except BrokenPipeError:
        return 0
    except (SelectorError, CaptureError, KeyError) as exc:
        print(f"error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 2
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
