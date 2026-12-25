"""Agent tool catalog: JSON-schema function definitions + a dispatcher.

Export formats: MCP (``{name, description, inputSchema}``) and OpenAI function tools
(``{type: "function", function: {name, description, parameters}}``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .collectors import COLLECTORS, DESCRIPTIONS, CollectContext, collect
from .diff import diff_snapshots
from .health import CHECK_TYPES, run_checks
from .query import Inspector, query_path
from .snapshot import build_snapshot, load_snapshot, save_snapshot, summarize


class ToolError(ValueError):
    pass


@dataclass
class ToolSession:
    """Defaults shared by tool calls (one per server / CLI invocation)."""

    root: Path = field(default_factory=Path.cwd)
    snapshot_path: Path | None = None
    mask_secrets: bool = True
    options: dict[str, Any] = field(default_factory=dict)

    def ctx(self, root: str | None = None) -> CollectContext:
        return CollectContext(root=Path(root).resolve() if root else self.root, mask_secrets=self.mask_secrets, options=dict(self.options))

    def inspector(self, args: dict[str, Any]) -> Inspector:
        snap_path = args.get("snapshot") or (str(self.snapshot_path) if self.snapshot_path else None)
        snap = load_snapshot(snap_path) if snap_path else None
        return Inspector(snapshot=snap, ctx=self.ctx(args.get("root")), live=snap is None)


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any], ToolSession], Any]

    def mcp(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema}

    def openai(self) -> dict[str, Any]:
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.input_schema}}


def _schema(props: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    s: dict[str, Any] = {"type": "object", "properties": props or {}, "additionalProperties": False}
    if required:
        s["required"] = required
    return s


SNAPSHOT_PROP = {"type": "string", "description": "Optional path to a saved snapshot to answer from instead of live state."}
ROOT_PROP = {"type": "string", "description": "Project root directory (defaults to the server's root)."}


# --------------------------------------------------------------------------- handlers


def _h_snapshot(args: dict[str, Any], s: ToolSession) -> Any:
    doc = build_snapshot(args.get("collectors"), ctx=s.ctx(args.get("root")))
    if args.get("save_to"):
        save_snapshot(doc, args["save_to"])
    if args.get("summary_only", True):
        return {"created": doc["created"], "saved_to": args.get("save_to"), "summary": summarize(doc)}
    return doc


def _h_collect(args: dict[str, Any], s: ToolSession) -> Any:
    return collect(args["collector"], s.ctx(args.get("root"))).to_dict()


def _h_port_owner(args: dict[str, Any], s: ToolSession) -> Any:
    return s.inspector(args).port_owner(int(args["port"]), args.get("protocol"))


def _h_listening_ports(args: dict[str, Any], s: ToolSession) -> Any:
    return s.inspector(args).listening_ports(args.get("protocol"))


def _h_service_status(args: dict[str, Any], s: ToolSession) -> Any:
    return s.inspector(args).service_status(args["name"])


def _h_package_info(args: dict[str, Any], s: ToolSession) -> Any:
    return s.inspector(args).package_info(args["name"], args.get("ecosystem"))


def _h_find_processes(args: dict[str, Any], s: ToolSession) -> Any:
    res = s.inspector(args).find_processes(args["pattern"], args.get("field", "any"))
    limit = int(args.get("limit", 50))
    return {"count": len(res), "processes": res[:limit]}


def _h_process_alive(args: dict[str, Any], s: ToolSession) -> Any:
    if args.get("pid") is None and not args.get("name"):
        raise ToolError("process_alive requires 'pid' or 'name'")
    return s.inspector(args).process_alive(pid=args.get("pid"), name=args.get("name"))


def _h_runtime_version(args: dict[str, Any], s: ToolSession) -> Any:
    insp = s.inspector(args)
    insp.ctx.options["runtimes"] = [args["name"]]
    return insp.runtime_version(args["name"])


def _h_env_var(args: dict[str, Any], s: ToolSession) -> Any:
    return s.inspector(args).env_var(args["name"])


def _h_git_status(args: dict[str, Any], s: ToolSession) -> Any:
    return s.inspector(args).git_status()


def _h_dependency_report(args: dict[str, Any], s: ToolSession) -> Any:
    insp = s.inspector(args)
    insp.ctx.options["include_installed"] = bool(args.get("include_installed", False))
    data = insp.data("dependencies") or {}
    if not args.get("include_installed", False):
        data = {k: v for k, v in data.items() if k != "installed"}
    return data


def _h_sqlite_schema(args: dict[str, Any], s: ToolSession) -> Any:
    return s.inspector(args).sqlite_schema(args["path"])


def _h_health_check(args: dict[str, Any], s: ToolSession) -> Any:
    return run_checks(args["checks"], s.inspector(args) if any(c.get("type") in ("process", "service") for c in args["checks"]) else None)


def _h_query(args: dict[str, Any], s: ToolSession) -> Any:
    insp = s.inspector(args)
    return {"expr": args["expr"], "result": insp.query(args["expr"])}


def _h_diff(args: dict[str, Any], s: ToolSession) -> Any:
    return diff_snapshots(load_snapshot(args["old"]), load_snapshot(args["new"]))


def _h_list_collectors(args: dict[str, Any], s: ToolSession) -> Any:
    return [{"name": n, "description": DESCRIPTIONS[n]} for n in COLLECTORS]


CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": list(CHECK_TYPES)},
        "label": {"type": "string"},
        "port": {"type": "integer"},
        "host": {"type": "string"},
        "url": {"type": "string"},
        "method": {"type": "string"},
        "status": {"type": "integer"},
        "contains": {"type": "string"},
        "path": {"type": "string"},
        "max_age": {"type": "number"},
        "min_size": {"type": "integer"},
        "name": {"type": "string"},
        "pid": {"type": "integer"},
        "min_count": {"type": "integer"},
        "argv": {"type": "array", "items": {"type": "string"}},
        "cwd": {"type": "string"},
        "exit_code": {"type": "integer"},
        "timeout": {"type": "number"},
    },
    "required": ["type"],
}

TOOLS: list[Tool] = [
    Tool("list_collectors", "List the available state collectors and what they report.", _schema(), _h_list_collectors),
    Tool(
        "snapshot",
        "Collect a full machine/project state snapshot (system, processes, ports, services, runtimes, env, databases, dependencies, git). Returns a summary unless summary_only=false.",
        _schema({
            "collectors": {"type": "array", "items": {"type": "string", "enum": list(COLLECTORS)}, "description": "Subset of collectors (default all)."},
            "root": ROOT_PROP,
            "save_to": {"type": "string", "description": "Write the full snapshot JSON to this path."},
            "summary_only": {"type": "boolean", "default": True},
        }),
        _h_snapshot,
    ),
    Tool(
        "collect",
        "Run one collector and return its full typed result.",
        _schema({"collector": {"type": "string", "enum": list(COLLECTORS)}, "root": ROOT_PROP}, ["collector"]),
        _h_collect,
    ),
    Tool(
        "port_owner",
        "Which process owns / listens on a TCP or UDP port? Returns in_use plus owning pid, process name and command line.",
        _schema({"port": {"type": "integer", "minimum": 0, "maximum": 65535}, "protocol": {"type": "string", "enum": ["tcp", "udp"]}, "snapshot": SNAPSHOT_PROP}, ["port"]),
        _h_port_owner,
    ),
    Tool(
        "listening_ports",
        "List all listening sockets with owning process.",
        _schema({"protocol": {"type": "string", "enum": ["tcp", "udp"]}, "snapshot": SNAPSHOT_PROP}),
        _h_listening_ports,
    ),
    Tool(
        "service_status",
        "Is an OS service (Windows service, systemd unit, launchd job) present and running? Name is matched exactly, then as a regex.",
        _schema({"name": {"type": "string"}, "snapshot": SNAPSHOT_PROP}, ["name"]),
        _h_service_status,
    ),
    Tool(
        "package_info",
        "Is a package installed, which version, is it declared in the project manifests, and does the installed version satisfy the declared spec?",
        _schema({"name": {"type": "string"}, "ecosystem": {"type": "string", "enum": ["python", "npm", "go", "cargo"]}, "root": ROOT_PROP, "snapshot": SNAPSHOT_PROP}, ["name"]),
        _h_package_info,
    ),
    Tool(
        "find_processes",
        "Find running processes whose name and/or command line match a regex.",
        _schema({
            "pattern": {"type": "string"},
            "field": {"type": "string", "enum": ["any", "name", "cmdline"], "default": "any"},
            "limit": {"type": "integer", "minimum": 1, "default": 50},
            "snapshot": SNAPSHOT_PROP,
        }, ["pattern"]),
        _h_find_processes,
    ),
    Tool(
        "process_alive",
        "Check whether a process (by pid or name regex) is alive.",
        _schema({"pid": {"type": "integer"}, "name": {"type": "string"}, "snapshot": SNAPSHOT_PROP}),
        _h_process_alive,
    ),
    Tool(
        "runtime_version",
        "Get the installed version and path of a runtime/tool (python, node, git, docker, java, go, dotnet, ...).",
        _schema({"name": {"type": "string"}, "snapshot": SNAPSHOT_PROP}, ["name"]),
        _h_runtime_version,
    ),
    Tool(
        "env_var",
        "Read an environment variable (secrets are masked).",
        _schema({"name": {"type": "string"}, "snapshot": SNAPSHOT_PROP}, ["name"]),
        _h_env_var,
    ),
    Tool(
        "git_status",
        "Git repository state: branch, head, dirty files, ahead/behind, last commit.",
        _schema({"root": ROOT_PROP, "snapshot": SNAPSHOT_PROP}),
        _h_git_status,
    ),
    Tool(
        "dependency_report",
        "Declared dependencies from manifests and lock files, and issues (missing, version mismatch, lock drift).",
        _schema({"root": ROOT_PROP, "include_installed": {"type": "boolean", "default": False}, "snapshot": SNAPSHOT_PROP}),
        _h_dependency_report,
    ),
    Tool(
        "sqlite_schema",
        "Introspect a SQLite database file read-only: tables, columns, indexes, row counts.",
        _schema({"path": {"type": "string"}, "snapshot": SNAPSHOT_PROP}, ["path"]),
        _h_sqlite_schema,
    ),
    Tool(
        "health_check",
        "Run health checks: port responds, HTTP status, file freshness, process alive, service running, command exit code.",
        _schema({"checks": {"type": "array", "items": CHECK_SCHEMA, "minItems": 1}, "snapshot": SNAPSHOT_PROP}, ["checks"]),
        _h_health_check,
    ),
    Tool(
        "query",
        "Evaluate a path query over the state, e.g. 'processes[name~\"python\"].pid' or 'network[port=5432]#count'.",
        _schema({"expr": {"type": "string"}, "snapshot": SNAPSHOT_PROP, "root": ROOT_PROP}, ["expr"]),
        _h_query,
    ),
    Tool(
        "diff_snapshots",
        "Diff two saved snapshots: started/exited processes, opened/closed ports, changed services, dependencies, git state.",
        _schema({"old": {"type": "string"}, "new": {"type": "string"}}, ["old", "new"]),
        _h_diff,
    ),
]

TOOL_MAP: dict[str, Tool] = {t.name: t for t in TOOLS}


# --------------------------------------------------------------------------- validation


_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def validate(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate *value* against the JSON-schema subset used in the catalog."""
    errors: list[str] = []
    t = schema.get("type")
    if t:
        ok = isinstance(value, _TYPES[t])
        if t in ("integer", "number") and isinstance(value, bool):
            ok = False
        if not ok:
            return [f"{path}: expected {t}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: needs at least {schema['minItems']} item(s)")
        if "items" in schema:
            for i, item in enumerate(value):
                errors.extend(validate(item, schema["items"], f"{path}[{i}]"))
    if isinstance(value, dict) and t == "object":
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required property {req!r}")
        for k, v in value.items():
            if k in props:
                errors.extend(validate(v, props[k], f"{path}.{k}"))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected property {k!r}")
    return errors


def call_tool(name: str, arguments: dict[str, Any] | None = None, session: ToolSession | None = None) -> Any:
    """Validate and dispatch a tool call. Raises :class:`ToolError` on bad input."""
    tool = TOOL_MAP.get(name)
    if tool is None:
        raise ToolError(f"unknown tool {name!r}")
    args = dict(arguments or {})
    errs = validate(args, tool.input_schema)
    if errs:
        raise ToolError("invalid arguments: " + "; ".join(errs))
    return tool.handler(args, session or ToolSession())


def catalog(fmt: str = "mcp") -> list[dict[str, Any]]:
    if fmt == "mcp":
        return [t.mcp() for t in TOOLS]
    if fmt == "openai":
        return [t.openai() for t in TOOLS]
    raise ToolError(f"unknown catalog format {fmt!r} (mcp|openai)")


__all__ = ["TOOLS", "Tool", "ToolError", "ToolSession", "call_tool", "catalog", "query_path", "validate"]
