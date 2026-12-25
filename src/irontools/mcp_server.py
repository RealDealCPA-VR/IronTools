"""Zero-dependency native MCP (Model Context Protocol) JSON-RPC 2.0 stdio server.

Supports BOTH newline-delimited JSON-RPC (MCP 2024-11-05+ stdio transport) and
``Content-Length:`` framed requests, responding in the caller's framing format.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import platform
import sys
import traceback
from pathlib import Path
from typing import Any, BinaryIO, Callable

from . import __version__
from .registry import (
    STAGES,
    TOOLS,
    check_tool_health,
    find_repo_root,
    import_tool,
)

PROTOCOL_VERSION = "2024-11-05"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_FALLBACK_IRONTRACE_SPEC = """# IronTrace v1 Specification (Summary)

One JSONL file = one agent run. Every line is a JSON object with required fields:
`v` (int = 1), `run_id` (str), `seq` (int, 0-based increasing), `ts` (float Unix epoch seconds),
`type` (str), and `data` (object), plus optional `span_id` and `parent_id`.

Core event types:
- `run_start`: goal, agent, inputs, env (optional)
- `decision`: thought, options (optional), chosen (optional)
- `llm_call`: model, prompt, response, tokens_in, tokens_out, latency_ms
- `tool_call`: tool, args, call_id
- `tool_result`: call_id, ok, output, error (optional), latency_ms
- `state_change`: key, before, after
- `observation`: source, content
- `error`: kind, message, traceback (optional), context (optional)
- `run_end`: status (success | failure | aborted), outcome, summary (optional)
"""


class McpParamError(ValueError):
    """Raised when an MCP request or tool argument fails parameter validation."""


class _MethodNotFound(Exception):
    pass


# ---------------------------------------------------------------------------
# MCP Tool Schema Catalog (all 16 safe read/verify/analyze tools)
# ---------------------------------------------------------------------------

MCP_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "irontools_doctor",
        "description": "Check Python version, OS, optional extras, and import health of all 15 IronTools instruments.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "flight_recorder_validate",
        "description": "Validate an IronTrace JSONL file against the IronTrace v1 schema.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to IronTrace .jsonl file."},
                "strict_types": {"type": "boolean", "description": "Treat unknown event types as errors.", "default": False},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "flight_recorder_timeline",
        "description": "Render an ASCII/Unicode timeline and summary statistics for an IronTrace run.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to IronTrace .jsonl file."},
                "max_depth": {"type": "integer", "description": "Optional maximum span depth."},
                "charset": {"type": "string", "enum": ["ascii", "unicode"], "default": "ascii"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "flight_recorder_diff",
        "description": "Diff two IronTrace runs to pinpoint behavioral, status, or tool-call divergences.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path_a": {"type": "string", "description": "Path to baseline IronTrace .jsonl file."},
                "path_b": {"type": "string", "description": "Path to comparison IronTrace .jsonl file."},
            },
            "required": ["path_a", "path_b"],
            "additionalProperties": False,
        },
    },
    {
        "name": "objective_verifier_check_trace",
        "description": "Cross-check an agent's IronTrace or claim text against independent workspace evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "trace": {"type": "string", "description": "Path to IronTrace .jsonl file."},
                "claim": {"type": "string", "description": "Optional agent claim text."},
                "objective": {"type": "string", "description": "Optional natural-language objective."},
                "spec": {"type": "string", "description": "Optional objective JSON spec path."},
                "root": {"type": "string", "description": "Workspace root directory for evidence checks."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "objective_verifier_verify",
        "description": "Verify an objective specification file or natural-language objective against workspace evidence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {"type": "string", "description": "Path to objective spec JSON file."},
                "text": {"type": "string", "description": "Natural-language objective to compile and verify."},
                "root": {"type": "string", "description": "Workspace root directory for relative paths."},
                "trace": {"type": "string", "description": "Optional IronTrace path for trace checks."},
                "db": {"type": "string", "description": "Optional SQLite DB path for table checks."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "code_indexer_search",
        "description": "Index a Python/JS/TS repository in memory and run hybrid lexical + vector symbol search.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Path to repository directory."},
                "query": {"type": "string", "description": "Search query string."},
                "limit": {"type": "integer", "description": "Max hits to return.", "default": 10},
                "lang": {"type": "string", "description": "Optional language filter (python, js, ts)."},
                "kind": {"type": "string", "description": "Optional symbol kind filter (function, class, method)."},
            },
            "required": ["repo", "query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "code_indexer_cycles",
        "description": "Detect import cycles (Tarjan strongly connected components) in a repository.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Path to repository directory."},
            },
            "required": ["repo"],
            "additionalProperties": False,
        },
    },
    {
        "name": "code_indexer_impact",
        "description": "Compute blast-radius impact (affected symbols, dependent modules, tests) for a symbol.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Path to repository directory."},
                "symbol": {"type": "string", "description": "Symbol name or qualname to analyze."},
                "depth": {"type": "integer", "description": "Traversal depth.", "default": 5},
            },
            "required": ["repo", "symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "state_inspector_snapshot",
        "description": "Capture a structured snapshot of system, runtimes, git, dependencies, or services.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "collectors": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Collectors to run (e.g. ['system', 'runtimes', 'git']).",
                },
                "root": {"type": "string", "description": "Project root directory.", "default": "."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "state_inspector_diff",
        "description": "Diff two saved Universal State Inspector snapshot JSON files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "old_path": {"type": "string", "description": "Path to older snapshot JSON file."},
                "new_path": {"type": "string", "description": "Path to newer snapshot JSON file."},
            },
            "required": ["old_path", "new_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "context_optimizer_pack",
        "description": "Select and compress the minimal sufficient context for a task under a token budget.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Task description or query."},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "File or directory paths to load context from.",
                },
                "texts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "text": {"type": "string"},
                            "lang": {"type": "string"},
                        },
                        "required": ["text"],
                    },
                    "description": "Inline text snippets to pack instead of/in addition to paths.",
                },
                "budget": {"type": "integer", "description": "Maximum token budget.", "default": 2000},
                "strategy": {"type": "string", "default": "optimizer"},
                "mode": {"type": "string", "enum": ["budget", "minimal"], "default": "budget"},
            },
            "required": ["task"],
            "additionalProperties": False,
        },
    },
    {
        "name": "knowledge_compiler_compile",
        "description": "Compile technical documentation files/directories into validated procedures and MCP tool definitions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Doc files or directories to compile.",
                },
                "export_mcp": {"type": "boolean", "description": "Include compiled MCP tool schemas.", "default": True},
            },
            "required": ["paths"],
            "additionalProperties": False,
        },
    },
    {
        "name": "gui_mapper_export_tools",
        "description": "Parse a UI document (HTML or accessibility JSON) and export MCP or OpenAI action tools.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to HTML or accessibility JSON file."},
                "format": {"type": "string", "enum": ["mcp", "openai"], "default": "mcp"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workflow_distiller_analyze",
        "description": "Analyze IronTrace runs to find deterministic LLM calls replaceable with Python code and calculate ROI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Trace files or directories of .jsonl traces.",
                },
                "prices": {"type": "string", "description": "Optional pricing table JSON path."},
                "min_examples": {"type": "integer", "default": 2},
                "threshold": {"type": "number", "default": 1.0},
            },
            "required": ["paths"],
            "additionalProperties": False,
        },
    },
    {
        "name": "exception_engine_analyze",
        "description": "Extract, fingerprint, cluster, and generate remediation runbooks for failures in logs, tracebacks, or IronTrace runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to log, traceback, JSON error file, or IronTrace JSONL."},
                "format": {"type": "string", "default": "auto"},
                "include_runbooks": {"type": "boolean", "default": True},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
]

MCP_RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "irontools://catalog",
        "name": "IronTools Catalog",
        "description": "Catalog of all 15 IronTools instruments grouped by stage (observe, prepare, test, learn) with live health.",
        "mimeType": "application/json",
    },
    {
        "uri": "irontools://irontrace-spec",
        "name": "IronTrace Format Specification",
        "description": "Specification of the IronTrace v1 JSONL agent run format shared across IronTools.",
        "mimeType": "text/markdown",
    },
]


# ---------------------------------------------------------------------------
# Server implementation
# ---------------------------------------------------------------------------

class IronToolsMcpServer:
    """Stdlib-only JSON-RPC 2.0 MCP server exposing IronTools tools and resources."""

    def __init__(self, workspace: str | Path | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve() if workspace else Path.cwd().resolve()
        self.initialized = False
        self.shutdown_requested = False
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "irontools_doctor": self._tool_doctor,
            "flight_recorder_validate": self._tool_fr_validate,
            "flight_recorder_timeline": self._tool_fr_timeline,
            "flight_recorder_diff": self._tool_fr_diff,
            "objective_verifier_check_trace": self._tool_ov_check_trace,
            "objective_verifier_verify": self._tool_ov_verify,
            "code_indexer_search": self._tool_ci_search,
            "code_indexer_cycles": self._tool_ci_cycles,
            "code_indexer_impact": self._tool_ci_impact,
            "state_inspector_snapshot": self._tool_si_snapshot,
            "state_inspector_diff": self._tool_si_diff,
            "context_optimizer_pack": self._tool_co_pack,
            "knowledge_compiler_compile": self._tool_kc_compile,
            "gui_mapper_export_tools": self._tool_gm_export_tools,
            "workflow_distiller_analyze": self._tool_wd_analyze,
            "exception_engine_analyze": self._tool_ee_analyze,
        }

    def _resolve_path(self, raw: str) -> Path:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = self.workspace / p
        return p.resolve()

    @staticmethod
    def _req_str(args: dict[str, Any], key: str) -> str:
        val = args.get(key)
        if not isinstance(val, str) or not val.strip():
            raise McpParamError(f"missing or invalid string argument {key!r}")
        return val

    @staticmethod
    def _opt_int(
        args: dict[str, Any],
        key: str,
        default: int | None,
        *,
        min_value: int | None = None,
    ) -> int | None:
        if key not in args or args[key] is None:
            return default
        val = args[key]
        if isinstance(val, bool) or not isinstance(val, int):
            raise McpParamError(f"{key!r} must be an integer")
        if min_value is not None and val < min_value:
            raise McpParamError(f"{key!r} must be >= {min_value}")
        return val

    @staticmethod
    def _opt_float(
        args: dict[str, Any],
        key: str,
        default: float,
        *,
        min_value: float | None = None,
        max_value: float | None = None,
    ) -> float:
        if key not in args or args[key] is None:
            return default
        val = args[key]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise McpParamError(f"{key!r} must be a number")
        fval = float(val)
        if min_value is not None and fval < min_value:
            raise McpParamError(f"{key!r} must be >= {min_value}")
        if max_value is not None and fval > max_value:
            raise McpParamError(f"{key!r} must be <= {max_value}")
        return fval

    @staticmethod
    def _error(id_: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        return {"jsonrpc": "2.0", "id": id_, "error": err}

    @staticmethod
    def _result(id_: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": id_, "result": result}

    # --- JSON-RPC dispatch -------------------------------------------------

    def handle_message(self, msg: Any) -> Any:
        if isinstance(msg, list):
            if not msg:
                return self._error(None, INVALID_REQUEST, "empty batch")
            responses = [r for r in (self.handle_one(item) for item in msg) if r is not None]
            return responses or None
        return self.handle_one(msg)

    def handle_one(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            req_id = msg.get("id") if isinstance(msg, dict) else None
            return self._error(req_id, INVALID_REQUEST, "invalid JSON-RPC 2.0 request")

        is_notification = "id" not in msg
        req_id = msg.get("id")
        method = msg["method"]
        raw_params = msg.get("params")
        params = {} if raw_params is None else raw_params
        if not isinstance(params, dict):
            return None if is_notification else self._error(req_id, INVALID_PARAMS, "'params' must be an object")

        try:
            result = self.dispatch(method, params)
        except _MethodNotFound:
            return None if is_notification else self._error(req_id, METHOD_NOT_FOUND, f"method not found: {method}")
        except McpParamError as exc:
            return None if is_notification else self._error(req_id, INVALID_PARAMS, str(exc))
        except Exception as exc:  # noqa: BLE001
            return None if is_notification else self._error(
                req_id,
                INTERNAL_ERROR,
                f"{type(exc).__name__}: {exc}",
                traceback.format_exc(limit=3),
            )
        return None if is_notification else self._result(req_id, result)

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "initialize":
            self.initialized = True
            client_proto = params.get("protocolVersion")
            proto = client_proto if isinstance(client_proto, str) and client_proto else PROTOCOL_VERSION
            return {
                "protocolVersion": proto,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {"name": "irontools", "version": __version__},
                "instructions": (
                    "IronTools MCP server: validate/diff IronTrace runs, cross-check agent claims, "
                    "search/analyze code graphs, pack token-budgeted context, distill LLM workflows, "
                    "compile docs/UI schemas, inspect state, and cluster exceptions."
                ),
            }
        if method in ("notifications/initialized", "initialized"):
            return None
        if method == "ping":
            return {}
        if method == "shutdown":
            self.shutdown_requested = True
            return {}
        if method == "tools/list":
            return {"tools": MCP_TOOL_DEFINITIONS}
        if method == "tools/call":
            return self._handle_tools_call(params)
        if method == "resources/list":
            return {"resources": MCP_RESOURCES}
        if method == "resources/read":
            return self._handle_resources_read(params)
        raise _MethodNotFound(method)

    def _handle_tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise McpParamError("tools/call requires string 'name'")
        handler = self._handlers.get(name)
        if handler is None:
            raise McpParamError(f"unknown tool: {name!r}")
        raw_args = params.get("arguments")
        args = {} if raw_args is None else raw_args
        if not isinstance(args, dict):
            raise McpParamError("tools/call 'arguments' must be an object")
        try:
            payload = handler(args)
        except McpParamError as exc:
            return {
                "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, indent=2)}],
                "isError": True,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"error": f"{type(exc).__name__}: {exc}"}, indent=2),
                    }
                ],
                "isError": True,
            }
        text = json.dumps(payload, indent=2, default=str, ensure_ascii=False)
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": payload,
            "isError": False,
        }

    def _handle_resources_read(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise McpParamError("resources/read requires string 'uri'")
        if uri == "irontools://catalog":
            catalog_data = {
                "version": __version__,
                "stages": list(STAGES),
                "tools": [
                    {**spec.to_dict(), "health": check_tool_health(spec)}
                    for spec in TOOLS
                ],
            }
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(catalog_data, indent=2, ensure_ascii=False),
                    }
                ]
            }
        if uri == "irontools://irontrace-spec":
            repo_root = find_repo_root(self.workspace)
            spec_text = _FALLBACK_IRONTRACE_SPEC
            if repo_root is not None:
                spec_path = repo_root / "docs" / "IRONTRACE.md"
                if spec_path.is_file():
                    spec_text = spec_path.read_text(encoding="utf-8")
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "text/markdown",
                        "text": spec_text,
                    }
                ]
            }
        raise McpParamError(f"unknown resource URI: {uri!r}")

    # --- Tool Handlers (all 16) --------------------------------------------

    def _tool_doctor(self, args: dict[str, Any]) -> dict[str, Any]:
        del args
        health = [check_tool_health(t) for t in TOOLS]
        healthy = sum(1 for h in health if h["status"] == "ok")
        return {
            "irontools_version": __version__,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "workspace": str(self.workspace),
            "tools_healthy": healthy,
            "tools_total": len(TOOLS),
            "tools": health,
        }

    def _tool_fr_validate(self, args: dict[str, Any]) -> dict[str, Any]:
        fr = import_tool("flight-recorder")
        path = self._resolve_path(self._req_str(args, "path"))
        if not path.is_file():
            raise FileNotFoundError(f"trace file not found: {path}")
        strict = bool(args.get("strict_types", False))
        return fr.validate_file(path, strict_types=strict).to_dict()

    def _tool_fr_timeline(self, args: dict[str, Any]) -> dict[str, Any]:
        fr = import_tool("flight-recorder")
        path = self._resolve_path(self._req_str(args, "path"))
        if not path.is_file():
            raise FileNotFoundError(f"trace file not found: {path}")
        max_depth = self._opt_int(args, "max_depth", None, min_value=0)
        charset = str(args.get("charset", "ascii"))
        if charset not in ("ascii", "unicode"):
            raise McpParamError("'charset' must be 'ascii' or 'unicode'")
        run = fr.load_run(path)
        return {
            "path": str(path),
            "run_id": run.run_id,
            "goal": run.goal,
            "status": run.status,
            "stats": fr.run_stats(run),
            "timeline": fr.render_timeline(run, charset=charset, max_depth=max_depth, color=False),
        }

    def _tool_fr_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        fr = import_tool("flight-recorder")
        path_a = self._resolve_path(self._req_str(args, "path_a"))
        path_b = self._resolve_path(self._req_str(args, "path_b"))
        if not path_a.is_file():
            raise FileNotFoundError(f"trace file not found: {path_a}")
        if not path_b.is_file():
            raise FileNotFoundError(f"trace file not found: {path_b}")
        diff = fr.diff_runs(fr.load_run(path_a), fr.load_run(path_b))
        out = diff.to_dict()
        out["rendered"] = diff.render()
        return out

    def _tool_ov_check_trace(self, args: dict[str, Any]) -> dict[str, Any]:
        ov = import_tool("objective-verifier")
        trace_raw = args.get("trace")
        claim = args.get("claim")
        if not trace_raw and not claim:
            raise McpParamError("requires at least one of 'trace' or 'claim'")
        trace_path = self._resolve_path(str(trace_raw)) if trace_raw else None
        if trace_path is not None and not trace_path.is_file():
            raise FileNotFoundError(f"trace file not found: {trace_path}")
        root_raw = args.get("root")
        root_path = self._resolve_path(str(root_raw)) if root_raw else self.workspace
        obj: Any = None
        if args.get("spec"):
            spec_path = self._resolve_path(str(args["spec"]))
            obj = ov.load_objective(spec_path, root=root_path)
        elif args.get("objective"):
            obj = str(args["objective"])
        res = ov.cross_check(
            claim_text=str(claim) if claim is not None else None,
            trace=trace_path,
            objective=obj,
            root=root_path,
            allow_python=False,
        )
        return res.to_dict()

    def _tool_ov_verify(self, args: dict[str, Any]) -> dict[str, Any]:
        ov = import_tool("objective-verifier")
        spec_raw = args.get("spec")
        text_raw = args.get("text")
        if bool(spec_raw) == bool(text_raw):
            raise McpParamError("provide exactly one of 'spec' or 'text'")
        root_raw = args.get("root")
        root_path = self._resolve_path(str(root_raw)) if root_raw else self.workspace
        trace_str = str(self._resolve_path(str(args["trace"]))) if args.get("trace") else None
        db_str = str(self._resolve_path(str(args["db"]))) if args.get("db") else None
        if spec_raw:
            obj = ov.load_objective(self._resolve_path(str(spec_raw)), root=root_path)
            if trace_str:
                obj.vars.setdefault("trace", trace_str)
            if db_str:
                obj.vars.setdefault("db", db_str)
        else:
            compiled = ov.compile_objective(str(text_raw), db=db_str, trace=trace_str, root=root_path)
            obj = compiled.objective
        res = ov.verify(obj, root=root_path, allow_python=False)
        return res.to_dict()

    def _tool_ci_search(self, args: dict[str, Any]) -> dict[str, Any]:
        ci = import_tool("code-indexer")
        repo = self._resolve_path(self._req_str(args, "repo"))
        query = self._req_str(args, "query")
        if not repo.is_dir():
            raise FileNotFoundError(f"repository directory not found: {repo}")
        limit = self._opt_int(args, "limit", 10, min_value=1)
        assert limit is not None
        lang = str(args["lang"]) if args.get("lang") else None
        kinds = [str(args["kind"])] if args.get("kind") else None
        idx = ci.CodeIndex(":memory:")
        try:
            stats = idx.index([repo])
            hits = ci.Searcher(idx).search(query, limit=limit, kinds=kinds, lang=lang)
            return {
                "repo": str(repo),
                "query": query,
                "symbols_indexed": stats.symbols,
                "hits": [h.to_dict() for h in hits],
            }
        finally:
            idx.close()

    def _tool_ci_cycles(self, args: dict[str, Any]) -> dict[str, Any]:
        ci = import_tool("code-indexer")
        repo = self._resolve_path(self._req_str(args, "repo"))
        if not repo.is_dir():
            raise FileNotFoundError(f"repository directory not found: {repo}")
        idx = ci.CodeIndex(":memory:")
        try:
            stats = idx.index([repo])
            cycles = ci.Graph(idx).cycles()
            return {
                "repo": str(repo),
                "files_indexed": stats.added + stats.updated + stats.unchanged,
                "cycle_count": len(cycles),
                "cycles": [[m.to_dict() for m in comp] for comp in cycles],
            }
        finally:
            idx.close()

    def _tool_ci_impact(self, args: dict[str, Any]) -> dict[str, Any]:
        ci = import_tool("code-indexer")
        repo = self._resolve_path(self._req_str(args, "repo"))
        symbol = self._req_str(args, "symbol")
        depth = self._opt_int(args, "depth", 5, min_value=0)
        assert depth is not None
        if not repo.is_dir():
            raise FileNotFoundError(f"repository directory not found: {repo}")
        idx = ci.CodeIndex(":memory:")
        try:
            idx.index([repo])
            g = ci.Graph(idx)
            matched = g.find(symbol)
            if not matched:
                return {
                    "repo": str(repo),
                    "symbol": symbol,
                    "matched": [],
                    "impact": {"symbols": [], "modules": [], "dependents": [], "tests": []},
                }
            sym_ids = [s.id for s in matched]
            return {
                "repo": str(repo),
                "symbol": symbol,
                "matched": [s.to_dict() for s in matched],
                "impact": g.impact(sym_ids=sym_ids, depth=depth),
            }
        finally:
            idx.close()

    def _tool_si_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        si = import_tool("state-inspector")
        collectors = args.get("collectors")
        if collectors is None:
            collectors = ["system", "runtimes", "git"]
        elif not isinstance(collectors, list) or not all(isinstance(c, str) for c in collectors):
            raise McpParamError("'collectors' must be a list of strings")
        root = self._resolve_path(str(args.get("root", ".")))
        snap = si.build_snapshot(collectors=collectors, root=root)
        return {"summary": si.summarize(snap), "snapshot": snap}

    def _tool_si_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        si = import_tool("state-inspector")
        old_path = self._resolve_path(self._req_str(args, "old_path"))
        new_path = self._resolve_path(self._req_str(args, "new_path"))
        old_doc = si.load_snapshot(old_path)
        new_doc = si.load_snapshot(new_path)
        return si.diff_snapshots(old_doc, new_doc)

    def _tool_co_pack(self, args: dict[str, Any]) -> dict[str, Any]:
        co = import_tool("context-optimizer")
        task = self._req_str(args, "task")
        budget = self._opt_int(args, "budget", 2000, min_value=1)
        assert budget is not None
        strategy = str(args.get("strategy", "optimizer"))
        mode = str(args.get("mode", "budget"))
        sources: list[Any] = []
        paths_arg = args.get("paths")
        if paths_arg:
            if not isinstance(paths_arg, list):
                raise McpParamError("'paths' must be an array of path strings")
            resolved = [self._resolve_path(str(p)) for p in paths_arg]
            sources.extend(co.load_sources(resolved, base=self.workspace))
        texts_arg = args.get("texts")
        if texts_arg:
            if not isinstance(texts_arg, list):
                raise McpParamError("'texts' must be an array of {text, path?, lang?} objects")
            for idx_i, item in enumerate(texts_arg):
                if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                    raise McpParamError("each entry in 'texts' must be an object with string 'text'")
                sources.append(
                    co.source_from_text(
                        item["text"],
                        path=str(item.get("path") or f"<snippet-{idx_i + 1}>"),
                        lang=str(item.get("lang") or ""),
                        order=len(sources),
                    )
                )
        if not sources:
            raise McpParamError("provide at least one source via 'paths' or 'texts'")
        opt = co.ContextOptimizer()
        sel = opt.optimize(task, sources, budget=budget, mode=mode, strategy=strategy)
        return {
            "task": task,
            "budget": budget,
            "strategy": sel.strategy,
            "tokens_used": sel.tokens_used,
            "total_tokens": sel.total_tokens,
            "chunks_selected": len(sel.chunks),
            "packed": opt.pack(sel, header=True),
        }

    def _tool_kc_compile(self, args: dict[str, Any]) -> dict[str, Any]:
        kc = import_tool("knowledge-compiler")
        raw_paths = args.get("paths")
        if not isinstance(raw_paths, list) or not raw_paths:
            raise McpParamError("'paths' must be a non-empty array of strings")
        resolved = [self._resolve_path(str(p)) for p in raw_paths]
        bundle = kc.compile_paths(resolved)
        report = kc.validate_bundle(bundle)
        out: dict[str, Any] = {
            "sources": list(bundle.sources),
            "procedures_count": len(bundle.procedures),
            "tools_count": len(bundle.tools),
            "validation": report.to_dict(),
            "procedures": [{"id": p.id, "title": p.title, "steps": len(p.steps)} for p in bundle.procedures],
        }
        if bool(args.get("export_mcp", True)):
            out["mcp"] = kc.to_mcp(bundle)
        return out

    def _tool_gm_export_tools(self, args: dict[str, Any]) -> dict[str, Any]:
        gm = import_tool("gui-mapper")
        path = self._resolve_path(self._req_str(args, "path"))
        if not path.is_file():
            raise FileNotFoundError(f"UI document not found: {path}")
        fmt = str(args.get("format", "mcp")).lower()
        if fmt not in ("mcp", "openai"):
            raise McpParamError("'format' must be 'mcp' or 'openai'")
        tree = gm.load_tree(path)
        iface = gm.synthesize_interface(tree)
        tools = gm.to_mcp_tools(iface) if fmt == "mcp" else gm.to_openai_tools(iface)
        return {"path": str(path), "format": fmt, "count": len(tools), "tools": tools}

    def _tool_wd_analyze(self, args: dict[str, Any]) -> dict[str, Any]:
        wd = import_tool("workflow-distiller")
        raw_paths = args.get("paths")
        if not isinstance(raw_paths, list) or not raw_paths:
            raise McpParamError("'paths' must be a non-empty array of trace paths")
        resolved = [self._resolve_path(str(p)) for p in raw_paths]
        prices = self._resolve_path(str(args["prices"])) if args.get("prices") else None
        threshold = self._opt_float(args, "threshold", 1.0, min_value=0.0, max_value=1.0)
        min_examples = self._opt_int(args, "min_examples", 2, min_value=1)
        assert min_examples is not None
        settings = wd.Settings(
            threshold=threshold,
            min_examples=min_examples,
        )
        plan = wd.analyze(resolved, settings=settings, prices_path=prices)
        return plan.to_dict()

    def _tool_ee_analyze(self, args: dict[str, Any]) -> dict[str, Any]:
        ee = import_tool("exception-engine")
        path = self._resolve_path(self._req_str(args, "path"))
        if not path.is_file():
            raise FileNotFoundError(f"file not found: {path}")
        fmt = str(args.get("format", "auto"))
        include_runbooks = bool(args.get("include_runbooks", True))
        events = ee.parse_file(path, fmt=fmt)
        store = ee.Store(":memory:")
        try:
            store.add(events)
            clusters: list[dict[str, Any]] = []
            for c in store.clusters():
                cd = c.to_dict()
                if include_runbooks:
                    cd["runbook"] = ee.build_runbook(c).to_dict()
                clusters.append(cd)
        finally:
            store.close()
        return {
            "path": str(path),
            "total_events": len(events),
            "cluster_count": len(clusters),
            "clusters": clusters,
        }

    # --- Dual-framing stdio transport --------------------------------------

    @staticmethod
    def _read_exact(stream: BinaryIO, n: int) -> bytes | None:
        """Read exactly ``n`` bytes from ``stream`` across partial reads, or return None on EOF."""
        chunks: list[bytes] = []
        remaining = n
        while remaining > 0:
            chunk = stream.read(remaining)
            if not chunk:
                return None
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    @classmethod
    def _read_next_frame(cls, stream: BinaryIO) -> tuple[str, bool] | None:
        """Read one JSON-RPC message from ``stream``.

        Returns ``(payload_text, is_content_length_framed)`` or ``None`` on EOF.
        """
        while True:
            raw_line = stream.readline()
            if not raw_line:
                return None
            stripped = raw_line.strip()
            if not stripped:
                continue

            # Only trigger HTTP-style header framing for actual Content-Length / Content-Type headers
            lower_stripped = stripped.lower()
            if lower_stripped.startswith((b"content-length:", b"content-type:")):
                headers: dict[str, str] = {}
                line = raw_line
                while True:
                    decoded = line.decode("ascii", errors="replace").strip()
                    if not decoded:
                        break
                    if ":" in decoded:
                        k, v = decoded.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                    line = stream.readline()
                    if not line:
                        return None
                length_str = headers.get("content-length")
                if length_str is None:
                    return ("", True)
                try:
                    length = int(length_str)
                except ValueError:
                    return ("", True)
                if length < 0:
                    return ("", True)
                body = cls._read_exact(stream, length)
                if body is None:
                    return None
                return (body.decode("utf-8", errors="replace"), True)

            # Newline-delimited JSON-RPC
            return (stripped.decode("utf-8", errors="replace"), False)

    @staticmethod
    def _write_frame(stream: BinaryIO, payload: Any, *, framed: bool) -> None:
        raw = json.dumps(payload, default=str, ensure_ascii=False).encode("utf-8")
        if framed:
            header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
            stream.write(header + raw)
        else:
            stream.write(raw + b"\n")
        stream.flush()

    def serve(self, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> int:
        in_stream: BinaryIO = stdin if stdin is not None else sys.stdin.buffer
        out_stream: BinaryIO = stdout if stdout is not None else sys.stdout.buffer

        while True:
            frame = self._read_next_frame(in_stream)
            if frame is None:
                break
            payload_text, framed = frame
            try:
                msg = json.loads(payload_text)
            except ValueError as exc:
                self._write_frame(
                    out_stream,
                    self._error(None, PARSE_ERROR, f"parse error: {exc}"),
                    framed=framed,
                )
                continue
            with contextlib.redirect_stdout(sys.stderr):
                resp = self.handle_message(msg)
            if resp is not None:
                self._write_frame(out_stream, resp, framed=framed)
            if self.shutdown_requested:
                break
        return 0


# ---------------------------------------------------------------------------
# Client config generator (`irontools mcp config --client ...`)
# ---------------------------------------------------------------------------

MCP_CLIENTS: tuple[str, ...] = ("claude-code", "cursor", "codex", "antigravity", "generic")


def render_mcp_config(
    client: str = "generic",
    *,
    workspace: str | Path | None = None,
    command: str = "irontools",
) -> str:
    """Emit ready-to-paste MCP client configuration (JSON or TOML)."""
    client_norm = client.strip().lower()
    if client_norm not in MCP_CLIENTS:
        raise ValueError(f"unknown MCP client {client!r}; expected one of: {', '.join(MCP_CLIENTS)}")

    args = ["mcp", "serve"]
    if workspace is not None:
        args.extend(["--workspace", str(Path(workspace).expanduser().resolve())])

    if client_norm == "codex":
        escaped_args = ", ".join(json.dumps(a) for a in args)
        return (
            "# Add to ~/.codex/config.toml\n"
            "[mcp_servers.irontools]\n"
            f"command = {json.dumps(command)}\n"
            f"args = [{escaped_args}]\n"
        )

    if client_norm == "generic":
        doc: dict[str, Any] = {
            "name": "irontools",
            "transport": "stdio",
            "command": command,
            "args": args,
        }
        return json.dumps(doc, indent=2) + "\n"

    # claude-code, cursor, antigravity all use the standard mcpServers JSON object
    server_entry: dict[str, Any] = {
        "command": command,
        "args": args,
    }
    if client_norm == "claude-code":
        server_entry["type"] = "stdio"
    doc = {"mcpServers": {"irontools": server_entry}}
    return json.dumps(doc, indent=2) + "\n"


def serve_stdio(workspace: str | Path | None = None) -> int:
    """Start the IronTools MCP stdio server."""
    return IronToolsMcpServer(workspace=workspace).serve()


def main(argv: list[str] | None = None) -> int:
    """Standalone entry point for ``irontools-mcp``."""
    parser = argparse.ArgumentParser(
        prog="irontools-mcp",
        description="Zero-dependency IronTools MCP JSON-RPC 2.0 stdio server.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--workspace",
        default=".",
        help="Workspace directory used to resolve relative paths (default: current directory).",
    )
    args = parser.parse_args(argv)
    return serve_stdio(workspace=args.workspace)


def _in_memory_roundtrip(server: IronToolsMcpServer, raw_bytes: bytes) -> bytes:
    """Helper for testing binary framing cleanly."""
    in_buf = io.BytesIO(raw_bytes)
    out_buf = io.BytesIO()
    server.serve(stdin=in_buf, stdout=out_buf)
    return out_buf.getvalue()
