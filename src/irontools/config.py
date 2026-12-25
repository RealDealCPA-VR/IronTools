"""Shared workspace configuration loader (``irontools.toml``) with Python 3.10 fallback."""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

try:
    import tomllib as _tomllib
except ModuleNotFoundError:  # Python 3.10
    _tomllib = None  # type: ignore[assignment]

CONFIG_FILENAME = "irontools.toml"
WORKSPACE_DIRNAME = ".irontools"


class ConfigError(ValueError):
    """Raised when an ``irontools.toml`` file is missing or malformed."""


DEFAULT_CONFIG: dict[str, Any] = {
    "workspace": {
        "name": "workspace",
        "traces_dir": ".irontools/traces",
        "artifacts_dir": ".irontools/artifacts",
        "cache_dir": ".irontools/cache",
    },
    "verify": {
        "format": "text",
        "fail_on_warnings": False,
    },
    "optimize": {
        "min_examples": 2,
        "accuracy_threshold": 1.0,
    },
    "context": {
        "default_budget": 4000,
        "strategy": "optimizer",
    },
    "ui": {
        "host": "127.0.0.1",
        "port": 8765,
    },
    "mcp": {
        "workspace": ".",
    },
}


# ---------------------------------------------------------------------------
# Minimal zero-dependency TOML parser (fallback for Python 3.10)
# ---------------------------------------------------------------------------

_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
_INT_RE = re.compile(r"^[+-]?(?:0|[1-9](?:_?[0-9])*)$")
_HEX_RE = re.compile(r"^0x[0-9A-Fa-f](?:_?[0-9A-Fa-f])*$")
_OCT_RE = re.compile(r"^0o[0-7](?:_?[0-7])*$")
_BIN_RE = re.compile(r"^0b[01](?:_?[01])*$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*)?[eE][+-]?[0-9](?:_?[0-9])*|"
    r"(?:0|[1-9](?:_?[0-9])*)\.[0-9](?:_?[0-9])*)$"
)


