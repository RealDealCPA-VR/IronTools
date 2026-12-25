"""Unified ``irontools`` CLI: catalog, doctor, init, demo, completions, MCP, pipelines, UI, and tool dispatch."""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .config import ConfigError, discover_config, init_workspace, load_config
from .demo import format_demo, run_demo
from .mcp_server import MCP_CLIENTS, render_mcp_config, serve_stdio
from .pipelines import (
    PipelineInputError,
    context_pack,
    format_context_pack,
    format_optimize_traces,
    format_verify_run,
    optimize_traces,
    verify_run,
)
from .registry import (
    STAGES,
    TOOLS,
    ToolSpec,
    ToolUnavailableError,
    check_tool_health,
    ensure_tool_paths,
    find_repo_root,
    get_tool,
    import_tool,
    list_tools,
)
from .ui import serve_ui

BUILTIN_COMMANDS: tuple[str, ...] = (
    "list",
    "doctor",
    "init",
    "demo",
    "completions",
    "mcp",
    "verify-run",
    "optimize-traces",
    "context-pack",
    "ui",
)

OPTIONAL_EXTRAS: tuple[str, ...] = ("psutil", "tiktoken", "tree_sitter")


def _configure_stdio() -> None:
    """Keep stdout/stderr Windows CP1252-safe without crashing on captured StringIO streams."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


# ---------------------------------------------------------------------------
# Subcommand implementations
# ---------------------------------------------------------------------------

def cmd_list(args: argparse.Namespace) -> int:
    tools = list_tools(args.stage)
    if args.json:
        payload = {
            "stage": args.stage,
            "count": len(tools),
            "tools": [t.to_dict() for t in tools],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    header = f"IronTools ({len(tools)} tool(s))" + (f" [stage={args.stage}]" if args.stage else "")
    print(header)
    print("-" * len(header))
    for stage in STAGES:
        stage_tools = [t for t in tools if t.stage == stage]
        if not stage_tools:
            continue
        print(f"\n[{stage.upper()}]")
        for t in stage_tools:
            print(f"  {t.name:<22} {t.description}")
    return 0


def _run_irontrace_self_check() -> dict[str, Any]:
    """Record a tiny synthetic trace and validate it with flight-recorder."""
    try:
        fr = import_tool("flight-recorder")
    except ToolUnavailableError as exc:
        return {"status": "skipped", "detail": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": f"{type(exc).__name__}: {exc}"}

    try:
        with tempfile.TemporaryDirectory(prefix="irontools-doctor-") as td:
            trace_path = Path(td) / "selfcheck.jsonl"
            with fr.Recorder(
                goal="IronTools doctor self-check",
                agent="irontools-doctor",
                inputs={"check": True},
                path=trace_path,
                run_id="doctor-selfcheck",
                deterministic=True,
                capture_env=False,
            ) as rec:
                rec.call_tool("echo", lambda text: text, text="ok")
                rec.set_outcome({"ok": True}, summary="self-check passed")
            rep = fr.validate_file(trace_path)
            return {
                "status": "ok" if rep.ok else "error",
                "events": rep.n_events,
                "errors": len(rep.errors),
                "warnings": len(rep.warnings),
            }
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": f"{type(exc).__name__}: {exc}"}


def run_doctor(*, config_path: str | Path | None = None) -> dict[str, Any]:
    """Collect full environment, optional extras, tool health, and IronTrace self-check report."""
    ensure_tool_paths()
    py_ver = platform.python_version()
    py_ok = sys.version_info >= (3, 10)
    stdout_enc = getattr(sys.stdout, "encoding", None) or "unknown"
    stderr_enc = getattr(sys.stderr, "encoding", None) or "unknown"

    extras: dict[str, dict[str, Any]] = {}
    for mod_name in OPTIONAL_EXTRAS:
        spec = importlib.util.find_spec(mod_name)
        if spec is None:
            extras[mod_name] = {"installed": False, "version": None}
        else:
            version: str | None = None
            try:
                m = importlib.import_module(mod_name)
                version = getattr(m, "__version__", "installed")
            except Exception:  # noqa: BLE001
                version = "import-error"
            extras[mod_name] = {"installed": True, "version": version}

    tool_health = [check_tool_health(t) for t in TOOLS]
    ok_count = sum(1 for h in tool_health if h["status"] == "ok")
    err_count = sum(1 for h in tool_health if h["status"] == "error")
    missing_count = sum(1 for h in tool_health if h["status"] == "not_installed")

    cfg_found = discover_config() if config_path is None else Path(config_path).expanduser().resolve()
    cfg_status = "not_found"
    cfg_error: str | None = None
    if cfg_found is not None:
        if cfg_found.is_file():
            try:
                load_config(cfg_found)
                cfg_status = "ok"
            except ConfigError as exc:
                cfg_status = "error"
                cfg_error = str(exc)
        elif config_path is not None:
            cfg_status = "error"
            cfg_error = f"config file not found: {cfg_found}"

    self_check = _run_irontrace_self_check()
    repo_root = find_repo_root()
    overall_ok = py_ok and err_count == 0 and cfg_status != "error" and self_check.get("status") != "error"

    return {
        "ok": overall_ok,
        "irontools_version": __version__,
        "python": {
            "version": py_ver,
            "executable": sys.executable,
            "ok": py_ok,
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "platform": platform.platform(),
        },
        "console": {
            "stdout_encoding": stdout_enc,
            "stderr_encoding": stderr_enc,
        },
        "repo_root": str(repo_root) if repo_root is not None else None,
        "config": {
            "status": cfg_status,
            "path": str(cfg_found) if cfg_found is not None else None,
            "error": cfg_error,
        },
        "optional_extras": extras,
        "irontrace_self_check": self_check,
        "tools_summary": {
            "total": len(TOOLS),
            "ok": ok_count,
            "not_installed": missing_count,
            "error": err_count,
        },
        "tools": tool_health,
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(config_path=args.config)
    strict_fail = bool(args.strict and report["tools_summary"]["ok"] < report["tools_summary"]["total"])
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if (report["ok"] and not strict_fail) else 1

    py = report["python"]
    plat = report["platform"]
    cons = report["console"]
    ts = report["tools_summary"]
    sc = report["irontrace_self_check"]

    print(f"IronTools Doctor (v{report['irontools_version']})")
    print("=" * 48)
    print(f"[{'PASS' if py['ok'] else 'FAIL'}] Python         : {py['version']} ({py['executable']})")
    print(f"[INFO] Platform       : {plat['system']} {plat['release']} ({plat['machine']})")
    print(f"[INFO] Console        : stdout={cons['stdout_encoding']}, stderr={cons['stderr_encoding']}")
    cfg = report["config"]
    print(f"[{'FAIL' if cfg['status'] == 'error' else 'INFO'}] Workspace cfg  : {cfg['status']}" + (f" ({cfg['path']})" if cfg["path"] else ""))
    print("Optional extras:")
    for name, info in report["optional_extras"].items():
        tag = f"installed ({info['version']})" if info["installed"] else "not installed (optional)"
        print(f"  - {name:<14}: {tag}")
    print(f"Tools ({ts['ok']}/{ts['total']} ready, {ts['not_installed']} not installed, {ts['error']} errors):")
    for h in report["tools"]:
        badge = {"ok": "PASS", "not_installed": "MISS", "error": "FAIL"}.get(h["status"], "INFO")
        ver = f" v{h['version']}" if h["version"] else ""
        err = f" -- {h['error']}" if h["error"] else ""
        print(f"  [{badge}] {h['name']:<22} ({h['stage']:<7}){ver}{err}")
    sc_badge = {"ok": "PASS", "skipped": "SKIP", "error": "FAIL"}.get(sc.get("status", ""), "INFO")
    print(f"[{sc_badge}] IronTrace check: {sc.get('status')}" + (f" ({sc.get('events')} events)" if "events" in sc else ""))
    return 0 if (report["ok"] and not strict_fail) else 1


def cmd_init(args: argparse.Namespace) -> int:
    result = init_workspace(args.dir, force=args.force)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    print(f"Initialized IronTools workspace at {result['root']}")
    print(f"  .irontools/    : {result['workspace_dir']}")
    print(f"  irontools.toml : {result['config_status']} ({result['config_path']})")
    if result["created_dirs"]:
        print(f"  created dirs   : {', '.join(result['created_dirs'])}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    result = run_demo(keep_dir=args.keep_dir)
    if args.json:
        print(json.dumps(result, indent=2, default=str, ensure_ascii=False))
    else:
        print(format_demo(result), end="")
    return 0


def generate_completions(shell: str) -> str:
    """Generate shell completion scripts for bash, zsh, or powershell."""
    sh = shell.strip().lower()
    tool_names = [t.name for t in TOOLS]
    all_cmds = list(BUILTIN_COMMANDS) + tool_names
    cmds_space = " ".join(all_cmds)

    if sh == "bash":
        return (
            "# bash completion for irontools\n"
            "_irontools_completions() {\n"
            "    local cur prev words cword\n"
            '    cur="${COMP_WORDS[COMP_CWORD]}"\n'
            '    prev="${COMP_WORDS[COMP_CWORD-1]}"\n'
            f'    local cmds="{cmds_space}"\n'
            '    if [[ ${COMP_CWORD} -eq 1 ]]; then\n'
            '        COMPREPLY=( $(compgen -W "${cmds} --version --help --config" -- "${cur}") )\n'
            "        return 0\n"
            "    fi\n"
            '    case "${COMP_WORDS[1]}" in\n'
            "        list)\n"
            '            COMPREPLY=( $(compgen -W "--stage --json observe prepare test learn" -- "${cur}") )\n'
            "            ;;\n"
            "        mcp)\n"
            '            COMPREPLY=( $(compgen -W "serve config --workspace --client claude-code cursor codex antigravity generic" -- "${cur}") )\n'
            "            ;;\n"
            "        completions)\n"
            '            COMPREPLY=( $(compgen -W "bash zsh powershell" -- "${cur}") )\n'
            "            ;;\n"
            "        verify-run)\n"
            '            COMPREPLY=( $(compgen -W "--root --spec --objective --claim --out-dir --format text json md sarif junit github-summary" -- "${cur}") )\n'
            "            ;;\n"
            "        optimize-traces)\n"
            '            COMPREPLY=( $(compgen -W "--prices --decisions --label --out-dir --format text json md" -- "${cur}") )\n'
            "            ;;\n"
            "        context-pack)\n"
            '            COMPREPLY=( $(compgen -W "--query --symbol --budget --format text json md" -- "${cur}") )\n'
            "            ;;\n"
            "        ui)\n"
            '            COMPREPLY=( $(compgen -W "--dir --host --port --no-open" -- "${cur}") )\n'
            "            ;;\n"
            "    esac\n"
            "}\n"
            "complete -F _irontools_completions irontools\n"
        )

    if sh == "zsh":
        entries = "\n".join(
            [f"        '{c}:IronTools command'" for c in BUILTIN_COMMANDS]
            + [f"        '{t.name}:{t.title}'" for t in TOOLS]
        )
        return (
            "#compdef irontools\n"
            "# zsh completion for irontools\n"
            "_irontools() {\n"
            "    local -a commands\n"
            "    commands=(\n"
            f"{entries}\n"
            "    )\n"
            "    if (( CURRENT == 2 )); then\n"
            "        _describe -t commands 'irontools command' commands\n"
            "        return\n"
            "    fi\n"
            "    case $words[2] in\n"
            "        list) _values 'flags' '--stage' '--json' 'observe' 'prepare' 'test' 'learn' ;;\n"
            "        completions) _values 'shell' 'bash' 'zsh' 'powershell' ;;\n"
            "        mcp) _values 'subcommand' 'serve' 'config' '--client' '--workspace' ;;\n"
            "        verify-run) _values 'flags' '--root' '--out-dir' '--format' 'text' 'json' 'md' 'sarif' 'junit' 'github-summary' ;;\n"
            "        optimize-traces) _values 'flags' '--prices' '--decisions' '--label' '--out-dir' '--format' ;;\n"
            "        context-pack) _values 'flags' '--query' '--symbol' '--budget' '--format' ;;\n"
            "        ui) _values 'flags' '--dir' '--host' '--port' '--no-open' ;;\n"
            "    esac\n"
            "}\n"
            "compdef _irontools irontools\n"
        )

    if sh == "powershell":
        ps_items = ", ".join(f"'{c}'" for c in all_cmds)
        return (
            "# PowerShell completion for irontools\n"
            "Register-ArgumentCompleter -Native -CommandName irontools -ScriptBlock {\n"
            "    param($wordToComplete, $commandAst, $cursorPosition)\n"
            f"    $commands = @({ps_items})\n"
            "    $tokens = $commandAst.CommandElements\n"
            "    if ($tokens.Count -le 2) {\n"
            "        $commands | Where-Object { $_ -like \"$wordToComplete*\" } | ForEach-Object {\n"
            "            [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_)\n"
            "        }\n"
            "        return\n"
            "    }\n"
            "    $sub = $tokens[1].Extent.Text\n"
            "    $opts = switch ($sub) {\n"
            "        'list' { @('--stage', '--json', 'observe', 'prepare', 'test', 'learn') }\n"
            "        'completions' { @('bash', 'zsh', 'powershell') }\n"
            "        'mcp' { @('serve', 'config', '--workspace', '--client', 'claude-code', 'cursor', 'codex', 'antigravity', 'generic') }\n"
            "        'verify-run' { @('--root', '--spec', '--objective', '--claim', '--out-dir', '--format', 'text', 'json', 'md', 'sarif', 'junit', 'github-summary') }\n"
            "        'optimize-traces' { @('--prices', '--decisions', '--label', '--out-dir', '--format', 'text', 'json', 'md') }\n"
            "        'context-pack' { @('--query', '--symbol', '--budget', '--format', 'text', 'json', 'md') }\n"
            "        'ui' { @('--dir', '--host', '--port', '--no-open') }\n"
            "        default { @('--help') }\n"
            "    }\n"
            "    $opts | Where-Object { $_ -like \"$wordToComplete*\" } | ForEach-Object {\n"
            "        [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_)\n"
            "    }\n"
            "}\n"
        )

    raise ValueError(f"unsupported shell {shell!r}; choose bash, zsh, or powershell")


def cmd_completions(args: argparse.Namespace) -> int:
    print(generate_completions(args.shell), end="")
    return 0


def cmd_mcp(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    if args.mcp_cmd == "serve":
        ws = args.workspace if args.workspace is not None else cfg.get("mcp", {}).get("workspace", ".")
        return serve_stdio(workspace=ws)
    if args.mcp_cmd == "config":
        print(render_mcp_config(client=args.client, workspace=args.workspace), end="")
        return 0
    raise ValueError(f"unknown mcp subcommand: {args.mcp_cmd!r}")


def cmd_verify_run(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    ver_cfg = cfg.get("verify", {})
    fmt = args.format if args.format is not None else str(ver_cfg.get("format", "text"))
    fail_on_warnings = (
        True if args.fail_on_warnings else bool(ver_cfg.get("fail_on_warnings", False))
    )
    report = verify_run(
        args.trace,
        root=args.root,
        spec=args.spec,
        objective=args.objective,
        claim=args.claim,
        out_dir=args.out_dir,
        fail_on_warnings=fail_on_warnings,
    )
    print(format_verify_run(report, fmt), end="")
    return int(report["exit_code"])


def cmd_optimize_traces(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    opt_cfg = cfg.get("optimize", {})
    min_examples = int(opt_cfg.get("min_examples", 2))
    threshold = float(opt_cfg.get("accuracy_threshold", 1.0))
    report = optimize_traces(
        args.traces_dir,
        prices=args.prices,
        decisions=args.decisions,
        label=args.label,
        out_dir=args.out_dir,
        min_examples=min_examples,
        threshold=threshold,
    )
    print(format_optimize_traces(report, args.format), end="")
    return 0


def cmd_context_pack(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    ctx_cfg = cfg.get("context", {})
    budget = args.budget if args.budget is not None else int(ctx_cfg.get("default_budget", 4000))
    strategy = args.strategy if args.strategy is not None else str(ctx_cfg.get("strategy", "optimizer"))
    report = context_pack(
        args.repo_dir,
        query=args.query,
        symbol=args.symbol,
        budget=budget,
        strategy=strategy,
    )
    print(format_context_pack(report, args.format), end="")
    return 0


def cmd_ui(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    ui_cfg = cfg.get("ui", {})
    host = args.host if args.host is not None else str(ui_cfg.get("host", "127.0.0.1"))
    port = args.port if args.port is not None else int(ui_cfg.get("port", 8765))
    return serve_ui(
        workspace=args.dir,
        host=host,
        port=port,
        open_browser=not args.no_open,
    )


# ---------------------------------------------------------------------------
# Tool delegation + ArgumentParser construction
# ---------------------------------------------------------------------------

def _extract_tool_dispatch(argv: list[str]) -> tuple[ToolSpec, list[str]] | None:
    """Detect ``irontools [--config path] <tool-name> [tool-args...]`` before argparse intercepts tool flags."""
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--config":
            i += 2
            continue
        if tok.startswith("--config="):
            i += 1
            continue
        if tok.startswith("-"):
            return None
        spec = get_tool(tok)
        if spec is not None:
            return spec, argv[i + 1 :]
        return None
    return None


def _dispatch_tool(spec: ToolSpec, tool_argv: list[str]) -> int:
    ensure_tool_paths()
    import_tool(spec.name)
    cli_mod = importlib.import_module(f"{spec.package}.cli")
    tool_main = getattr(cli_mod, "main", None)
    if not callable(tool_main):
        raise ToolUnavailableError(f"Tool '{spec.name}' ({spec.package}.cli) has no callable main()")
    try:
        rc = tool_main(tool_argv)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return int(exc.code) if isinstance(exc.code, int) else 1
    return 0 if rc is None else int(rc)


def build_parser() -> argparse.ArgumentParser:
    tool_names_text = ", ".join(t.name for t in TOOLS)
    parser = argparse.ArgumentParser(
        prog="irontools",
        description="Unified IronTools CLI: 15 stdlib-only instruments, MCP server, pipelines, and local dashboard.",
        epilog=f"Direct tool dispatch: irontools <tool-name> [args...]\nAvailable tools: {tool_names_text}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", default=None, help="Explicit path to irontools.toml.")

    sub = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = sub.add_parser("list", help="List all 15 IronTools instruments.")
    p_list.add_argument("--stage", choices=STAGES, default=None, help="Filter by lifecycle stage.")
    p_list.add_argument("--json", action="store_true", help="Emit JSON output.")

    # doctor
    p_doc = sub.add_parser("doctor", help="Check Python, OS, optional extras, tool imports, and IronTrace.")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON report.")
    p_doc.add_argument("--strict", action="store_true", help="Exit 1 if any of the 15 tools is not installed.")

    # init
    p_init = sub.add_parser("init", help="Create .irontools/ workspace and starter irontools.toml.")
    p_init.add_argument("--dir", default=".", help="Target workspace directory (default: .).")
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing irontools.toml.")
    p_init.add_argument("--json", action="store_true", help="Emit JSON output.")

    # demo
    p_demo = sub.add_parser("demo", help="Run the end-to-end Observe->Test->Learn demo loop.")
    p_demo.add_argument("--json", action="store_true", help="Emit structured JSON summary.")
    p_demo.add_argument("--keep-dir", default=None, help="Keep demo traces and compiled artifacts in this directory.")

    # completions
    p_comp = sub.add_parser("completions", help="Emit shell completion scripts.")
    p_comp.add_argument("shell", choices=("bash", "zsh", "powershell"), help="Target shell.")

    # mcp
    p_mcp = sub.add_parser("mcp", help="Zero-dependency native MCP server and client config generator.")
    mcp_sub = p_mcp.add_subparsers(dest="mcp_cmd", required=True)
    p_mcp_serve = mcp_sub.add_parser("serve", help="Run the JSON-RPC 2.0 MCP server over stdio.")
    p_mcp_serve.add_argument("--workspace", default=None, help="Workspace directory for relative path resolution.")
    p_mcp_cfg = mcp_sub.add_parser("config", help="Print ready-to-paste MCP client configuration.")
    p_mcp_cfg.add_argument("--client", choices=MCP_CLIENTS, default="generic", help="Target MCP client.")
    p_mcp_cfg.add_argument("--workspace", default=None, help="Optional workspace path to embed in server args.")

    # verify-run
    p_vr = sub.add_parser("verify-run", help="Validate trace, cross-check claims, and cluster failures.")
    p_vr.add_argument("trace", help="Path to IronTrace .jsonl file.")
    p_vr.add_argument("--root", default=None, help="Workspace directory for evidence checks.")
    p_vr.add_argument("--spec", default=None, help="Optional objective JSON spec file.")
    p_vr.add_argument("--objective", default=None, help="Optional natural-language objective.")
    p_vr.add_argument("--claim", default=None, help="Optional agent claim text.")
    p_vr.add_argument("--out-dir", default=None, help="Optional output directory for HTML timeline and reports.")
    p_vr.add_argument(
        "--format",
        choices=("text", "json", "md", "sarif", "junit", "github-summary"),
        default=None,
        help="Output format (default from irontools.toml or 'text').",
    )
    p_vr.add_argument(
        "--fail-on-warnings",
        action="store_true",
        help="Treat validation or trace warnings as verification failures (also configurable in irontools.toml).",
    )

    # optimize-traces
    p_opt = sub.add_parser("optimize-traces", help="Distill LLM calls, compile skills, and compute ROI.")
    p_opt.add_argument("traces_dir", help="Directory of IronTrace .jsonl files (or a single .jsonl file).")
    p_opt.add_argument("--prices", default=None, help="Optional pricing table JSON path.")
    p_opt.add_argument("--decisions", default=None, help="Optional decision history CSV for decision-distiller.")
    p_opt.add_argument("--label", default=None, help="Target label column in --decisions CSV.")
    p_opt.add_argument("--out-dir", default=None, help="Optional directory to write distilled code, skill, and ROI reports.")
    p_opt.add_argument("--format", choices=("text", "json", "md"), default="text", help="Output format.")

    # context-pack
    p_cp = sub.add_parser("context-pack", help="Query code-indexer symbol graph and pack minimal context.")
    p_cp.add_argument("repo_dir", help="Repository directory to index.")
    p_cp.add_argument("--query", required=True, help="Search query or task description.")
    p_cp.add_argument("--symbol", default=None, help="Optional focal symbol name/qualname.")
    p_cp.add_argument("--budget", type=int, default=None, help="Token budget (default from irontools.toml or 4000).")
    p_cp.add_argument("--strategy", default=None, help="Selection strategy (default from irontools.toml or 'optimizer').")
    p_cp.add_argument("--format", choices=("text", "json", "md"), default="text", help="Output format.")

    # ui
    p_ui = sub.add_parser("ui", help="Launch the zero-dependency local Web Dashboard.")
    p_ui.add_argument("--dir", default=".", help="Workspace directory to browse (default: .).")
    p_ui.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1).")
    p_ui.add_argument("--port", type=int, default=None, help="Bind port (default: 8765).")
    p_ui.add_argument("--no-open", action="store_true", help="Do not open the default web browser automatically.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    ensure_tool_paths()
    args_list = list(sys.argv[1:] if argv is None else argv)

    # Seamless dispatch to any of the 15 tools before root argparse parses sub-flags
    dispatched = _extract_tool_dispatch(args_list)
    if dispatched is not None:
        spec, tool_argv = dispatched
        try:
            return _dispatch_tool(spec, tool_argv)
        except ToolUnavailableError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    parser = build_parser()
    try:
        ns = parser.parse_args(args_list)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return int(exc.code) if isinstance(exc.code, int) else 2

    config_commands = {"mcp", "verify-run", "optimize-traces", "context-pack", "ui"}
    cfg: dict[str, Any] = {}
    if ns.command in config_commands:
        try:
            cfg, _ = load_config(ns.config)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        if ns.command == "list":
            return cmd_list(ns)
        if ns.command == "doctor":
            return cmd_doctor(ns)
        if ns.command == "init":
            return cmd_init(ns)
        if ns.command == "demo":
            return cmd_demo(ns)
        if ns.command == "completions":
            return cmd_completions(ns)
        if ns.command == "mcp":
            return cmd_mcp(ns, cfg)
        if ns.command == "verify-run":
            return cmd_verify_run(ns, cfg)
        if ns.command == "optimize-traces":
            return cmd_optimize_traces(ns, cfg)
        if ns.command == "context-pack":
            return cmd_context_pack(ns, cfg)
        if ns.command == "ui":
            return cmd_ui(ns, cfg)
    except (PipelineInputError, ConfigError, ToolUnavailableError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    return 2
