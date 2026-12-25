"""Stdio JSON-RPC 2.0 server exposing the tool catalog (MCP-style ``tools/list`` / ``tools/call``).

Transport: one JSON message per line on stdin, one response per line on stdout.
Supports batches, notifications (no ``id`` → no response), ``initialize``, ``ping``,
``tools/list``, ``tools/call`` and ``shutdown``.
"""

from __future__ import annotations

import json
import sys
import traceback
from typing import IO, Any

from . import __version__
from .tools import ToolError, ToolSession, call_tool, catalog

PROTOCOL_VERSION = "2024-11-05"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class JsonRpcServer:
    def __init__(self, session: ToolSession | None = None) -> None:
        self.session = session or ToolSession()
        self.initialized = False
        self.shutdown_requested = False

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _error(id_: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        return {"jsonrpc": "2.0", "id": id_, "error": err}

    @staticmethod
    def _result(id_: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": id_, "result": result}

    # ------------------------------------------------------------------ dispatch
    def handle_line(self, line: str) -> str | None:
        line = line.strip()
        if not line:
            return None
        try:
            msg = json.loads(line)
        except ValueError as exc:
            return json.dumps(self._error(None, PARSE_ERROR, f"parse error: {exc}"))
        resp = self.handle(msg)
        return json.dumps(resp, default=str) if resp is not None else None

    def handle(self, msg: Any) -> Any:
        if isinstance(msg, list):
            if not msg:
                return self._error(None, INVALID_REQUEST, "empty batch")
            out = [r for r in (self.handle_one(m) for m in msg) if r is not None]
            return out or None
        return self.handle_one(msg)

    def handle_one(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return self._error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "invalid request")
        is_notification = "id" not in msg
        id_ = msg.get("id")
        method = msg["method"]
        raw_params = msg.get("params")
        params = {} if raw_params is None else raw_params
        if not isinstance(params, dict):
            return None if is_notification else self._error(id_, INVALID_PARAMS, "params must be an object")
        try:
            result = self.dispatch(method, params)
        except _MethodNotFound:
            return None if is_notification else self._error(id_, METHOD_NOT_FOUND, f"method not found: {method}")
        except ToolError as exc:
            return None if is_notification else self._error(id_, INVALID_PARAMS, str(exc))
        except Exception as exc:  # noqa: BLE001
            return None if is_notification else self._error(id_, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}",
                                                            traceback.format_exc(limit=3))
        return None if is_notification else self._result(id_, result)

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "initialize":
            self.initialized = True
            return {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "serverInfo": {"name": "irontools-state-inspector", "version": __version__},
                "capabilities": {"tools": {"listChanged": False}},
                "instructions": "Ask about processes, ports, services, runtimes, env, databases, dependencies and git state.",
            }
        if method in ("notifications/initialized", "initialized"):
            return None
        if method == "ping":
            return {}
        if method == "tools/list":
            fmt = params.get("format", "mcp")
            return {"tools": catalog(fmt)}
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str):
                raise ToolError("tools/call requires 'name'")
            raw_args = params.get("arguments")
            args = {} if raw_args is None else raw_args
            if not isinstance(args, dict):
                raise ToolError("'arguments' must be an object")
            try:
                result = call_tool(name, args, self.session)
            except ToolError:
                raise
            except Exception as exc:  # noqa: BLE001 - tool failures are reported in-band (MCP style)
                return {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True}
            text = json.dumps(result, indent=None, default=str)
            return {"content": [{"type": "text", "text": text}], "structuredContent": result if isinstance(result, dict) else {"result": result}, "isError": False}
        if method == "shutdown":
            self.shutdown_requested = True
            return {}
        raise _MethodNotFound(method)

    def serve(self, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
        if stdin is None:
            stdin = sys.stdin
            try:
                stdin.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
            except (AttributeError, ValueError):
                pass
        stdout = stdout or sys.stdout
        for line in stdin:
            resp = self.handle_line(line)
            if resp is not None:
                stdout.write(resp + "\n")
                stdout.flush()
            if self.shutdown_requested:
                break
        return 0


class _MethodNotFound(Exception):
    pass


def serve(session: ToolSession | None = None, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
    return JsonRpcServer(session).serve(stdin, stdout)
