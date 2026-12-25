"""Offline tests for the stdlib Chrome DevTools Protocol (CDP) adapter and RFC 6455 WebSocket client."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from gui_mapper import (
    CDPAdapter,
    CaptureError,
    capture_cdp,
    detect_format,
    generate_selectors,
    load_tree,
    parse_cdp_ax_tree,
    resolve,
    synthesize_interface,
    to_mcp_tools,
)
from gui_mapper.adapters.cdp import (
    WebSocketClient,
    _compute_accept_key,
    _dom_node_to_html,
    _mask_bytes,
    _truncate_utf8,
    parse_cdp_url,
    select_target,
)

SRC = Path(__file__).resolve().parents[1] / "src"


def _sample_ax_nodes(extra_items: int = 0) -> list[dict[str, Any]]:
    child_ids = ["2", "9", "10", "11"]
    nodes: list[dict[str, Any]] = [
        {
            "nodeId": "1",
            "ignored": False,
            "role": {"type": "role", "value": "RootWebArea"},
            "name": {"type": "computedString", "value": "Acme Sign In"},
            "childIds": child_ids + [f"extra-{i}" for i in range(extra_items)],
        },
        {
            "nodeId": "2",
            "ignored": True,  # unhidden ignored wrapper: children must be lifted!
            "role": {"type": "role", "value": "GenericContainer"},
            "childIds": ["3"],
        },
        {
            "nodeId": "3",
            "ignored": False,
            "role": {"type": "role", "value": "Form"},
            "name": {"type": "computedString", "value": "Sign in"},
            "childIds": ["4", "5", "6", "7"],
        },
        {
            "nodeId": "4",
            "ignored": False,
            "role": {"type": "role", "value": "TextField"},
            "name": {"type": "computedString", "value": "Email address"},
            "value": {"type": "string", "value": "alice@example.com"},
            "bounds": {"x": 20, "y": 40, "width": 240, "height": 32},
            "backendDOMNodeId": 101,
            "properties": [
                {"name": "domId", "value": {"type": "string", "value": "email"}},
                {"name": "inputType", "value": {"type": "string", "value": "email"}},
                {"name": "required", "value": {"type": "boolean", "value": True}},
                {"name": "focusable", "value": {"type": "boolean", "value": True}},
                {"name": "focused", "value": {"type": "boolean", "value": True}},
            ],
        },
        {
            "nodeId": "5",
            "ignored": False,
            "role": {"type": "role", "value": "TextField"},
            "name": {"type": "computedString", "value": "Password"},
            "bounds": [20, 84, 240, 32],
            "properties": [
                {"name": "domId", "value": {"type": "string", "value": "password"}},
                {"name": "inputType", "value": {"type": "string", "value": "password"}},
                {"name": "required", "value": {"type": "boolean", "value": True}},
            ],
        },
        {
            "nodeId": "6",
            "ignored": False,
            "role": {"type": "role", "value": "CheckBox"},
            "name": {"type": "computedString", "value": "Remember me"},
            "properties": [
                {"name": "domId", "value": {"type": "string", "value": "remember"}},
                {"name": "checked", "value": {"type": "tristate", "value": "true"}},
            ],
        },
        {
            "nodeId": "7",
            "ignored": False,
            "role": {"type": "role", "value": "PushButton"},
            "name": {"type": "computedString", "value": "Sign in"},
            "properties": [{"name": "domId", "value": {"type": "string", "value": "login-submit"}}],
            "childIds": ["8"],
        },
        {
            "nodeId": "8",
            "ignored": False,
            "role": {"type": "role", "value": "StaticText"},
            "name": {"type": "computedString", "value": "Sign in"},
        },
        {
            "nodeId": "9",
            "ignored": False,
            "role": {"type": "role", "value": "Heading"},
            "name": {"type": "computedString", "value": "Welcome back"},
            "properties": [{"name": "level", "value": {"type": "integer", "value": 1}}],
        },
        {
            "nodeId": "10",
            "ignored": False,
            "role": {"type": "role", "value": "Link"},
            "name": {"type": "computedString", "value": "Forgot password?"},
            "properties": [{"name": "url", "value": {"type": "string", "value": "/reset"}}],
        },
        {
            "nodeId": "11",
            "ignored": True,
            "ignoredReasons": [{"name": "ariaHidden", "value": {"type": "boolean", "value": True}}],
            "role": {"type": "role", "value": "PushButton"},
            "name": {"type": "computedString", "value": "Secret Hidden Button"},
        },
    ]
    for i in range(extra_items):
        nodes.append({
            "nodeId": f"extra-{i}",
            "ignored": False,
            "role": {"type": "role", "value": "StaticText"},
            "name": {"type": "computedString", "value": f"Note item {i} " + ("x" * 120)},
        })
    return nodes


# ========================================================================================
# Ephemeral local mock CDP HTTP + RFC 6455 WebSocket server (127.0.0.1:0)
# ========================================================================================

def _ws_pack_server_frame(opcode: int, payload: bytes, *, fin: bool = True) -> bytes:
    b0 = (0x80 if fin else 0x00) | (opcode & 0x0F)
    n = len(payload)
    if n < 126:
        hdr = struct.pack("!BB", b0, n)
    elif n < 65536:
        hdr = struct.pack("!BBH", b0, 126, n)
    else:
        hdr = struct.pack("!BBQ", b0, 127, n)
    return hdr + payload


class MockCDPServer:
    """Real TCP server on ``127.0.0.1:0`` implementing CDP HTTP discovery + RFC 6455 WebSockets."""

    def __init__(
        self,
        *,
        ax_nodes: list[dict[str, Any]] | None = None,
        fail_ax: bool = False,
        fail_dom: bool = False,
        fragment_response: bool = False,
        interleave_ping: bool = False,
        trickle_bytes: bool = False,
        coalesce_event_with_101: bool = False,
        bad_accept: bool = False,
        hang_ws: bool = False,
        close_early: bool = False,
        version_only: bool = False,
    ) -> None:
        self.ax_nodes = _sample_ax_nodes() if ax_nodes is None else ax_nodes
        self.fail_ax = fail_ax
        self.fail_dom = fail_dom
        self.fragment_response = fragment_response
        self.interleave_ping = interleave_ping
        self.trickle_bytes = trickle_bytes
        self.coalesce_event_with_101 = coalesce_event_with_101
        self.bad_accept = bad_accept
        self.hang_ws = hang_ws
        self.close_early = close_early
        self.version_only = version_only

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(16)
        self._sock.settimeout(0.2)

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._close_event = threading.Event()
        self._pong_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._received_frames: list[tuple[int, bool, bytes]] = []
        self._pongs_received: list[bytes] = []
        self._close_frames_received: int = 0
        self._selected_ws_paths: list[str] = []
        self._accept_thread = threading.Thread(target=self._serve, daemon=True)

    @property
    def received_frames(self) -> list[tuple[int, bool, bytes]]:
        with self._lock:
            return list(self._received_frames)

    @property
    def pongs_received(self) -> list[bytes]:
        with self._lock:
            return list(self._pongs_received)

    @property
    def close_frames_received(self) -> int:
        with self._lock:
            return self._close_frames_received

    @property
    def selected_ws_paths(self) -> list[str]:
        with self._lock:
            return list(self._selected_ws_paths)

    def wait_for_close(self, timeout: float = 2.0) -> bool:
        return self._close_event.wait(timeout=timeout)

    def wait_for_pong(self, timeout: float = 2.0) -> bool:
        return self._pong_event.wait(timeout=timeout)

    @property
    def cdp_url(self) -> str:
        return f"cdp://127.0.0.1:{self.port}"

    def start(self) -> "MockCDPServer":
        self._accept_thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._accept_thread.join(timeout=3.0)
        with self._lock:
            threads = list(self._threads)
        for t in threads:
            t.join(timeout=3.0)

    def __enter__(self) -> "MockCDPServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
            with self._lock:
                self._threads.append(t)
            t.start()

    def _read_exact(self, conn: socket.socket, buf: bytearray, n: int) -> bytes:
        while len(buf) < n:
            chunk = conn.recv(4096)
            if not chunk:
                raise EOFError("client closed")
            buf.extend(chunk)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    def _read_client_frame(self, conn: socket.socket, buf: bytearray) -> tuple[int, bool, bytes]:
        b0, b1 = self._read_exact(conn, buf, 2)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", self._read_exact(conn, buf, 2))
        elif length == 127:
            (length,) = struct.unpack("!Q", self._read_exact(conn, buf, 8))
        mask = self._read_exact(conn, buf, 4) if masked else b""
        payload = self._read_exact(conn, buf, length)
        if masked:
            payload = _mask_bytes(payload, mask)
        return opcode, masked, payload

    def _send_raw(self, conn: socket.socket, data: bytes) -> None:
        if self.trickle_bytes:
            for k in range(0, len(data), 7):
                conn.sendall(data[k: k + 7])
        else:
            conn.sendall(data)

    def _send_json_msg(self, conn: socket.socket, obj: dict[str, Any]) -> None:
        payload = json.dumps(obj).encode("utf-8")
        if self.fragment_response and len(payload) > 20:
            p1 = payload[: len(payload) // 3]
            p2 = payload[len(payload) // 3: (2 * len(payload)) // 3]
            p3 = payload[(2 * len(payload)) // 3:]
            self._send_raw(conn, _ws_pack_server_frame(0x1, p1, fin=False))
            if self.interleave_ping:
                self._send_raw(conn, _ws_pack_server_frame(0x9, b"ping-mid-frag", fin=True))
            self._send_raw(conn, _ws_pack_server_frame(0x0, p2, fin=False))
            self._send_raw(conn, _ws_pack_server_frame(0x0, p3, fin=True))
        else:
            self._send_raw(conn, _ws_pack_server_frame(0x1, payload, fin=True))

    def _handle_conn(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        try:
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
            sep = buf.index(b"\r\n\r\n")
            head = bytes(buf[:sep]).decode("iso-8859-1")
            del buf[: sep + 4]
            lines = head.split("\r\n")
            parts = lines[0].split(" ")
            path = parts[1] if len(parts) >= 2 else "/"
            headers: dict[str, str] = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("upgrade", "").lower() == "websocket":
                self._handle_ws(conn, path, headers, buf)
            else:
                self._handle_http(conn, path)
        except (OSError, EOFError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handle_http(self, conn: socket.socket, path: str) -> None:
        targets = [
            {
                "id": "bg-1",
                "type": "service_worker",
                "title": "Worker",
                "url": "https://app.example/sw.js",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/bg-1",
            },
            {
                "id": "page-home",
                "type": "page",
                "title": "Dashboard",
                "url": "https://app.example/dashboard",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/page-home",
            },
            {
                "id": "page-login",
                "type": "page",
                "title": "Acme Sign In",
                "url": "https://app.example/login",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/page-login",
            },
        ]
        if path in ("/json/list", "/json"):
            if self.version_only:
                resp = b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                conn.sendall(resp)
                return
            body = json.dumps(targets).encode("utf-8")
        elif path == "/json/version":
            body = json.dumps({
                "Browser": "HeadlessChrome/125.0",
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/browser/main",
            }).encode("utf-8")
        else:
            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        resp = (
            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        ).encode("ascii") + body
        conn.sendall(resp)

    def _handle_ws(self, conn: socket.socket, path: str, headers: dict[str, str], buf: bytearray) -> None:
        with self._lock:
            self._selected_ws_paths.append(path)
        key = headers.get("sec-websocket-key", "")
        accept = "INVALID_ACCEPT==" if self.bad_accept else _compute_accept_key(key)
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n"
            "\r\n"
        ).encode("ascii")
        if self.coalesce_event_with_101:
            # Send HTTP 101 AND an async CDP event in the exact same TCP write!
            ev = _ws_pack_server_frame(0x1, json.dumps({"method": "Page.frameNavigated", "params": {}}).encode("utf-8"))
            conn.sendall(handshake + ev)
        else:
            conn.sendall(handshake)

        if self.bad_accept:
            return
        if self.close_early:
            # Read the client's first request frame before sending RFC 6455 Close (avoids Windows TCP RST)
            self._read_client_frame(conn, buf)
            conn.sendall(_ws_pack_server_frame(0x8, struct.pack("!H", 1001), fin=True))
            try:
                self._read_client_frame(conn, buf)
            except (OSError, EOFError):
                pass
            return
        if self.hang_ws:
            self._stop.wait(2.5)
            return

        while not self._stop.is_set():
            opcode, masked, payload = self._read_client_frame(conn, buf)
            with self._lock:
                self._received_frames.append((opcode, masked, payload))
            if opcode == 0x8:  # Close
                with self._lock:
                    self._close_frames_received += 1
                self._close_event.set()
                try:
                    conn.sendall(_ws_pack_server_frame(0x8, struct.pack("!H", 1000), fin=True))
                except OSError:
                    pass
                return
            if opcode == 0xA:  # Pong
                with self._lock:
                    self._pongs_received.append(payload)
                self._pong_event.set()
                continue
            if opcode == 0x9:  # Ping
                conn.sendall(_ws_pack_server_frame(0xA, payload, fin=True))
                continue
            if opcode != 0x1:
                continue

            req = json.loads(payload.decode("utf-8"))
            req_id = req["id"]
            method = req["method"]

            # Interleave an asynchronous event before responding
            self._send_raw(conn, _ws_pack_server_frame(0x1, json.dumps({"method": "DOM.documentUpdated"}).encode("utf-8")))

            if method == "Accessibility.enable":
                self._send_json_msg(conn, {"id": req_id, "result": {}})
            elif method == "Accessibility.getFullAXTree":
                if self.fail_ax:
                    self._send_json_msg(conn, {"id": req_id, "error": {"code": -32000, "message": "AX disabled"}})
                else:
                    self._send_json_msg(conn, {"id": req_id, "result": {"nodes": self.ax_nodes}})
            elif method == "DOM.getDocument":
                if self.fail_dom:
                    self._send_json_msg(conn, {"id": req_id, "error": {"code": -32000, "message": "DOM disabled"}})
                else:
                    dom_root = {
                        "nodeType": 9,
                        "children": [{
                            "nodeType": 1,
                            "localName": "html",
                            "children": [{
                                "nodeType": 1,
                                "localName": "body",
                                "children": [{
                                    "nodeType": 1,
                                    "localName": "button",
                                    "attributes": ["id", "dom-btn"],
                                    "children": [{"nodeType": 3, "nodeValue": "DOM Fallback Action"}],
                                }],
                            }],
                        }],
                    }
                    self._send_json_msg(conn, {"id": req_id, "result": {"root": dom_root}})
            elif method == "Runtime.evaluate":
                html = '<html><body><button id="eval-btn">Runtime Fallback</button></body></html>'
                self._send_json_msg(conn, {"id": req_id, "result": {"result": {"type": "string", "value": html}}})
            elif method == "Echo.echo":
                self._send_json_msg(conn, {"id": req_id, "result": {"echo": req.get("params", {})}})
            else:
                self._send_json_msg(conn, {"id": req_id, "error": {"code": -32601, "message": "Method not found"}})


# ========================================================================================
# Tests
# ========================================================================================

def test_parse_cdp_url_and_select_target():
    ep = parse_cdp_url("cdp://127.0.0.1:9222")
    assert ep.host == "127.0.0.1" and ep.port == 9222 and ep.ws_url is None and ep.target_filter is None

    ep2 = parse_cdp_url("cdp://localhost:9333?target=login")
    assert ep2.port == 9333 and ep2.target_filter == "login"

    ep3 = parse_cdp_url("cdp://127.0.0.1:9222/devtools/page/ABC")
    assert ep3.ws_url == "ws://127.0.0.1:9222/devtools/page/ABC"

    ep4 = parse_cdp_url("ws://127.0.0.1:9222/devtools/page/XYZ")
    assert ep4.ws_url == "ws://127.0.0.1:9222/devtools/page/XYZ"

    with pytest.raises(CaptureError):
        parse_cdp_url("ftp://127.0.0.1:9222")

    targets = [
        {"id": "w1", "type": "worker", "url": "https://a/w.js", "webSocketDebuggerUrl": "ws://x/w1"},
        {"id": "p1", "type": "page", "title": "Home", "url": "https://a/home", "webSocketDebuggerUrl": "ws://x/p1"},
        {"id": "p2", "type": "page", "title": "Sign In", "url": "https://a/login", "webSocketDebuggerUrl": "ws://x/p2"},
    ]
    assert select_target(targets)["id"] == "p1"
    assert select_target(targets, "login")["id"] == "p2"
    assert select_target(targets, "sign in")["id"] == "p2"
    with pytest.raises(CaptureError):
        select_target(targets, "no-such-page")
    with pytest.raises(CaptureError):
        select_target([])


def test_cdp_capture_axtree_discovery_target_masking_and_mcp():
    with MockCDPServer(coalesce_event_with_101=True) as srv:
        adapter = CDPAdapter(srv.cdp_url, target="login", timeout=5.0)
        targets = adapter.discover()
        assert len(targets) == 3

        tree = adapter.capture()
        assert tree.platform == "cdp"
        assert tree.title == "Acme Sign In"
        assert srv.wait_for_close(timeout=2.0)
        assert srv.selected_ws_paths[-1] == "/devtools/page/page-login"
        # Every client-to-server frame MUST be masked per RFC 6455 §5.1
        frames = srv.received_frames
        assert frames and all(masked for _, masked, _ in frames)
        assert srv.close_frames_received >= 1

        # Verify normalized elements, lifted ignored container, pruned hidden node, states, bounds
        email = tree.root.find("textbox", "Email address")
        assert email is not None
        assert email.automation_id == "email"
        assert email.value == "alice@example.com"
        assert email.bounds and email.bounds.width == 240
        assert email.states.get("required") is True and email.states.get("focused") is True

        pwd = tree.root.find("textbox", "Password")
        assert pwd is not None and pwd.states.get("protected") is True

        cb = tree.root.find("checkbox", "Remember me")
        assert cb is not None and cb.states.get("checked") is True

        assert tree.root.find("button", "Secret Hidden Button") is None

        # Selectors & MCP tool export work seamlessly on live CDP tree
        hits = resolve(tree, "#email")
        assert len(hits) == 1
        cands = generate_selectors(tree, hits[0][0])
        assert cands[0].selector == "#email"

        iface = synthesize_interface(tree)
        mcp = to_mcp_tools(iface)
        tool_names = {t["name"] for t in mcp}
        assert "fill_sign_in_form" in tool_names
        assert "click_sign_in_button" in tool_names


def test_cdp_ws_extended_payloads_126_and_127_fragmentation_ping_pong_and_trickle():
    # 1. Payload > 65535 bytes (triggers 64-bit extended length 127) + fragmented + ping/pong + trickle recv
    big_nodes = _sample_ax_nodes(extra_items=450)
    assert len(json.dumps(big_nodes).encode("utf-8")) > 70_000

    with MockCDPServer(
        ax_nodes=big_nodes,
        fragment_response=True,
        interleave_ping=True,
        trickle_bytes=True,
    ) as srv:
        tree = capture_cdp(srv.cdp_url, target="login", timeout=10.0)
        assert tree.root.find("textbox", "Email address") is not None
        # Client replied to interleaved server Ping with masked Pong containing the exact ping payload
        assert srv.wait_for_pong(timeout=2.0)
        assert srv.wait_for_close(timeout=2.0)
        assert b"ping-mid-frag" in srv.pongs_received

        # Also test client sending >125 bytes (126) and >65535 bytes (127) masked payloads!
        ws_url = f"ws://127.0.0.1:{srv.port}/devtools/page/page-login"
        with WebSocketClient(ws_url, timeout=10.0) as ws:
            for sz in (300, 70_000):
                blob = "A" * sz
                ws.send_text(json.dumps({"id": sz, "method": "Echo.echo", "params": {"data": blob}}))
                # Drain any async event and read matching reply
                while True:
                    msg = json.loads(ws.recv_text())
                    if msg.get("id") == sz:
                        assert len(msg["result"]["echo"]["data"]) == sz
                        break


def test_cdp_fallbacks_dom_and_runtime_evaluate_and_version_discovery():
    # Fallback 1: AXTree fails -> DOM.getDocument
    with MockCDPServer(fail_ax=True) as srv:
        tree = capture_cdp(srv.cdp_url, timeout=5.0)
        assert tree.platform == "cdp"
        assert tree.meta.get("fallback") == "DOM.getDocument"
        btn = tree.root.find("button", "DOM Fallback Action")
        assert btn is not None and btn.automation_id == "dom-btn"

    # Fallback 2: AXTree + DOM.getDocument fail -> Runtime.evaluate
    with MockCDPServer(fail_ax=True, fail_dom=True) as srv:
        tree = capture_cdp(srv.cdp_url, timeout=5.0)
        assert tree.platform == "cdp"
        assert tree.meta.get("fallback") == "Runtime.evaluate"
        btn = tree.root.find("button", "Runtime Fallback")
        assert btn is not None and btn.automation_id == "eval-btn"

    # Discovery fallback to /json/version
    with MockCDPServer(version_only=True) as srv:
        tree = capture_cdp(srv.cdp_url, timeout=5.0)
        assert tree.root.find("button", "Sign in") is not None


def test_cdp_error_handling_bad_accept_timeout_close_and_malformed_payloads():
    # Tampered Sec-WebSocket-Accept MUST be rejected!
    with MockCDPServer(bad_accept=True) as srv:
        with pytest.raises(CaptureError, match="Sec-WebSocket-Accept"):
            capture_cdp(srv.cdp_url, timeout=3.0)

    # Server hangs -> timeout raises CaptureError cleanly
    with MockCDPServer(hang_ws=True) as srv:
        with pytest.raises(CaptureError, match="timed out"):
            capture_cdp(srv.cdp_url, timeout=0.35)

    # Server sends immediate Close frame -> clean CaptureError
    with MockCDPServer(close_early=True) as srv:
        with pytest.raises(CaptureError, match="closed"):
            capture_cdp(srv.cdp_url, timeout=3.0)

    # Malformed AX payloads and cyclic childIds
    with pytest.raises(CaptureError):
        parse_cdp_ax_tree("not-a-dict")
    with pytest.raises(CaptureError):
        parse_cdp_ax_tree({"nodes": []})
    cyclic = {
        "nodes": [
            {"nodeId": "1", "role": {"value": "RootWebArea"}, "name": {"value": "Loop"}, "childIds": ["2"]},
            {"nodeId": "2", "role": {"value": "Button"}, "name": {"value": "Go"}, "childIds": ["1", "2"]},
        ]
    }
    tree = parse_cdp_ax_tree(cyclic)
    assert tree.root.find("button", "Go") is not None
    assert detect_format(cyclic) == "cdp"


def test_cdp_saved_dump_and_cli_integration(tmp_path: Path):
    # Saved CDP AXTree dump loads via load_tree
    dump_path = tmp_path / "cdp-dump.json"
    dump_path.write_text(json.dumps({"nodes": _sample_ax_nodes()}), encoding="utf-8")
    loaded = load_tree(dump_path)
    assert loaded.platform == "cdp"
    assert loaded.root.find("textbox", "Email address") is not None

    # End-to-end CLI against live local ephemeral mock CDP server
    env = dict(os.environ, PYTHONPATH=str(SRC), PYTHONIOENCODING="utf-8")

    def cli(*args: str) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, "-m", "gui_mapper", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=30,
        )
        assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
        return proc

    with MockCDPServer() as srv:
        tree_out = cli("tree", srv.cdp_url, "--target", "login", "--interactive").stdout
        assert 'textbox "Email address"' in tree_out and 'button "Sign in"' in tree_out

        mcp = json.loads(cli("export-tools", srv.cdp_url, "--target", "login", "--to", "mcp").stdout)
        assert any(t["name"] == "fill_sign_in_form" for t in mcp)

        iface_out = cli("interface", srv.cdp_url, "--target", "login").stdout
        assert "Sign in" in iface_out

        sel_out = cli("selectors", srv.cdp_url, "--target", "login").stdout
        assert "#email" in sel_out and "#login-submit" in sel_out

        cap_json = json.loads(cli("capture", "--platform", "cdp", "--url", srv.cdp_url, "--target", "login", "--json").stdout)
        assert cap_json["platform"] == "cdp"


def test_cdp_uninteresting_ignored_wrapper_lifts_visible_children():
    nodes = [
        {"nodeId": "1", "ignored": False, "role": {"value": "RootWebArea"}, "name": {"value": "Page"}, "childIds": ["2"]},
        {
            "nodeId": "2",
            "ignored": True,
            "ignoredReasons": [{"name": "uninteresting", "value": {"type": "boolean", "value": True}}],
            "role": {"value": "GenericContainer"},
            "childIds": ["3", "4"],
        },
        {"nodeId": "3", "ignored": False, "role": {"value": "PushButton"}, "name": {"value": "Continue"}},
        {"nodeId": "4", "ignored": False, "role": {"value": "TextField"}, "name": {"value": "Username"}},
    ]
    tree = parse_cdp_ax_tree({"nodes": nodes})
    assert tree.root.find("button", "Continue") is not None
    assert tree.root.find("textbox", "Username") is not None


def test_cdp_max_nodes_strict_cap_on_deep_chain():
    nodes = []
    for i in range(15):
        node: dict[str, Any] = {
            "nodeId": str(i),
            "ignored": False,
            "role": {"value": "RootWebArea" if i == 0 else "Group"},
            "name": {"value": f"Level {i}"},
        }
        if i < 14:
            node["childIds"] = [str(i + 1)]
        nodes.append(node)
    tree = parse_cdp_ax_tree({"nodes": nodes}, max_nodes=3)
    assert tree.count() == 3


def test_cdp_dom_fallback_escapes_html_and_handles_bad_nodetype():
    dom = {
        "nodeType": 9,
        "children": [{
            "nodeType": 1,
            "localName": "html",
            "children": [{
                "nodeType": 1,
                "localName": "body",
                "children": [
                    {"nodeType": None, "localName": "div"},
                    {"nodeType": "not-an-int", "localName": "div"},
                    {
                        "nodeType": 1,
                        "localName": "p",
                        "attributes": ["title", 'a <b "c"> & d'],
                        "children": [{"nodeType": 3, "nodeValue": "Use <button>Injected</button> & more"}],
                    },
                ],
            }],
        }],
    }
    html_out = _dom_node_to_html(dom)
    assert "&lt;button&gt;Injected&lt;/button&gt;" in html_out
    assert "<button>" not in html_out
    from gui_mapper.adapters.html import html_to_tree

    tree = html_to_tree(html_out)
    assert tree.root.find("button", "Injected") is None
    assert "Use <button>Injected</button> & more" in tree.root.text()


def test_cdp_ws_adversarial_slow_drip_masked_server_bad_port_crlf_frag_limit_utf8_close(monkeypatch):
    import gui_mapper.adapters.cdp as cdp_mod

    # 1. Bad port and CR/LF header injection rejected with CaptureError
    with pytest.raises(CaptureError, match="port"):
        WebSocketClient("ws://127.0.0.1:99999/devtools/page/1").connect()
    with pytest.raises(CaptureError, match="CR/LF"):
        WebSocketClient("ws://127.0.0.1:9222/foo\r\nX-Injected: 1").connect()

    # 2. UTF-8 safe close reason truncation (never splits multi-byte chars mid-codepoint)
    for ch in ("é", "🚀"):
        trunc = _truncate_utf8(ch * 100, 123)
        assert len(trunc) <= 123
        trunc.decode("utf-8")  # must be valid UTF-8

    # Helper one-shot raw WS server for protocol edge cases
    def _one_shot_ws(handler):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(4)
        srv.settimeout(3.0)

        def run():
            try:
                conn, _ = srv.accept()
                conn.settimeout(3.0)
                try:
                    buf = bytearray()
                    while b"\r\n\r\n" not in buf:
                        c = conn.recv(4096)
                        if not c:
                            return
                        buf.extend(c)
                    head = bytes(buf[: buf.index(b"\r\n\r\n")]).decode("iso-8859-1")
                    hdrs = {}
                    for ln in head.split("\r\n")[1:]:
                        if ":" in ln:
                            k, v = ln.split(":", 1)
                            hdrs[k.strip().lower()] = v.strip()
                    accept = _compute_accept_key(hdrs.get("sec-websocket-key", ""))
                    conn.sendall(
                        ("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode("ascii")
                    )
                    handler(conn)
                finally:
                    conn.close()
            except OSError:
                pass
            finally:
                srv.close()

        t = threading.Thread(target=run, daemon=True)
        t.start()
        return port, t

    # 3. Masked server frame MUST be rejected per RFC 6455 §5.1
    def send_masked(conn: socket.socket):
        mask = b"\x01\x02\x03\x04"
        payload = _mask_bytes(b"hello", mask)
        conn.sendall(struct.pack("!BB", 0x81, 0x80 | len(payload)) + mask + payload)

    port, t = _one_shot_ws(send_masked)
    try:
        with WebSocketClient(f"ws://127.0.0.1:{port}/", timeout=2.0) as ws:
            with pytest.raises(CaptureError, match="masked"):
                ws.recv_text()
    finally:
        t.join(timeout=3.0)

    # 4. Slow-drip server respects overall deadline across multiple recv() calls
    def send_slow_drip(conn: socket.socket):
        frame = _ws_pack_server_frame(0x1, b"x" * 30, fin=True)
        for b in frame:
            try:
                conn.sendall(bytes([b]))
            except OSError:
                return
            time.sleep(0.08)

    port, t = _one_shot_ws(send_slow_drip)
    try:
        with WebSocketClient(f"ws://127.0.0.1:{port}/", timeout=5.0) as ws:
            t0 = time.monotonic()
            with pytest.raises(CaptureError, match="timed out"):
                ws.recv_text(deadline=t0 + 0.25)
            elapsed = time.monotonic() - t0
            assert elapsed < 1.0
            assert ws._sock is not None and ws._sock.gettimeout() == 5.0
    finally:
        t.join(timeout=3.0)

    # 5. Cumulative fragmented message exceeding _MAX_FRAME_BYTES is rejected
    def send_big_fragments(conn: socket.socket):
        conn.sendall(_ws_pack_server_frame(0x1, b"a" * 30, fin=False))
        conn.sendall(_ws_pack_server_frame(0x0, b"b" * 30, fin=True))

    monkeypatch.setattr(cdp_mod, "_MAX_FRAME_BYTES", 50)
    port, t = _one_shot_ws(send_big_fragments)
    try:
        with WebSocketClient(f"ws://127.0.0.1:{port}/", timeout=2.0) as ws:
            with pytest.raises(CaptureError, match="too large"):
                ws.recv_text()
    finally:
        t.join(timeout=3.0)


def test_cdp_ws_close_cooperative_silent_and_dropped_peers():
    def _read_exact(conn: socket.socket, buf: bytearray, n: int) -> bytes:
        while len(buf) < n:
            chunk = conn.recv(4096)
            if not chunk:
                raise EOFError("eof")
            buf.extend(chunk)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    def _read_frame(conn: socket.socket, buf: bytearray) -> tuple[int, bool, bytes]:
        b0, b1 = _read_exact(conn, buf, 2)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", _read_exact(conn, buf, 2))
        elif length == 127:
            (length,) = struct.unpack("!Q", _read_exact(conn, buf, 8))
        mask = _read_exact(conn, buf, 4) if masked else b""
        payload = _read_exact(conn, buf, length)
        if masked:
            payload = _mask_bytes(payload, mask)
        return opcode, masked, payload

    def _start_ws_peer(handler):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(4)
        srv.settimeout(3.0)

        def run():
            try:
                conn, _ = srv.accept()
                conn.settimeout(3.0)
                try:
                    buf = bytearray()
                    while b"\r\n\r\n" not in buf:
                        c = conn.recv(4096)
                        if not c:
                            return
                        buf.extend(c)
                    sep = buf.index(b"\r\n\r\n")
                    head = bytes(buf[:sep]).decode("iso-8859-1")
                    del buf[: sep + 4]
                    hdrs = {}
                    for ln in head.split("\r\n")[1:]:
                        if ":" in ln:
                            k, v = ln.split(":", 1)
                            hdrs[k.strip().lower()] = v.strip()
                    accept = _compute_accept_key(hdrs.get("sec-websocket-key", ""))
                    conn.sendall(
                        ("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode("ascii")
                    )
                    handler(conn, buf)
                finally:
                    conn.close()
            except (OSError, EOFError):
                pass
            finally:
                srv.close()

        t = threading.Thread(target=run, daemon=True)
        t.start()
        return port, t

    # 1. Cooperative peer with unread async server frame sitting in client recv buffer:
    #    SHUT_WR + bounded drain avoids TCP RST so peer reliably receives the Close frame.
    coop_res: dict[str, Any] = {}
    coop_done = threading.Event()
    client_connected = threading.Event()
    coop_pushed = threading.Event()

    def coop_handler(conn: socket.socket, buf: bytearray):
        client_connected.wait(timeout=2.0)
        conn.sendall(_ws_pack_server_frame(0x1, b'{"method":"Log.entryAdded"}', fin=True))
        coop_pushed.set()
        opcode, masked, payload = _read_frame(conn, buf)
        coop_res["opcode"] = opcode
        coop_res["masked"] = masked
        coop_res["code"] = struct.unpack("!H", payload[:2])[0]
        coop_res["reason"] = payload[2:].decode("utf-8")
        coop_done.set()
        try:
            conn.sendall(_ws_pack_server_frame(0x8, struct.pack("!H", 1000), fin=True))
        except OSError:
            pass

    port, t = _start_ws_peer(coop_handler)
    try:
        ws = WebSocketClient(f"ws://127.0.0.1:{port}/", timeout=5.0)
        ws.connect()
        client_connected.set()
        assert coop_pushed.wait(timeout=2.0)
        t0 = time.monotonic()
        ws.close(code=1000, reason="clean")
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0
        assert ws._sock is None and ws._closed is True
        assert coop_done.wait(timeout=2.0)
        assert coop_res == {"opcode": 0x8, "masked": True, "code": 1000, "reason": "clean"}
    finally:
        client_connected.set()
        t.join(timeout=3.0)

    # 2. Silent peer (never echoes Close): close() must respect bounded ~0.2s drain
    #    instead of hanging for timeout=5.0, must close socket, and still deliver Close frame.
    silent_res: dict[str, Any] = {}
    release_silent = threading.Event()

    def silent_handler(conn: socket.socket, buf: bytearray):
        release_silent.wait(timeout=2.0)
        opcode, masked, payload = _read_frame(conn, buf)
        silent_res["opcode"] = opcode
        silent_res["masked"] = masked
        silent_res["code"] = struct.unpack("!H", payload[:2])[0]

    port, t = _start_ws_peer(silent_handler)
    try:
        ws = WebSocketClient(f"ws://127.0.0.1:{port}/", timeout=5.0)
        ws.connect()
        t0 = time.monotonic()
        ws.close(code=1000)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0
        assert ws._sock is None and ws._closed is True
    finally:
        release_silent.set()
        t.join(timeout=3.0)
    assert silent_res == {"opcode": 0x8, "masked": True, "code": 1000}

    # 3. Dropped peer (closes TCP immediately after handshake): close() finishes cleanly and idempotently.
    dropped_closed = threading.Event()

    def dropped_handler(conn: socket.socket, _buf: bytearray):
        conn.close()
        dropped_closed.set()

    port, t = _start_ws_peer(dropped_handler)
    try:
        ws = WebSocketClient(f"ws://127.0.0.1:{port}/", timeout=5.0)
        ws.connect()
        assert dropped_closed.wait(timeout=2.0)
        t0 = time.monotonic()
        ws.close(code=1000)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0
        assert ws._sock is None and ws._closed is True
        ws.close()  # idempotent second call
    finally:
        t.join(timeout=3.0)
