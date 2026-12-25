"""Live Chrome DevTools Protocol (CDP) adapter (100% Python stdlib, zero runtime deps).

Implements:
- HTTP target discovery via ``urllib.request`` (``/json/list``, ``/json``, ``/json/version``)
- Minimal, RFC 6455-compliant WebSocket client over stdlib ``socket`` + ``hashlib`` + ``base64``
  + ``struct`` + ``os.urandom`` (client frame masking, 16/64-bit extended payload lengths,
  fragmented continuation frames, interleaved ping/pong, close handshake, partial ``recv()``
  buffering, ``Sec-WebSocket-Accept`` verification, and guaranteed socket cleanup)
- CDP ``Accessibility.getFullAXTree`` capture with fallback to ``DOM.getDocument`` and
  ``Runtime.evaluate`` DOM snapshot
- Conversion of Chromium AXTree / DOM payloads into IronTools' unified :class:`UITree` /
  :class:`Element` model
"""

from __future__ import annotations

import base64
import hashlib
import html as _html
import json
import os
import re
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from ..model import Bounds, Element, UITree, norm_space
from ..roles import NAME_FROM_CONTENT, default_actions, normalize_role
from .html import html_to_tree
from .uia import CaptureError

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_OP_CONT = 0x0
_OP_TEXT = 0x1
_OP_BIN = 0x2
_OP_CLOSE = 0x8
_OP_PING = 0x9
_OP_PONG = 0xA
_MAX_HEADER_BYTES = 65536
_MAX_FRAME_BYTES = 64 * 1024 * 1024

#: Chromium Blink / CDP AX role names -> canonical gui-mapper roles.
_CDP_ROLE_MAP: dict[str, str] = {
    "rootwebarea": "document",
    "webarea": "document",
    "document": "document",
    "genericcontainer": "generic",
    "group": "group",
    "none": "none",
    "ignored": "none",
    "presentation": "none",
    "statictext": "text",
    "inlinetextbox": "text",
    "linebreak": "none",
    "paragraph": "text",
    "labeltext": "text",
    "abbr": "text",
    "time": "text",
    "mark": "text",
    "code": "text",
    "blockquote": "text",
    "caption": "text",
    "heading": "heading",
    "image": "image",
    "img": "image",
    "svgroot": "image",
    "canvas": "image",
    "link": "link",
    "button": "button",
    "pushbutton": "button",
    "togglebutton": "button",
    "disclosuretriangle": "button",
    "popupbutton": "combobox",
    "textfield": "textbox",
    "textbox": "textbox",
    "searchbox": "searchbox",
    "textfieldwithcombobox": "combobox",
    "combobox": "combobox",
    "comboboxgrouping": "combobox",
    "comboboxmenubutton": "combobox",
    "menulistpopup": "listbox",
    "menulistoption": "option",
    "listbox": "listbox",
    "listboxoption": "option",
    "option": "option",
    "checkbox": "checkbox",
    "radiobutton": "radio",
    "radio": "radio",
    "radiogroup": "radiogroup",
    "switch": "switch",
    "slider": "slider",
    "spinbutton": "spinbutton",
    "scrollbar": "scrollbar",
    "progressindicator": "progressbar",
    "progressbar": "progressbar",
    "meter": "progressbar",
    "tablist": "tablist",
    "tab": "tab",
    "tabpanel": "tabpanel",
    "menu": "menu",
    "menubar": "menubar",
    "menuitem": "menuitem",
    "menuitemcheckbox": "menuitemcheckbox",
    "menuitemradio": "menuitemradio",
    "list": "list",
    "listitem": "listitem",
    "listmarker": "none",
    "descriptionlist": "list",
    "table": "table",
    "grid": "grid",
    "treegrid": "tree",
    "row": "row",
    "rowgroup": "generic",
    "cell": "cell",
    "gridcell": "cell",
    "columnheader": "columnheader",
    "rowheader": "rowheader",
    "tree": "tree",
    "treeitem": "treeitem",
    "form": "form",
    "navigation": "navigation",
    "main": "main",
    "banner": "banner",
    "contentinfo": "contentinfo",
    "complementary": "complementary",
    "search": "search",
    "region": "region",
    "article": "region",
    "dialog": "dialog",
    "alertdialog": "dialog",
    "alert": "alert",
    "toolbar": "toolbar",
    "status": "statusbar",
    "statusbar": "statusbar",
    "tooltip": "tooltip",
    "splitter": "separator",
    "separator": "separator",
    "application": "application",
    "window": "window",
    "iframe": "document",
    "iframepresentational": "generic",
    "layouttable": "generic",
    "layouttablerow": "generic",
    "layouttablecell": "generic",
}

_HIDDEN_IGNORED_REASONS = frozenset({
    "hidden", "ariahidden", "ariahiddenroot", "notrendered", "inert",
    "displaynone", "visibilityhidden",
})

