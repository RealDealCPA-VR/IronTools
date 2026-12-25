"""TOML loading: ``tomllib`` on Python 3.11+, with a small fallback parser for 3.10.

The fallback supports the subset used by dependency manifests and lock files: tables,
dotted table headers, arrays of tables, dotted keys, basic/literal (multi-line) strings,
integers, floats, booleans, multi-line arrays and inline tables.
"""

from __future__ import annotations

import re
from typing import Any

try:  # pragma: no cover - exercised implicitly on 3.11+
    import tomllib as _tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    _tomllib = None  # type: ignore[assignment]


class TomlError(ValueError):
    pass


def loads(text: str) -> dict[str, Any]:
    text = text.lstrip("\ufeff")
    if _tomllib is not None:
        try:
            return _tomllib.loads(text)
        except _tomllib.TOMLDecodeError as exc:
            raise TomlError(str(exc)) from exc
    return loads_fallback(text)


def loads_fallback(text: str) -> dict[str, Any]:
    return _Parser(text).parse()


_BARE_KEY = re.compile(r"[A-Za-z0-9_\-]+")
_DATETIME_SPACE_RE = re.compile(r"\d{4}-\d{2}-\d{2}[ Tt]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[Zz]|[+-]\d{2}:\d{2})?")


class _Parser:
    def __init__(self, text: str) -> None:
        self.s = text.lstrip("\ufeff").replace("\r\n", "\n")
        self.i = 0
        self.root: dict[str, Any] = {}

    # ---------------------------------------------------------------- helpers
    def peek(self, n: int = 1) -> str:
        return self.s[self.i : self.i + n]

    def eof(self) -> bool:
        return self.i >= len(self.s)

    def skip_ws(self, newlines: bool = False) -> None:
        while not self.eof():
            c = self.s[self.i]
            if c in " \t" or (newlines and c in "\n"):
                self.i += 1
            elif c == "#":
                while not self.eof() and self.s[self.i] != "\n":
                    self.i += 1
            else:
                break

    def expect(self, ch: str) -> None:
        if self.peek(len(ch)) != ch:
            line = self.s.count("\n", 0, self.i) + 1
            raise TomlError(f"expected {ch!r} at line {line}")
        self.i += len(ch)

    # ---------------------------------------------------------------- grammar
    def parse(self) -> dict[str, Any]:
        current = self.root
        while True:
            self.skip_ws(newlines=True)
            if self.eof():
                break
            if self.peek(2) == "[[":
                self.i += 2
                keys = self.parse_key()
                self.skip_ws()
                self.expect("]]")
                parent = self._walk(self.root, keys[:-1])
                arr = parent.setdefault(keys[-1], [])
                if not isinstance(arr, list):
                    raise TomlError(f"{'.'.join(keys)} is not an array of tables")
                current = {}
                arr.append(current)
            elif self.peek() == "[":
                self.i += 1
                keys = self.parse_key()
                self.skip_ws()
                self.expect("]")
                current = self._walk(self.root, keys)
            else:
                keys = self.parse_key()
                self.skip_ws()
                self.expect("=")
                self.skip_ws()
                value = self.parse_value()
                target = self._walk(current, keys[:-1])
                target[keys[-1]] = value
            self.skip_ws()
            if not self.eof() and self.peek() != "\n":
                line = self.s.count("\n", 0, self.i) + 1
                raise TomlError(f"unexpected content at line {line}")
        return self.root

    def _walk(self, base: dict[str, Any], keys: list[str]) -> dict[str, Any]:
        cur = base
        for k in keys:
            nxt = cur.setdefault(k, {})
            if isinstance(nxt, list):
                if not nxt:
                    nxt.append({})
                nxt = nxt[-1]
            if not isinstance(nxt, dict):
                raise TomlError(f"key {k!r} is not a table")
            cur = nxt
        return cur

    def parse_key(self) -> list[str]:
        keys: list[str] = []
        while True:
            self.skip_ws()
            c = self.peek()
            if c == '"':
                keys.append(self.parse_basic_string())
            elif c == "'":
                keys.append(self.parse_literal_string())
            else:
                m = _BARE_KEY.match(self.s, self.i)
                if not m:
                    line = self.s.count("\n", 0, self.i) + 1
                    raise TomlError(f"invalid key at line {line}")
                keys.append(m.group(0))
                self.i = m.end()
            self.skip_ws()
            if self.peek() == ".":
                self.i += 1
                continue
            return keys

    def parse_value(self) -> Any:
        c = self.peek()
        if self.peek(3) == '"""':
            return self.parse_ml_basic()
        if self.peek(3) == "'''":
            return self.parse_ml_literal()
        if c == '"':
            return self.parse_basic_string()
        if c == "'":
            return self.parse_literal_string()
        if c == "[":
            return self.parse_array()
        if c == "{":
            return self.parse_inline_table()
        if self.s.startswith("true", self.i) and (self.i + 4 >= len(self.s) or self.s[self.i + 4] in " \t\n,#]}"):
            self.i += 4
            return True
        if self.s.startswith("false", self.i) and (self.i + 5 >= len(self.s) or self.s[self.i + 5] in " \t\n,#]}"):
            self.i += 5
            return False
        dm = _DATETIME_SPACE_RE.match(self.s, self.i)
        if dm:
            self.i = dm.end()
            return dm.group(0)
        m = re.compile(r"[0-9A-Za-z_+\-.:]+").match(self.s, self.i)
        if not m:
            line = self.s.count("\n", 0, self.i) + 1
            raise TomlError(f"invalid value at line {line}")
        self.i = m.end()
        tok = m.group(0).replace("_", "")
        for conv in (int, float):
            try:
                return conv(tok)
            except ValueError:
                pass
        if tok.startswith(("0x", "0o", "0b")):
            try:
                return int(tok, 0)
            except ValueError as exc:
                line = self.s.count("\n", 0, self.i) + 1
                raise TomlError(f"invalid integer {m.group(0)!r} at line {line}") from exc
        return m.group(0)  # dates etc. kept as strings

    def parse_basic_string(self) -> str:
        self.expect('"')
        out: list[str] = []
        while True:
            if self.eof():
                raise TomlError("unterminated string")
            c = self.s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\":
                out.append(self._escape())
                continue
            if c == "\n":
                raise TomlError("newline in string")
            out.append(c)
            self.i += 1

    def _escape(self) -> str:
        self.i += 1
        if self.eof():
            raise TomlError("unterminated escape sequence")
        c = self.s[self.i]
        self.i += 1
        simple = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "b": "\b", "f": "\f"}
        if c in simple:
            return simple[c]
        if c in "uU":
            n = 4 if c == "u" else 8
            code = self.s[self.i : self.i + n]
            if len(code) != n:
                raise TomlError(f"incomplete unicode escape \\{c}{code}")
            self.i += n
            try:
                return chr(int(code, 16))
            except ValueError as exc:
                raise TomlError(f"invalid unicode escape \\{c}{code}") from exc
        raise TomlError(f"bad escape \\{c}")

    def parse_literal_string(self) -> str:
        self.expect("'")
        end = self.s.find("'", self.i)
        if end < 0:
            raise TomlError("unterminated literal string")
        val = self.s[self.i : end]
        if "\n" in val:
            raise TomlError("newline in literal string")
        self.i = end + 1
        return val

    def parse_ml_basic(self) -> str:
        self.expect('"""')
        if self.peek() == "\n":
            self.i += 1
        out: list[str] = []
        while True:
            if self.eof():
                raise TomlError("unterminated multi-line string")
            if self.peek(3) == '"""':
                q = 0
                while self.i + q < len(self.s) and self.s[self.i + q] == '"' and q < 5:
                    q += 1
                if q > 3:
                    out.append('"' * (q - 3))
                self.i += q
                return "".join(out)
            c = self.s[self.i]
            if c == "\\":
                j = self.i + 1
                while j < len(self.s) and self.s[j] in " \t":
                    j += 1
                if j < len(self.s) and self.s[j] == "\n":
                    self.i = j + 1
                    while not self.eof() and self.s[self.i] in " \t\n":
                        self.i += 1
                    continue
                out.append(self._escape())
                continue
            out.append(c)
            self.i += 1

    def parse_ml_literal(self) -> str:
        self.expect("'''")
        if self.peek() == "\n":
            self.i += 1
        end = self.s.find("'''", self.i)
        if end < 0:
            raise TomlError("unterminated multi-line literal")
        q = 3
        while end + q < len(self.s) and self.s[end + q] == "'" and q < 5:
            q += 1
        val = self.s[self.i : end] + "'" * (q - 3)
        self.i = end + q
        return val

    def parse_array(self) -> list[Any]:
        self.expect("[")
        out: list[Any] = []
        while True:
            self.skip_ws(newlines=True)
            if self.peek() == "]":
                self.i += 1
                return out
            out.append(self.parse_value())
            self.skip_ws(newlines=True)
            if self.peek() == ",":
                self.i += 1
                continue
            self.skip_ws(newlines=True)
            self.expect("]")
            return out

    def parse_inline_table(self) -> dict[str, Any]:
        self.expect("{")
        out: dict[str, Any] = {}
        self.skip_ws()
        if self.peek() == "}":
            self.i += 1
            return out
        while True:
            keys = self.parse_key()
            self.skip_ws()
            self.expect("=")
            self.skip_ws()
            val = self.parse_value()
            self._walk(out, keys[:-1])[keys[-1]] = val
            self.skip_ws()
            if self.peek() == ",":
                self.i += 1
                self.skip_ws()
                continue
            self.expect("}")
            return out