class _TomlParser:
    """Clean recursive-descent subset TOML parser supporting tables, scalars, arrays, and inline tables."""

    def __init__(self, text: str) -> None:
        if text.startswith("\ufeff"):
            text = text[1:]
        self.src = text.replace("\r\n", "\n")
        self.n = len(self.src)
        self.pos = 0
        self.line = 1

    def _err(self, msg: str) -> ConfigError:
        return ConfigError(f"TOML parse error at line {self.line}: {msg}")

    def _peek(self, offset: int = 0) -> str:
        idx = self.pos + offset
        return self.src[idx] if idx < self.n else ""

    def _advance(self, count: int = 1) -> str:
        out = self.src[self.pos : self.pos + count]
        self.line += out.count("\n")
        self.pos += count
        return out

    def _skip_ws(self) -> None:
        while self.pos < self.n and self.src[self.pos] in (" ", "\t"):
            self.pos += 1

    def _skip_ws_and_comments(self, *, newlines: bool = True) -> None:
        while self.pos < self.n:
            ch = self.src[self.pos]
            if ch in (" ", "\t"):
                self.pos += 1
            elif ch == "\n" and newlines:
                self.pos += 1
                self.line += 1
            elif ch == "#":
                while self.pos < self.n and self.src[self.pos] != "\n":
                    self.pos += 1
            else:
                break

    def _expect_line_end(self) -> None:
        self._skip_ws()
        if self.pos >= self.n:
            return
        ch = self.src[self.pos]
        if ch == "#":
            while self.pos < self.n and self.src[self.pos] != "\n":
                self.pos += 1
        if self.pos < self.n:
            if self.src[self.pos] == "\n":
                self._advance(1)
            else:
                raise self._err(f"unexpected trailing character {self.src[self.pos]!r}")

    def parse(self) -> dict[str, Any]:
        root: dict[str, Any] = {}
        current: dict[str, Any] = root
        explicit_tables: set[tuple[str, ...]] = set()

        while True:
            self._skip_ws_and_comments(newlines=True)
            if self.pos >= self.n:
                break
            ch = self._peek()
            if ch == "[":
                if self._peek(1) == "[":
                    raise self._err("array of tables '[[...]]' is not supported by minimal fallback")
                self._advance(1)
                self._skip_ws()
                keys = self._parse_key_path()
                self._skip_ws()
                if self._peek() != "]":
                    raise self._err("expected ']' to close table header")
                self._advance(1)
                self._expect_line_end()
                key_tuple = tuple(keys)
                if key_tuple in explicit_tables:
                    raise self._err(f"duplicate table header [{'.'.join(keys)}]")
                explicit_tables.add(key_tuple)
                current = self._ensure_table(root, keys)
            else:
                keys = self._parse_key_path()
                self._skip_ws()
                if self._peek() != "=":
                    raise self._err(f"expected '=' after key {'.'.join(keys)!r}")
                self._advance(1)
                self._skip_ws()
                value = self._parse_value()
                self._expect_line_end()
                target = self._ensure_table(current, keys[:-1]) if len(keys) > 1 else current
                leaf = keys[-1]
                if leaf in target:
                    raise self._err(f"duplicate key {leaf!r}")
                target[leaf] = value

        return root

    def _ensure_table(self, base: dict[str, Any], keys: list[str]) -> dict[str, Any]:
        cur = base
        for k in keys:
            existing = cur.get(k)
            if existing is None:
                nxt: dict[str, Any] = {}
                cur[k] = nxt
                cur = nxt
            elif isinstance(existing, dict):
                cur = existing
            else:
                raise self._err(f"key {k!r} already defined as non-table")
        return cur

    def _parse_key_path(self) -> list[str]:
        keys = [self._parse_single_key()]
        while True:
            self._skip_ws()
            if self._peek() == ".":
                self._advance(1)
                self._skip_ws()
                keys.append(self._parse_single_key())
            else:
                break
        return keys

    def _parse_single_key(self) -> str:
        ch = self._peek()
        if ch == '"':
            return self._parse_basic_string(multiline=False)
        if ch == "'":
            return self._parse_literal_string(multiline=False)
        m = _BARE_KEY_RE.match(self.src, self.pos)
        if not m:
            raise self._err(f"invalid key starting with {ch!r}")
        self.pos = m.end()
        return m.group(0)

    def _parse_value(self) -> Any:
        ch = self._peek()
        if not ch or ch == "\n":
            raise self._err("expected value")
        if ch == '"':
            if self.src[self.pos : self.pos + 3] == '"""':
                return self._parse_basic_string(multiline=True)
            return self._parse_basic_string(multiline=False)
        if ch == "'":
            if self.src[self.pos : self.pos + 3] == "'''":
                return self._parse_literal_string(multiline=True)
            return self._parse_literal_string(multiline=False)
        if ch == "[":
            return self._parse_array()
        if ch == "{":
            return self._parse_inline_table()
        return self._parse_bare_scalar()

    def _parse_basic_string(self, *, multiline: bool) -> str:
        delim = '"""' if multiline else '"'
        self._advance(len(delim))
        if multiline and self._peek() == "\n":
            self._advance(1)
        out: list[str] = []
        while self.pos < self.n:
            if self.src[self.pos : self.pos + len(delim)] == delim:
                self._advance(len(delim))
                return "".join(out)
            ch = self._peek()
            if ch == "\n" and not multiline:
                raise self._err("unterminated basic string")
            if ch == "\\":
                self._advance(1)
                esc = self._peek()
                if multiline and esc in (" ", "\t", "\n"):
                    while self.pos < self.n and self.src[self.pos] in (" ", "\t", "\n"):
                        self._advance(1)
                    continue
                self._advance(1)
                escapes = {
                    '"': '"',
                    "\\": "\\",
                    "n": "\n",
                    "r": "\r",
                    "t": "\t",
                    "b": "\b",
                    "f": "\f",
                }
                if esc in escapes:
                    out.append(escapes[esc])
                elif esc == "u":
                    hex_str = self._advance(4)
                    if len(hex_str) != 4 or not all(c in "0123456789abcdefABCDEF" for c in hex_str):
                        raise self._err(f"invalid \\u escape {hex_str!r}")
                    cp = int(hex_str, 16)
                    if 0xD800 <= cp <= 0xDFFF:
                        raise self._err(f"invalid surrogate code point U+{cp:04X}")
                    out.append(chr(cp))
                elif esc == "U":
                    hex_str = self._advance(8)
                    if len(hex_str) != 8 or not all(c in "0123456789abcdefABCDEF" for c in hex_str):
                        raise self._err(f"invalid \\U escape {hex_str!r}")
                    cp = int(hex_str, 16)
                    if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                        raise self._err(f"invalid Unicode scalar value U+{cp:08X}")
                    out.append(chr(cp))
                else:
                    raise self._err(f"unknown escape sequence '\\{esc}'")
            else:
                out.append(self._advance(1))
        raise self._err("unterminated basic string")

    def _parse_literal_string(self, *, multiline: bool) -> str:
        delim = "'''" if multiline else "'"
        self._advance(len(delim))
        if multiline and self._peek() == "\n":
            self._advance(1)
        start = self.pos
        while self.pos < self.n:
            if self.src[self.pos : self.pos + len(delim)] == delim:
                val = self.src[start : self.pos]
                self._advance(len(delim))
                return val
            if self._peek() == "\n" and not multiline:
                raise self._err("unterminated literal string")
            self._advance(1)
        raise self._err("unterminated literal string")

    def _parse_array(self) -> list[Any]:
        self._advance(1)  # '['
        items: list[Any] = []
        while True:
            self._skip_ws_and_comments(newlines=True)
            if self.pos >= self.n:
                raise self._err("unterminated array")
            if self._peek() == "]":
                self._advance(1)
                return items
            items.append(self._parse_value())
            self._skip_ws_and_comments(newlines=True)
            ch = self._peek()
            if ch == ",":
                self._advance(1)
            elif ch == "]":
                self._advance(1)
                return items
            else:
                raise self._err(f"expected ',' or ']' in array, got {ch!r}")

    def _parse_inline_table(self) -> dict[str, Any]:
        self._advance(1)  # '{'
        table: dict[str, Any] = {}
        self._skip_ws()
        if self._peek() == "}":
            self._advance(1)
            return table
        while True:
            self._skip_ws()
            keys = self._parse_key_path()
            self._skip_ws()
            if self._peek() != "=":
                raise self._err("expected '=' in inline table")
            self._advance(1)
            self._skip_ws()
            val = self._parse_value()
            target = self._ensure_table(table, keys[:-1]) if len(keys) > 1 else table
            if keys[-1] in target:
                raise self._err(f"duplicate key {keys[-1]!r} in inline table")
            target[keys[-1]] = val
            self._skip_ws()
            ch = self._peek()
            if ch == ",":
                self._advance(1)
            elif ch == "}":
                self._advance(1)
                return table
            else:
                raise self._err(f"expected ',' or '}}' in inline table, got {ch!r}")

    def _parse_bare_scalar(self) -> Any:
        start = self.pos
        while self.pos < self.n and self.src[self.pos] not in (" ", "\t", "\n", ",", "]", "}", "#"):
            self.pos += 1
        token = self.src[start : self.pos]
        if not token:
            raise self._err("expected scalar value")
        if token == "true":
            return True
        if token == "false":
            return False
        if token in ("inf", "+inf"):
            return float("inf")
        if token == "-inf":
            return float("-inf")
        if token in ("nan", "+nan", "-nan"):
            return float("nan")
        if _HEX_RE.match(token):
            return int(token.replace("_", ""), 16)
        if _OCT_RE.match(token):
            return int(token.replace("_", ""), 8)
        if _BIN_RE.match(token):
            return int(token.replace("_", ""), 2)
        if _INT_RE.match(token):
            return int(token.replace("_", ""), 10)
        if _FLOAT_RE.match(token):
            return float(token.replace("_", ""))
        raise self._err(f"invalid TOML value {token!r}")