_TAG_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9:-]*$")


class _CDPMethodError(CaptureError):
    """Error returned by a CDP method (transport is still open, fallback allowed)."""


def is_cdp_source(value: Any) -> bool:
    """Return ``True`` when *value* is a ``cdp://``, ``ws://``, or ``wss://`` endpoint."""
    if not isinstance(value, str):
        return False
    low = value.strip().lower()
    return low.startswith(("cdp://", "ws://", "wss://"))


@dataclass(frozen=True)
class CDPEndpoint:
    host: str
    port: int
    ws_url: str | None = None
    target_filter: str | None = None
    scheme: str = "http"

    @property
    def http_base(self) -> str:
        host_fmt = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"{self.scheme}://{host_fmt}:{self.port}"


def parse_cdp_url(url: str, target: str | None = None) -> CDPEndpoint:
    """Parse ``cdp://host:port[?target=...]``, ``ws://host:port/devtools/...``, or ``http://host:port``."""
    raw = url.strip()
    if not raw:
        raise CaptureError("empty CDP URL")
    if any(c in raw for c in ("\r", "\n", "\x00")):
        raise CaptureError("CDP URL contains illegal CR/LF or NUL characters")
    parsed = urllib.parse.urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("cdp", "ws", "wss", "http", "https"):
        raise CaptureError(f"unsupported CDP URL scheme {parsed.scheme!r} (expected cdp://, ws://, wss://, or http://)")
    host = parsed.hostname
    if not host:
        raise CaptureError(f"CDP URL is missing host: {url!r}")
    default_port = 443 if scheme in ("wss", "https") else (80 if scheme == "ws" else 9222)
    try:
        port = parsed.port or default_port
    except ValueError as exc:
        raise CaptureError(f"invalid port in CDP URL {url!r}: {exc}") from exc

    qs = urllib.parse.parse_qs(parsed.query)
    q_target = qs.get("target", [None])[0]
    eff_target = target if target is not None else q_target

    if scheme in ("ws", "wss"):
        return CDPEndpoint(host=host, port=port, ws_url=raw, target_filter=eff_target,
                           scheme="https" if scheme == "wss" else "http")

    path = parsed.path or ""
    if scheme == "cdp" and path.startswith("/devtools/"):
        host_fmt = f"[{host}]" if ":" in host else host
        ws_url = f"ws://{host_fmt}:{port}{path}"
        if parsed.query:
            ws_url += f"?{parsed.query}"
        return CDPEndpoint(host=host, port=port, ws_url=ws_url, target_filter=eff_target, scheme="http")

    if scheme == "cdp" and path and path != "/" and eff_target is None:
        eff_target = urllib.parse.unquote(path.lstrip("/"))

    http_scheme = "https" if scheme == "https" else "http"
    return CDPEndpoint(host=host, port=port, ws_url=None, target_filter=eff_target, scheme=http_scheme)


# ========================================================================================
# HTTP Discovery
# ========================================================================================