def parse_toml_fallback(text: str) -> dict[str, Any]:
    """Parse a TOML string using the stdlib-only Python 3.10 fallback parser."""
    return _TomlParser(text).parse()


def loads_toml(text: str, *, force_fallback: bool = False) -> dict[str, Any]:
    """Parse TOML text using stdlib ``tomllib`` on Python 3.11+ or the built-in fallback on 3.10."""
    if text.startswith("\ufeff"):
        text = text[1:]
    if _tomllib is not None and not force_fallback:
        try:
            data = _tomllib.loads(text)
        except Exception as exc:  # noqa: BLE001
            raise ConfigError(f"failed to parse TOML: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError("TOML document root must be a table")
        return data
    return parse_toml_fallback(text)


# ---------------------------------------------------------------------------
# Workspace config discovery, loading, and initialization
# ---------------------------------------------------------------------------

def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def discover_config(start_dir: str | Path | None = None) -> Path | None:
    """Search upwards from ``start_dir`` (or CWD) for ``irontools.toml``."""
    cur = Path(start_dir).resolve() if start_dir is not None else Path.cwd().resolve()
    if cur.is_file():
        cur = cur.parent
    for directory in (cur, *cur.parents):
        direct = directory / CONFIG_FILENAME
        if direct.is_file():
            return direct
        nested = directory / WORKSPACE_DIRNAME / CONFIG_FILENAME
        if nested.is_file():
            return nested
    return None


def load_config(
    path: str | Path | None = None,
    *,
    start_dir: str | Path | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """Load and merge ``irontools.toml`` with defaults.

    Returns ``(config_dict, config_path)``. If no config file is found and no
    explicit ``path`` was given, returns ``(DEFAULT_CONFIG copy, None)``.
    """
    cfg_path: Path | None
    if path is not None:
        cfg_path = Path(path).expanduser().resolve()
        if not cfg_path.is_file():
            raise ConfigError(f"config file not found: {cfg_path}")
    else:
        cfg_path = discover_config(start_dir)

    if cfg_path is None:
        return copy.deepcopy(DEFAULT_CONFIG), None

    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"could not read config file {cfg_path}: {exc}") from exc

    parsed = loads_toml(raw_text)
    return _deep_merge(DEFAULT_CONFIG, parsed), cfg_path


def _escape_toml_string(value: str) -> str:
    out: list[str] = []
    escapes = {
        "\\": "\\\\",
        '"': '\\"',
        "\b": "\\b",
        "\f": "\\f",
        "\n": "\\n",
        "\r": "\\r",
        "\t": "\\t",
    }
    for ch in value:
        if ch in escapes:
            out.append(escapes[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def render_starter_config(workspace_name: str = "workspace") -> str:
    """Generate a clean starter ``irontools.toml`` file."""
    safe_name = _escape_toml_string(workspace_name)
    return (
        "# IronTools workspace configuration\n"
        "# Docs: https://github.com/RealDealCPA-VR/IronTools\n"
        "\n"
        "[workspace]\n"
        f'name = "{safe_name}"\n'
        'traces_dir = ".irontools/traces"\n'
        'artifacts_dir = ".irontools/artifacts"\n'
        'cache_dir = ".irontools/cache"\n'
        "\n"
        "[verify]\n"
        'format = "text"\n'
        "fail_on_warnings = false\n"
        "\n"
        "[optimize]\n"
        "min_examples = 2\n"
        "accuracy_threshold = 1.0\n"
        "\n"
        "[context]\n"
        "default_budget = 4000\n"
        'strategy = "optimizer"\n'
        "\n"
        "[ui]\n"
        'host = "127.0.0.1"\n'
        "port = 8765\n"
        "\n"
        "[mcp]\n"
        'workspace = "."\n'
    )


def init_workspace(target_dir: str | Path = ".", *, force: bool = False) -> dict[str, Any]:
    """Create ``.irontools/`` directories and a starter ``irontools.toml`` (idempotent)."""
    root = Path(target_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    ws_dir = root / WORKSPACE_DIRNAME
    created_dirs: list[str] = []
    for sub in (ws_dir, ws_dir / "traces", ws_dir / "artifacts", ws_dir / "cache"):
        if not sub.exists():
            sub.mkdir(parents=True, exist_ok=True)
            created_dirs.append(sub.relative_to(root).as_posix())

    config_path = root / CONFIG_FILENAME
    if config_path.exists() and not force:
        config_status = "exists"
    else:
        config_status = "overwritten" if config_path.exists() else "created"
        ws_name = root.name or "workspace"
        config_path.write_text(render_starter_config(ws_name), encoding="utf-8", newline="\n")

    return {
        "root": str(root),
        "workspace_dir": str(ws_dir),
        "config_path": str(config_path),
        "config_status": config_status,
        "created_dirs": created_dirs,
    }