def _http_get_json(url: str, timeout: float) -> Any:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "irontools-gui-mapper"})
    # Bypass system proxies for loopback CDP endpoints
    if host in ("127.0.0.1", "localhost", "::1"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        open_fn = opener.open
    else:
        open_fn = urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        raise CaptureError(f"CDP HTTP {exc.code} from {url}: {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise CaptureError(f"CDP discovery failed for {url}: {exc}") from exc
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise CaptureError(f"invalid JSON from CDP endpoint {url}: {exc}") from exc


def discover_targets(http_base: str, timeout: float = 10.0) -> list[dict[str, Any]]:
    """Query ``/json/list`` (with fallback to ``/json`` and ``/json/version``)."""
    base = http_base.rstrip("/")
    last_err: Exception | None = None
    for path in ("/json/list", "/json"):
        try:
            data = _http_get_json(base + path, timeout=timeout)
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
        except CaptureError as exc:
            last_err = exc
    try:
        ver = _http_get_json(base + "/json/version", timeout=timeout)
        if isinstance(ver, dict) and ver.get("webSocketDebuggerUrl"):
            return [{
                "id": "browser",
                "type": "browser",
                "title": ver.get("Browser", "Chromium"),
                "url": "",
                "webSocketDebuggerUrl": ver["webSocketDebuggerUrl"],
            }]
    except CaptureError as exc:
        last_err = exc
    if last_err is not None:
        raise last_err
    return []


def select_target(targets: list[dict[str, Any]], target_filter: str | None = None) -> dict[str, Any]:
    """Select the best matching CDP target (page target preferred; substring match on url/title/id)."""
    usable = [t for t in targets if isinstance(t, dict) and t.get("webSocketDebuggerUrl")]
    if not usable:
        raise CaptureError("no debuggable CDP targets found (missing webSocketDebuggerUrl)")
    pages = [t for t in usable if str(t.get("type", "")).lower() == "page"]
    pool = pages or usable
    if target_filter:
        needle = target_filter.lower()
        for bucket in (pool, usable):
            for t in bucket:
                hay = " ".join(str(t.get(k) or "") for k in ("url", "title", "id")).lower()
                if needle in hay:
                    return t
        avail = ", ".join(f"{t.get('title')!r} ({t.get('url')})" for t in pool[:5])
        raise CaptureError(f"no CDP target matches {target_filter!r}; available: {avail}")
    return pool[0]


# ========================================================================================
# RFC 6455 Stdlib WebSocket Client
# ========================================================================================

def _mask_bytes(payload: bytes, mask: bytes) -> bytes:
    n = len(payload)
    if n == 0:
        return b""
    mask_rep = (mask * ((n // 4) + 1))[:n]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(mask_rep, "big")).to_bytes(n, "big")


def _compute_accept_key(sec_key: str) -> str:
    digest = hashlib.sha1((sec_key + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _truncate_utf8(text: str, max_bytes: int = 123) -> bytes:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return encoded
    out = bytearray()
    for ch in text:
        ch_b = ch.encode("utf-8")
        if len(out) + len(ch_b) > max_bytes:
            break
        out.extend(ch_b)
    return bytes(out)


class WebSocketClient:
    """Minimal, RFC 6455-compliant WebSocket client using only the Python standard library."""

    def __init__(self, ws_url: str, *, timeout: float = 15.0) -> None:
        self.ws_url = ws_url
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._closed = False
        self._close_sent = False

    def __enter__(self) -> "WebSocketClient":
        self.connect()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def connect(self) -> None:
        if any(c in self.ws_url for c in ("\r", "\n", "\x00")):
            raise CaptureError("WebSocket URL contains illegal CR/LF characters")
        parsed = urllib.parse.urlparse(self.ws_url)
        scheme = parsed.scheme.lower()
        if scheme not in ("ws", "wss"):
            raise CaptureError(f"invalid WebSocket URL scheme: {self.ws_url!r}")
        host = parsed.hostname
        if not host:
            raise CaptureError(f"WebSocket URL missing host: {self.ws_url!r}")
        try:
            port = parsed.port or (443 if scheme == "wss" else 80)
        except ValueError as exc:
            raise CaptureError(f"invalid port in WebSocket URL {self.ws_url!r}: {exc}") from exc
        resource = parsed.path or "/"
        if parsed.query:
            resource += f"?{parsed.query}"
        if any(c in host for c in ("\r", "\n", " ", "\t")) or any(c in resource for c in ("\r", "\n", " ", "\t")):
            raise CaptureError("WebSocket URL contains illegal CR/LF or whitespace characters")

        raw_sock: socket.socket | None = None
        try:
            raw_sock = socket.create_connection((host, port), timeout=self.timeout)
            raw_sock.settimeout(self.timeout)
            if scheme == "wss":
                ctx = ssl.create_default_context()
                sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname=host)
            else:
                sock = raw_sock
            self._sock = sock
            self._buf.clear()
            self._closed = False
            self._close_sent = False

            key = base64.b64encode(os.urandom(16)).decode("ascii")
            expected_accept = _compute_accept_key(key)
            host_hdr = f"[{host}]" if ":" in host else host
            if (scheme == "ws" and port != 80) or (scheme == "wss" and port != 443):
                host_hdr = f"{host_hdr}:{port}"
            req = (
                f"GET {resource} HTTP/1.1\r\n"
                f"Host: {host_hdr}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                f"Sec-WebSocket-Version: 13\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(req)

            # Read HTTP upgrade response headers (buffering any trailing WS frame bytes!)
            header_buf = bytearray()
            while b"\r\n\r\n" not in header_buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise CaptureError("WebSocket handshake closed before response headers completed")
                header_buf.extend(chunk)
                if len(header_buf) > _MAX_HEADER_BYTES:
                    raise CaptureError("WebSocket handshake response headers exceed 64 KiB")
            sep = header_buf.index(b"\r\n\r\n")
            raw_headers = bytes(header_buf[:sep]).decode("iso-8859-1", errors="replace")
            if sep + 4 < len(header_buf):
                self._buf.extend(header_buf[sep + 4:])

            lines = raw_headers.split("\r\n")
            status_parts = lines[0].split(" ", 2) if lines else []
            if len(status_parts) < 2 or status_parts[1] != "101":
                raise CaptureError(f"WebSocket upgrade rejected: {lines[0] if lines else 'empty response'}")

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("upgrade", "").lower() != "websocket":
                raise CaptureError(f"invalid WebSocket Upgrade header: {headers.get('upgrade')!r}")
            conn_tokens = {t.strip().lower() for t in headers.get("connection", "").split(",")}
            if "upgrade" not in conn_tokens:
                raise CaptureError(f"invalid WebSocket Connection header: {headers.get('connection')!r}")
            accept = headers.get("sec-websocket-accept", "")
            if accept != expected_accept:
                raise CaptureError("Sec-WebSocket-Accept mismatch in handshake response")
        except CaptureError:
            self._force_close(raw_sock)
            raise
        except (TimeoutError, socket.timeout) as exc:
            self._force_close(raw_sock)
            raise CaptureError(f"WebSocket connection timed out: {exc}") from exc
        except OSError as exc:
            self._force_close(raw_sock)
            raise CaptureError(f"WebSocket connection error: {exc}") from exc

    def _force_close(self, fallback_sock: socket.socket | None = None) -> None:
        sock = self._sock or fallback_sock
        self._sock = None
        self._closed = True
        self._buf.clear()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _require_sock(self) -> socket.socket:
        if self._sock is None or self._closed:
            raise CaptureError("WebSocket is closed")
        return self._sock

    def _recv_exact(self, n: int, *, deadline: float | None = None) -> bytes:
        if n == 0:
            return b""
        sock = self._require_sock()
        try:
            while len(self._buf) < n:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CaptureError("WebSocket timed out while reading")
                    sock.settimeout(remaining)
                chunk = sock.recv(max(4096, n - len(self._buf)))
                if not chunk:
                    raise CaptureError("WebSocket connection closed unexpectedly")
                self._buf.extend(chunk)
        except CaptureError:
            raise
        except (TimeoutError, socket.timeout) as exc:
            raise CaptureError(f"WebSocket timed out while reading: {exc}") from exc
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError) as exc:
            raise CaptureError(f"WebSocket connection closed by peer: {exc}") from exc
        except OSError as exc:
            raise CaptureError(f"WebSocket read error: {exc}") from exc
        data = bytes(self._buf[:n])
        del self._buf[:n]
        return data

    def _send_frame(self, opcode: int, payload: bytes, *, fin: bool = True) -> None:
        sock = self._require_sock()
        first = (0x80 if fin else 0x00) | (opcode & 0x0F)
        length = len(payload)
        if length < 126:
            header = struct.pack("!BB", first, 0x80 | length)
        elif length < 65536:
            header = struct.pack("!BBH", first, 0x80 | 126, length)
        else:
            header = struct.pack("!BBQ", first, 0x80 | 127, length)
        mask = os.urandom(4)
        masked = _mask_bytes(payload, mask)
        try:
            sock.sendall(header + mask + masked)
        except (TimeoutError, socket.timeout) as exc:
            raise CaptureError(f"WebSocket timed out while sending: {exc}") from exc
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError) as exc:
            raise CaptureError(f"WebSocket connection closed by peer: {exc}") from exc
        except OSError as exc:
            raise CaptureError(f"WebSocket send error: {exc}") from exc

    def _recv_frame(self, *, deadline: float | None = None) -> tuple[bool, int, bytes]:
        b0, b1 = self._recv_exact(2, deadline=deadline)
        if b0 & 0x70:
            self._force_close()
            raise CaptureError("WebSocket frame contains unsupported RSV bits")
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        if masked:
            self._force_close()
            raise CaptureError("WebSocket protocol error: server sent a masked frame")
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", self._recv_exact(2, deadline=deadline))
        elif length == 127:
            (length,) = struct.unpack("!Q", self._recv_exact(8, deadline=deadline))
        if opcode >= 0x8 and (not fin or length > 125):
            self._force_close()
            raise CaptureError("invalid WebSocket control frame")
        if length > _MAX_FRAME_BYTES:
            self._force_close()
            raise CaptureError(f"WebSocket frame too large ({length} bytes)")
        payload = self._recv_exact(length, deadline=deadline)
        return fin, opcode, payload

    def send_text(self, text: str) -> None:
        self._send_frame(_OP_TEXT, text.encode("utf-8"), fin=True)

    def send_ping(self, data: bytes = b"") -> None:
        self._send_frame(_OP_PING, data[:125], fin=True)

    def recv_text(self, *, deadline: float | None = None) -> str:
        """Receive one complete UTF-8 text message (handling fragmentation & ping/pong/close)."""
        fragments: list[bytes] = []
        total_bytes = 0
        in_fragment = False
        sock = self._require_sock()

        try:
            while True:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CaptureError("WebSocket timed out waiting for message")
                    sock.settimeout(remaining)

                fin, opcode, payload = self._recv_frame(deadline=deadline)

                if opcode == _OP_PING:
                    self._send_frame(_OP_PONG, payload[:125], fin=True)
                    continue
                if opcode == _OP_PONG:
                    continue
                if opcode == _OP_CLOSE:
                    if not self._close_sent:
                        self._close_sent = True
                        try:
                            self._send_frame(_OP_CLOSE, payload[:2] if len(payload) >= 2 else struct.pack("!H", 1000))
                        except CaptureError:
                            pass
                    if self._sock is not None:
                        try:
                            self._sock.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                    self._force_close()
                    code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1000
                    raise CaptureError(f"WebSocket closed by peer (code {code})")

                if opcode == _OP_TEXT:
                    if in_fragment:
                        raise CaptureError("received new text frame while fragmented message was incomplete")
                    total_bytes += len(payload)
                    if total_bytes > _MAX_FRAME_BYTES:
                        self._force_close()
                        raise CaptureError(f"WebSocket message too large ({total_bytes} bytes)")
                    fragments.append(payload)
                    if fin:
                        break
                    in_fragment = True
                elif opcode == _OP_CONT:
                    if not in_fragment:
                        raise CaptureError("unexpected WebSocket continuation frame")
                    total_bytes += len(payload)
                    if total_bytes > _MAX_FRAME_BYTES:
                        self._force_close()
                        raise CaptureError(f"WebSocket message too large ({total_bytes} bytes)")
                    fragments.append(payload)
                    if fin:
                        break
                elif opcode == _OP_BIN:
                    raise CaptureError("unexpected binary WebSocket frame from CDP endpoint")
                else:
                    raise CaptureError(f"unsupported WebSocket opcode {opcode:#x}")
        finally:
            if deadline is not None and self._sock is not None and not self._closed:
                try:
                    self._sock.settimeout(self.timeout)
                except OSError:
                    pass

        try:
            return b"".join(fragments).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CaptureError(f"invalid UTF-8 in WebSocket text message: {exc}") from exc

    def close(self, code: int = 1000, reason: str = "") -> None:
        if self._closed:
            return
        sock = self._sock
        close_sent_now = False
        try:
            if sock is not None and not self._close_sent:
                self._close_sent = True
                body = struct.pack("!H", code) + _truncate_utf8(reason, 123)
                if self.timeout > 0.0:
                    try:
                        sock.settimeout(min(self.timeout, 1.0))
                    except OSError:
                        pass
                try:
                    self._send_frame(_OP_CLOSE, body, fin=True)
                    close_sent_now = True
                except CaptureError:
                    pass
        finally:
            self._closed = True
            self._sock = None
            self._buf.clear()
            if sock is not None:
                try:
                    try:
                        # Clean TCP half-close (FIN) so the RFC 6455 Close frame flushes
                        # cleanly to the peer without triggering an immediate POSIX RST.
                        sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    if close_sent_now and self.timeout > 0.0:
                        # Briefly drain peer Close echo / EOF under a strict deadline and
                        # byte cap so unread kernel recv-buffer bytes cannot cause RST on
                        # sock.close(), while never hanging on silent or slow-drip peers.
                        deadline = time.monotonic() + min(self.timeout, 0.2)
                        drained = 0
                        while drained < 65536:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0.0:
                                break
                            try:
                                sock.settimeout(remaining)
                                chunk = sock.recv(4096)
                            except OSError:
                                break
                            if not chunk:
                                break
                            drained += len(chunk)
                finally:
                    try:
                        sock.close()
                    except OSError:
                        pass


# ========================================================================================
# AXTree & DOM -> UITree Conversion
# ========================================================================================

def _ax_val(field: Any) -> Any:
    if isinstance(field, dict):
        return field.get("value")
    return field


def normalize_cdp_role(raw_role: Any) -> str:
    text = str(_ax_val(raw_role) or "").strip()
    if not text:
        return "unknown"
    low = text.lower()
    if low in _CDP_ROLE_MAP:
        return _CDP_ROLE_MAP[low]
    return normalize_role(text, "aria")


def _ax_props(node: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    props = node.get("properties")
    if isinstance(props, list):
        for p in props:
            if isinstance(p, dict) and p.get("name"):
                out[str(p["name"])] = _ax_val(p.get("value"))
    elif isinstance(props, dict):
        for k, v in props.items():
            out[str(k)] = _ax_val(v)
    return out


def _is_hidden_ignored(node: dict[str, Any]) -> bool:
    reasons = node.get("ignoredReasons")
    if not isinstance(reasons, list):
        return False
    for r in reasons:
        if isinstance(r, dict):
            name = str(r.get("name") or "").lower().replace("-", "").replace("_", "")
            val = _ax_val(r.get("value"))
            if name in _HIDDEN_IGNORED_REASONS and val is not False:
                return True
    return False


def _bool_tristate(val: Any) -> bool | str | None:
    if isinstance(val, bool):
        return val
    if val is None:
        return None
    low = str(val).strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "mixed":
        return "mixed"
    return None


def looks_like_cdp(doc: Any) -> bool:
    """Return ``True`` if *doc* looks like a saved CDP AXTree JSON payload."""
    if not isinstance(doc, dict):
        return False
    if str(doc.get("platform", "")).lower() in ("cdp", "chrome-cdp", "chromium-cdp"):
        return True
    nodes = doc.get("nodes")
    if isinstance(nodes, list) and nodes and isinstance(nodes[0], dict):
        first = nodes[0]
        if "nodeId" in first and isinstance(first.get("role"), dict):
            return True
    return False


def parse_cdp_ax_tree(
    doc: Any,
    *,
    title: str = "",
    url: str = "",
    source: str = "",
    max_depth: int = 25,
    max_nodes: int = 4000,
) -> UITree:
    """Convert a CDP ``Accessibility.getFullAXTree`` result (or node list) into a :class:`UITree`."""
    if isinstance(doc, list):
        nodes = doc
        meta_extra: dict[str, Any] = {}
    elif isinstance(doc, dict):
        nodes = doc.get("nodes")
        if not isinstance(nodes, list):
            raise CaptureError("CDP AXTree payload is missing a 'nodes' list")
        meta_extra = {k: v for k, v in doc.items() if k in ("url", "title", "target_id")}
    else:
        raise CaptureError(f"malformed CDP AXTree payload: expected dict or list, got {type(doc).__name__}")

    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    referenced_children: set[str] = set()
    for idx, n in enumerate(nodes):
        if not isinstance(n, dict):
            continue
        nid = str(n.get("nodeId") if n.get("nodeId") is not None else idx)
        if nid not in by_id:
            by_id[nid] = n
            order.append(nid)
        cids = n.get("childIds")
        if isinstance(cids, list):
            for cid in cids:
                referenced_children.add(str(cid))

    if not order:
        raise CaptureError("CDP AXTree contains no nodes")

    # Root is the first node not referenced as a child (or order[0])
    root_id = next((nid for nid in order if nid not in referenced_children), order[0])

    visited: set[str] = set()
    emitted = 0

    def build(nid: str, depth: int, is_root: bool = False) -> list[Element]:
        nonlocal emitted
        if nid in visited or depth > max_depth or emitted >= max_nodes:
            return []
        node = by_id.get(nid)
        if node is None:
            return []
        visited.add(nid)

        raw_role = str(_ax_val(node.get("role")) or "")
        role = normalize_cdp_role(raw_role)
        ignored = bool(node.get("ignored", False))
        raw_children = node.get("childIds") if isinstance(node.get("childIds"), list) else []

        if ignored and not is_root:
            if _is_hidden_ignored(node):
                return []
            lifted: list[Element] = []
            for cid in raw_children:
                lifted.extend(build(str(cid), depth, is_root=False))
            return lifted

        if raw_role.lower() in ("inlinetextbox", "listmarker", "linebreak") and not is_root:
            return []

        props = _ax_props(node)
        if props.get("hidden") is True and not is_root:
            return []

        name = norm_space(str(_ax_val(node.get("name")) or ""))
        raw_val = _ax_val(node.get("value"))
        value = None if raw_val is None else str(raw_val)
        description = norm_space(str(_ax_val(node.get("description")) or ""))

        states: dict[str, Any] = {}
        if "disabled" in props and isinstance(props["disabled"], bool):
            states["enabled"] = not props["disabled"]
        elif "enabled" in props and isinstance(props["enabled"], bool):
            states["enabled"] = props["enabled"]

        for key in ("focused", "focusable", "required", "readonly", "multiline",
                    "multiselectable", "modal", "expanded", "selected", "editable"):
            if key in props and isinstance(props[key], bool):
                states[key] = props[key]

        for tri_key in ("checked", "pressed"):
            if tri_key in props:
                tri = _bool_tristate(props[tri_key])
                if tri is not None:
                    states[tri_key] = tri

        if "invalid" in props:
            inv = str(props["invalid"]).strip().lower()
            if inv not in ("", "false", "none"):
                states["invalid"] = True
        if "level" in props and isinstance(props["level"], (int, float)) and not isinstance(props["level"], bool):
            states["level"] = int(props["level"])
        if props.get("offscreen") is True:
            states["offscreen"] = True

        attrs: dict[str, Any] = {}
        if props.get("url"):
            attrs["href"] = str(props["url"])
        for k_src, k_dst in (("valueMin", "min"), ("valuemin", "min"), ("valueMax", "max"), ("valuemax", "max"),
                             ("autocomplete", "autocomplete"), ("placeholder", "placeholder")):
            if props.get(k_src) is not None:
                attrs[k_dst] = props[k_src]
        inp_type = props.get("inputType") or props.get("type")
        if isinstance(inp_type, str) and inp_type:
            attrs["type"] = inp_type.lower()
            if inp_type.lower() == "password":
                states["protected"] = True
        if node.get("backendDOMNodeId") is not None:
            attrs["backend_dom_node_id"] = node["backendDOMNodeId"]
        if node.get("nodeId") is not None:
            attrs["cdp_node_id"] = str(node["nodeId"])

        automation_id = str(
            node.get("automation_id")
            or props.get("automationId")
            or props.get("testId")
            or props.get("data-testid")
            or props.get("domId")
            or props.get("id")
            or ""
        ).strip()
        class_name = str(node.get("className") or props.get("className") or props.get("class") or "").strip()

        bounds = None
        for bkey in ("bounds", "boundingBox", "rect", "box"):
            if node.get(bkey) is not None:
                bounds = Bounds.parse(node[bkey])
                if bounds is not None:
                    break
        if bounds is None and "bounds" in props:
            bounds = Bounds.parse(props["bounds"])

        # Determine before recursing whether this node is a transparent wrapper
        is_transparent_wrapper = (
            not is_root
            and role in ("generic", "none")
            and not name
            and not automation_id
            and not states
            and value is None
        )

        # Reserve node budget pre-order for non-wrapper elements so deep trees respect max_nodes
        reserved = False
        if not is_transparent_wrapper:
            if emitted >= max_nodes:
                return []
            emitted += 1
            reserved = True

        # Collect children
        children: list[Element] = []
        for cid in raw_children:
            if emitted >= max_nodes:
                break
            children.extend(build(str(cid), depth + 1, is_root=False))

        # Prune redundant text nodes inside NAME_FROM_CONTENT controls (matches HTML adapter)
        if role in NAME_FROM_CONTENT and name and children:
            before_n = len(children)
            children = [c for c in children if not (c.role == "text" and norm_space(c.name) == name)]
            emitted -= before_n - len(children)

        # Flatten unlabelled generic/none wrappers
        if is_transparent_wrapper:
            return children

        if role == "text" and not name and not children and not is_root:
            if reserved:
                emitted -= 1
            return []

        actions = default_actions(role, states)
        return [Element(
            role="document" if is_root and role in ("generic", "none", "unknown") else role,
            name=name,
            automation_id=automation_id,
            class_name=class_name,
            value=value,
            bounds=bounds,
            states=states,
            actions=actions,
            children=children,
            source_role=raw_role,
            attrs=attrs,
            description=description,
        )]

    built = build(root_id, 0, is_root=True)
    root_el = built[0] if built else Element(role="document", name=title)
    eff_title = title or str(meta_extra.get("title") or "") or root_el.name
    eff_url = url or str(meta_extra.get("url") or "")
    meta: dict[str, Any] = {"adapter": "cdp"}
    if eff_url:
        meta["url"] = eff_url
    if meta_extra.get("target_id"):
        meta["target_id"] = meta_extra["target_id"]
    return UITree(root=root_el, platform="cdp", source=source or eff_url, title=eff_title, meta=meta)


def _dom_node_to_html(node: dict[str, Any]) -> str:
    """Serialize a CDP ``DOM.Node`` tree into HTML so :func:`html_to_tree` can normalize it."""
    if not isinstance(node, dict):
        return ""
    raw_ntype = node.get("nodeType", 1)
    try:
        ntype = int(raw_ntype)
    except (TypeError, ValueError):
        return ""
    if ntype == 3:  # TEXT_NODE
        return _html.escape(str(node.get("nodeValue") or ""), quote=False)
    if ntype in (9, 11):  # DOCUMENT_NODE / DOCUMENT_FRAGMENT_NODE
        return "".join(_dom_node_to_html(c) for c in (node.get("children") or []) if isinstance(c, dict))
    if ntype != 1:  # ELEMENT_NODE
        return ""
    raw_tag = str(node.get("localName") or node.get("nodeName") or "div").lower()
    tag = raw_tag if _TAG_NAME_RE.match(raw_tag) else "div"
    raw_attrs = node.get("attributes") or []
    attr_parts: list[str] = []
    if isinstance(raw_attrs, list):
        for i in range(0, len(raw_attrs) - 1, 2):
            k = str(raw_attrs[i])
            if not _TAG_NAME_RE.match(k):
                continue
            v = _html.escape(str(raw_attrs[i + 1]), quote=True)
            attr_parts.append(f'{k}="{v}"')
    open_tag = f"<{tag}" + (" " + " ".join(attr_parts) if attr_parts else "") + ">"
    if tag in ("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"):
        return open_tag
    inner = "".join(_dom_node_to_html(c) for c in (node.get("children") or []) if isinstance(c, dict))
    if isinstance(node.get("contentDocument"), dict):
        inner += _dom_node_to_html(node["contentDocument"])
    return f"{open_tag}{inner}</{tag}>"


# ========================================================================================
# CDPAdapter & Public Entry Point
# ========================================================================================

class CDPAdapter:
    """Connects to a live Chromium CDP endpoint and captures its accessibility/DOM tree."""

    def __init__(
        self,
        url: str = "cdp://127.0.0.1:9222",
        *,
        target: str | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.url = url
        self.endpoint = parse_cdp_url(url, target=target)
        self.timeout = float(timeout)
        self._next_id = 0

    def discover(self) -> list[dict[str, Any]]:
        """Discover debuggable targets via CDP HTTP discovery."""
        return discover_targets(self.endpoint.http_base, timeout=self.timeout)

    def select_target(self, target: str | None = None) -> dict[str, Any]:
        """Find the WebSocket target (direct URL or HTTP discovery)."""
        if self.endpoint.ws_url:
            return {
                "id": "direct",
                "type": "page",
                "title": "",
                "url": self.endpoint.ws_url,
                "webSocketDebuggerUrl": self.endpoint.ws_url,
            }
        targets = self.discover()
        filt = target if target is not None else self.endpoint.target_filter
        return select_target(targets, target_filter=filt)

    def _send_command(
        self,
        ws: WebSocketClient,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._next_id += 1
        cmd_id = self._next_id
        payload: dict[str, Any] = {"id": cmd_id, "method": method}
        if params is not None:
            payload["params"] = params
        ws.send_text(json.dumps(payload))

        deadline = time.monotonic() + self.timeout
        while True:
            raw = ws.recv_text(deadline=deadline)
            try:
                msg = json.loads(raw)
            except ValueError as exc:
                raise CaptureError(f"malformed JSON from CDP server: {exc}") from exc
            if not isinstance(msg, dict):
                continue
            if msg.get("id") != cmd_id:
                continue  # ignore asynchronous CDP events or unrelated responses
            if "error" in msg and msg["error"] is not None:
                err = msg["error"]
                detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                raise _CDPMethodError(f"CDP {method} failed: {detail}")
            result = msg.get("result")
            return result if isinstance(result, dict) else {}

    def capture(self, *, max_depth: int = 25, max_nodes: int = 4000) -> UITree:
        """Capture the target page as a unified :class:`UITree`."""
        chosen = self.select_target()
        ws_url = str(chosen["webSocketDebuggerUrl"])
        page_title = str(chosen.get("title") or "")
        page_url = str(chosen.get("url") or "")
        target_id = str(chosen.get("id") or "")

        with WebSocketClient(ws_url, timeout=self.timeout) as ws:
            # 1. Primary: Accessibility.getFullAXTree
            try:
                try:
                    self._send_command(ws, "Accessibility.enable")
                except _CDPMethodError:
                    pass
                try:
                    ax_res = self._send_command(ws, "Accessibility.getFullAXTree", {"depth": max_depth})
                except _CDPMethodError:
                    ax_res = self._send_command(ws, "Accessibility.getFullAXTree")
                nodes = ax_res.get("nodes")
                if isinstance(nodes, list) and nodes:
                    return parse_cdp_ax_tree(
                        {"nodes": nodes, "title": page_title, "url": page_url, "target_id": target_id},
                        title=page_title,
                        url=page_url,
                        source=self.url,
                        max_depth=max_depth,
                        max_nodes=max_nodes,
                    )
            except _CDPMethodError:
                pass

            # 2. Fallback: DOM.getDocument
            try:
                dom_res = self._send_command(ws, "DOM.getDocument", {"depth": -1, "pierce": True})
                dom_root = dom_res.get("root")
                if isinstance(dom_root, dict):
                    html_str = _dom_node_to_html(dom_root)
                    if html_str.strip():
                        tree = html_to_tree(html_str, source=self.url)
                        tree.platform = "cdp"
                        tree.title = tree.title or page_title
                        tree.meta = {**tree.meta, "adapter": "cdp", "fallback": "DOM.getDocument", "url": page_url}
                        return tree
            except _CDPMethodError:
                pass

            # 3. Fallback: Runtime.evaluate DOM snapshot
            eval_res = self._send_command(
                ws,
                "Runtime.evaluate",
                {
                    "expression": "document.documentElement ? document.documentElement.outerHTML : ''",
                    "returnByValue": True,
                },
            )
            val = (eval_res.get("result") or {}).get("value") if isinstance(eval_res.get("result"), dict) else None
            if isinstance(val, str) and val.strip():
                tree = html_to_tree(val, source=self.url)
                tree.platform = "cdp"
                tree.title = tree.title or page_title
                tree.meta = {**tree.meta, "adapter": "cdp", "fallback": "Runtime.evaluate", "url": page_url}
                return tree

        raise CaptureError("CDP capture failed: AXTree, DOM.getDocument, and Runtime.evaluate all returned empty results")


def capture_cdp(
    url: str = "cdp://127.0.0.1:9222",
    *,
    target: str | None = None,
    max_depth: int = 25,
    max_nodes: int = 4000,
    timeout: float = 15.0,
) -> UITree:
    """Capture a live Chromium page via CDP into a normalized :class:`UITree`."""
    return CDPAdapter(url, target=target, timeout=timeout).capture(max_depth=max_depth, max_nodes=max_nodes)


__all__ = [
    "CDPAdapter",
    "CDPEndpoint",
    "WebSocketClient",
    "capture_cdp",
    "discover_targets",
    "is_cdp_source",
    "looks_like_cdp",
    "normalize_cdp_role",
    "parse_cdp_ax_tree",
    "parse_cdp_url",
    "select_target",
]
