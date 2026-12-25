"""JSON Schema subset: loading, local ``$ref`` resolution, validation and regex-driven string generation.

Supported keywords: type (incl. lists), enum, const, minimum, maximum, exclusiveMinimum, exclusiveMaximum
(draft-4 boolean and draft-6 numeric forms), multipleOf, minLength, maxLength, pattern, format, required,
properties, additionalProperties, minProperties, maxProperties, items, minItems, maxItems, uniqueItems,
anyOf, oneOf, allOf, nullable (OpenAPI), $ref (local ``#/...`` pointers), definitions / $defs.

Formats: date, date-time, time, email, uuid, uri, ipv4, currency. ``currency`` on a string is an ISO-4217
code; on a number it is a monetary amount with at most two decimal places.
"""
from __future__ import annotations

import ipaddress
import json
import math
import random
import re
import string
from datetime import date, datetime
from pathlib import Path
from typing import Any

JSON_TYPES = ("object", "array", "string", "integer", "number", "boolean", "null")
FORMATS = ("date", "date-time", "time", "email", "uuid", "uri", "ipv4", "currency")
ISO_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF",
                  "CNY", "INR", "BRL", "MXN", "ZAR", "SGD", "HKD", "NZD", "KRW", "TRY", "AED", "SAR", "ILS",
                  "KWD", "BHD", "JOD", "CLP", "ISK", "VND", "IDR", "THB", "PHP", "MYR", "EGP", "NGN", "KES"}


class SchemaError(ValueError):
    pass


def load_schema(source: str | Path | dict[str, Any]) -> dict[str, Any]:
    if isinstance(source, dict):
        return source
    p = Path(source)
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise SchemaError(f"schema not found: {p}") from exc
    except json.JSONDecodeError as exc:
        raise SchemaError(f"{p.name}: invalid JSON ({exc.msg} at line {exc.lineno})") from exc
    if not isinstance(data, dict):
        raise SchemaError("schema must be a JSON object")
    return data


def resolve(schema: Any, root: dict[str, Any], _depth: int = 0) -> dict[str, Any]:
    """Follow ``$ref`` chains (local JSON pointers only)."""
    if schema is True or schema is None:
        return {}
    if schema is False:
        return {"not": {}}
    if not isinstance(schema, dict):
        raise SchemaError(f"schema node must be an object, got {type(schema).__name__}")
    while "$ref" in schema:
        if _depth > 50:
            raise SchemaError("$ref chain too deep (cycle?)")
        ref = schema["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#"):
            raise SchemaError(f"only local $ref supported, got {ref!r}")
        node: Any = root
        for part in [p for p in ref[1:].split("/") if p]:
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                raise SchemaError(f"unresolvable $ref {ref!r}")
        extra = {k: v for k, v in schema.items() if k != "$ref"}
        schema = {**node, **extra} if isinstance(node, dict) else node
        _depth += 1
    return schema


def merge_all_of(schema: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    """Flatten ``allOf`` into one schema (properties/required are unioned; stricter bounds win)."""
    if "allOf" not in schema:
        return schema
    out = {k: v for k, v in schema.items() if k != "allOf"}
    for sub in schema["allOf"]:
        sub = merge_all_of(resolve(sub, root), root)
        for k, v in sub.items():
            if k == "properties":
                merged_props = dict(out.get("properties", {}))
                for pk, pv in v.items():
                    if pk in merged_props and isinstance(merged_props[pk], dict) and isinstance(pv, dict):
                        merged_props[pk] = merge_all_of({"allOf": [merged_props[pk], pv]}, root)
                    else:
                        merged_props[pk] = pv
                out["properties"] = merged_props
            elif k == "required":
                out["required"] = list(dict.fromkeys([*out.get("required", []), *v]))
            elif k in ("minimum", "minLength", "minItems", "minProperties") and k in out:
                out[k] = max(out[k], v)
            elif k in ("maximum", "maxLength", "maxItems", "maxProperties") and k in out:
                out[k] = min(out[k], v)
            else:
                out.setdefault(k, v)
    return out


def schema_types(schema: dict[str, Any]) -> list[str]:
    t = schema.get("type")
    if isinstance(t, list):
        types = [x for x in t if x in JSON_TYPES]
    elif isinstance(t, str):
        types = [t]
    elif "properties" in schema or "required" in schema or "additionalProperties" in schema:
        types = ["object"]
    elif "items" in schema or "minItems" in schema:
        types = ["array"]
    elif "enum" in schema:
        types = sorted({json_type(v) for v in schema["enum"]})
    elif "const" in schema:
        types = [json_type(schema["const"])]
    elif any(k in schema for k in ("minLength", "maxLength", "pattern", "format")):
        types = ["string"]
    elif any(k in schema for k in ("minimum", "maximum", "multipleOf", "exclusiveMinimum", "exclusiveMaximum")):
        types = ["number"]
    else:
        types = []
    if schema.get("nullable") and "null" not in types:
        types = [*types, "null"]
    return types


def json_type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "integer" if v.is_integer() and abs(v) < 2 ** 63 else "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return type(v).__name__


def _type_ok(v: Any, t: str) -> bool:
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "integer":
        return (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer())
    return json_type(v) == t


def bounds(schema: dict[str, Any]) -> tuple[float | None, bool, float | None, bool]:
    """(low, low_exclusive, high, high_exclusive) understanding draft-4 and draft-6+ forms."""
    lo, hi = schema.get("minimum"), schema.get("maximum")
    lo_x = hi_x = False
    emin, emax = schema.get("exclusiveMinimum"), schema.get("exclusiveMaximum")
    if emin is True:
        lo_x = True
    elif isinstance(emin, (int, float)) and not isinstance(emin, bool):
        if lo is None or emin >= lo:
            lo, lo_x = emin, True
    if emax is True:
        hi_x = True
    elif isinstance(emax, (int, float)) and not isinstance(emax, bool):
        if hi is None or emax <= hi:
            hi, hi_x = emax, True
    return lo, lo_x, hi, hi_x


# --------------------------------------------------------------------------------------
# formats
# --------------------------------------------------------------------------------------
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TIME_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?$", re.I)
_DT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[Tt ](\d{2}:\d{2}:\d{2}(?:\.\d+)?)(Z|z|[+-]\d{2}:\d{2})$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
                       r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,}$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(//)?[^\s]+$")


def _valid_date(s: str) -> bool:
    m = _DATE_RE.match(s)
    if not m:
        return False
    try:
        date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return True
    except ValueError:
        return False


def _valid_time(s: str) -> bool:
    m = _TIME_RE.match(s)
    if not m:
        return False
    h, mi, se = int(m.group(1)), int(m.group(2)), int(m.group(3))
    tz = m.group(5)
    if tz and tz.upper() != "Z":
        th, tm = int(tz[1:3]), int(tz[4:6])
        if th > 23 or tm > 59:
            return False
    return h <= 23 and mi <= 59 and se <= 59


def check_format(value: Any, fmt: str) -> bool:
    if fmt == "currency" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return math.isfinite(value) and abs(round(value, 2) - value) < 1e-9
    if not isinstance(value, str):
        return True  # formats only constrain strings (except numeric currency)
    if fmt == "date":
        return _valid_date(value)
    if fmt == "date-time":
        m = _DT_RE.match(value)
        return bool(m) and _valid_date(m.group(1)) and _valid_time(m.group(2) + ("" if m.group(3) in "Zz" else m.group(3)))
    if fmt == "time":
        return _valid_time(value)
    if fmt == "email":
        return bool(_EMAIL_RE.match(value)) and len(value) <= 254
    if fmt == "uuid":
        return bool(_UUID_RE.match(value))
    if fmt == "uri":
        return bool(_URI_RE.match(value))
    if fmt == "ipv4":
        try:
            ipaddress.IPv4Address(value)
            return True
        except ValueError:
            return False
    if fmt == "currency":
        return value in ISO_CURRENCIES
    return True  # unknown formats are annotations


# --------------------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------------------
def validate(instance: Any, schema: dict[str, Any], root: dict[str, Any] | None = None, path: str = "$") -> list[str]:
    """Return a list of human-readable violations (empty means valid)."""
    root = root if root is not None else schema
    s = merge_all_of(resolve(schema, root), root)
    errs: list[str] = []
    if "not" in s and not validate(instance, s["not"], root, path):
        errs.append(f"{path}: must not match 'not' schema")
    if "const" in s and not _equal(instance, s["const"]):
        errs.append(f"{path}: expected const {s['const']!r}")
    if "enum" in s and not any(_equal(instance, e) for e in s["enum"]):
        errs.append(f"{path}: {_short(instance)} not in enum {s['enum']!r}")
    for key in ("anyOf", "oneOf"):
        if key in s:
            ok = [not validate(instance, sub, root, path) for sub in s[key]]
            if key == "anyOf" and not any(ok):
                errs.append(f"{path}: matches none of anyOf")
            if key == "oneOf" and sum(ok) != 1:
                errs.append(f"{path}: matches {sum(ok)} of oneOf (exactly 1 required)")
    types = schema_types(s) if "type" in s or s.get("nullable") else []
    if types and not any(_type_ok(instance, t) for t in types):
        errs.append(f"{path}: expected {'/'.join(types)}, got {json_type(instance)}")
        return errs
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if isinstance(instance, float) and not math.isfinite(instance):
            errs.append(f"{path}: non-finite number")
        lo, lo_x, hi, hi_x = bounds(s)
        if lo is not None and (instance < lo or (lo_x and instance == lo)):
            errs.append(f"{path}: {instance} {'<=' if lo_x else '<'} minimum {lo}")
        if hi is not None and (instance > hi or (hi_x and instance == hi)):
            errs.append(f"{path}: {instance} {'>=' if hi_x else '>'} maximum {hi}")
        mo = s.get("multipleOf")
        if mo and math.isfinite(instance):
            q = instance / mo
            if abs(q - round(q)) > 1e-9 * max(1.0, abs(q)):
                errs.append(f"{path}: {instance} is not a multiple of {mo}")
    if isinstance(instance, str):
        n = len(instance)
        if "minLength" in s and n < s["minLength"]:
            errs.append(f"{path}: length {n} < minLength {s['minLength']}")
        if "maxLength" in s and n > s["maxLength"]:
            errs.append(f"{path}: length {n} > maxLength {s['maxLength']}")
        if "pattern" in s and not re.search(s["pattern"], instance):
            errs.append(f"{path}: does not match pattern {s['pattern']!r}")
    if "format" in s and not check_format(instance, s["format"]):
        errs.append(f"{path}: {_short(instance)} is not a valid {s['format']}")
    if isinstance(instance, list):
        if "minItems" in s and len(instance) < s["minItems"]:
            errs.append(f"{path}: {len(instance)} items < minItems {s['minItems']}")
        if "maxItems" in s and len(instance) > s["maxItems"]:
            errs.append(f"{path}: {len(instance)} items > maxItems {s['maxItems']}")
        if s.get("uniqueItems"):
            seen: list[str] = []
            for item in instance:
                k = json.dumps(_canonical(item), sort_keys=True)
                if k in seen:
                    errs.append(f"{path}: duplicate items")
                    break
                seen.append(k)
        items = s.get("items")
        if isinstance(items, (dict, bool)):
            for i, item in enumerate(instance):
                errs.extend(validate(item, items, root, f"{path}[{i}]"))
    if isinstance(instance, dict):
        for req in s.get("required", []):
            if req not in instance:
                errs.append(f"{path}: missing required property {req!r}")
        props = s.get("properties", {})
        for k, v in instance.items():
            if k in props:
                errs.extend(validate(v, props[k], root, f"{path}.{k}"))
            else:
                ap = s.get("additionalProperties", True)
                if ap is False:
                    errs.append(f"{path}: additional property {k!r} not allowed")
                elif isinstance(ap, dict):
                    errs.extend(validate(v, ap, root, f"{path}.{k}"))
        if "minProperties" in s and len(instance) < s["minProperties"]:
            errs.append(f"{path}: fewer than {s['minProperties']} properties")
        if "maxProperties" in s and len(instance) > s["maxProperties"]:
            errs.append(f"{path}: more than {s['maxProperties']} properties")
    return errs


def is_valid(instance: Any, schema: dict[str, Any], root: dict[str, Any] | None = None) -> bool:
    return not validate(instance, schema, root)


def _canonical(v: Any) -> Any:
    if isinstance(v, bool):
        return v
    if isinstance(v, float) and math.isfinite(v) and v.is_integer():
        return int(v)
    if isinstance(v, list):
        return [_canonical(x) for x in v]
    if isinstance(v, dict):
        return {k: _canonical(val) for k, val in v.items()}
    return v


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def _short(v: Any, n: int = 40) -> str:
    r = repr(v)
    return r if len(r) <= n else r[: n - 1] + "…"


# --------------------------------------------------------------------------------------
# regex → string generator (practical subset)
# --------------------------------------------------------------------------------------
_PRINTABLE = string.ascii_letters + string.digits + " -_.,:;!?@#$%&*+=/"
_CLASS = {"d": string.digits, "w": string.ascii_letters + string.digits + "_", "s": " ",
          "D": string.ascii_letters + "-_ ", "W": " -.,:;!?@#", "S": string.ascii_letters + string.digits}


class _RegexParser:
    """Parses a regex into nodes: ('lit', chars) ('seq', [..]) ('alt', [..]) ('rep', node, lo, hi)."""

    def __init__(self, pattern: str, max_repeat: int = 4) -> None:
        self.p, self.i, self.max_repeat = pattern, 0, max_repeat

    def parse(self) -> Any:
        node = self._alt()
        if self.i < len(self.p):
            raise SchemaError(f"cannot parse pattern {self.p!r} at {self.i}")
        return node

    def _peek(self) -> str | None:
        return self.p[self.i] if self.i < len(self.p) else None

    def _alt(self) -> Any:
        branches = [self._seq()]
        while self._peek() == "|":
            self.i += 1
            branches.append(self._seq())
        return ("alt", branches) if len(branches) > 1 else branches[0]

    def _seq(self) -> Any:
        items = []
        while self._peek() not in (None, "|", ")"):
            atom = self._atom()
            if atom is None:
                continue
            items.append(self._quant(atom))
        return ("seq", items)

    def _quant(self, atom: Any) -> Any:
        c = self._peek()
        lo = hi = None
        if c == "*":
            lo, hi = 0, self.max_repeat
        elif c == "+":
            lo, hi = 1, self.max_repeat + 1
        elif c == "?":
            lo, hi = 0, 1
        elif c == "{":
            m = re.match(r"\{(\d*)(,?)(\d*)\}", self.p[self.i:])
            if not m:
                return atom
            lo = int(m.group(1) or 0)
            hi = lo if not m.group(2) else (int(m.group(3)) if m.group(3) else lo + self.max_repeat)
            self.i += len(m.group(0)) - 1
        else:
            return atom
        self.i += 1
        if self._peek() in ("?", "+"):  # lazy / possessive modifiers
            self.i += 1
        return ("rep", atom, lo, hi)

    def _atom(self) -> Any:
        c = self.p[self.i]
        self.i += 1
        if c in "^$":
            return None
        if c == ".":
            return ("lit", string.ascii_letters + string.digits)
        if c == "(":
            if self.p.startswith("?:", self.i):
                self.i += 2
            elif self.p.startswith("?P<", self.i) or (
                self.p.startswith("?<", self.i) and self.i + 2 < len(self.p) and self.p[self.i + 2] not in "=!"
            ):
                self.i = self.p.index(">", self.i) + 1
            elif self._peek() == "?":
                raise SchemaError(f"unsupported group construct in {self.p!r}")
            node = self._alt()
            if self._peek() != ")":
                raise SchemaError(f"unbalanced parenthesis in {self.p!r}")
            self.i += 1
            return node
        if c == "[":
            return ("lit", self._class())
        if c == "\\":
            return ("lit", self._escape())
        return ("lit", c)

    def _escape(self) -> str:
        c = self.p[self.i]
        self.i += 1
        if c in _CLASS:
            return _CLASS[c]
        if c in "bB":
            return ""
        if c in "AZz":
            return ""
        if c.isdigit():
            raise SchemaError("backreferences are not supported")
        return {"n": "\n", "t": "\t", "r": "\r"}.get(c, c)

    def _class(self) -> str:
        negate = self._peek() == "^"
        if negate:
            self.i += 1
        chars: list[str] = []
        first = True
        while self.i < len(self.p) and (self.p[self.i] != "]" or first):
            first = False
            c = self.p[self.i]
            self.i += 1
            if c == "\\":
                chars.append(self._escape())
                continue
            if self._peek() == "-" and self.i + 1 < len(self.p) and self.p[self.i + 1] != "]":
                end = self.p[self.i + 1]
                if end == "\\":
                    self.i += 2
                    end = self._escape()[:1] or c
                else:
                    self.i += 2
                chars.append("".join(chr(x) for x in range(ord(c), ord(end) + 1)))
                continue
            chars.append(c)
        if self.i >= len(self.p) or self.p[self.i] != "]":
            raise SchemaError(f"unclosed character class in {self.p!r}")
        self.i += 1  # closing ]
        pool = "".join(chars)
        if negate:
            pool = "".join(ch for ch in _PRINTABLE if ch not in pool)
        return pool or "x"


def _emit(node: Any, rng: random.Random, out: list[str]) -> None:
    kind = node[0]
    if kind == "lit":
        if node[1]:
            out.append(rng.choice(node[1]))
    elif kind == "seq":
        for n in node[1]:
            _emit(n, rng, out)
    elif kind == "alt":
        _emit(rng.choice(node[1]), rng, out)
    elif kind == "rep":
        for _ in range(rng.randint(node[2], node[3])):
            _emit(node[1], rng, out)


def string_from_pattern(pattern: str, rng: random.Random, min_len: int = 0, max_len: int | None = None,
                        attempts: int = 200) -> str:
    """Generate a string that ``re.search``-matches ``pattern`` and fits the length bounds."""
    try:
        tree = _RegexParser(pattern).parse()
    except (SchemaError, IndexError, ValueError) as exc:
        raise SchemaError(f"cannot generate strings for pattern {pattern!r}: {exc}") from exc
    rx = re.compile(pattern)
    for k in range(attempts):
        if k == attempts // 2:  # second half: allow longer repetitions to satisfy minLength
            tree = _RegexParser(pattern, max_repeat=max(8, min_len)).parse()
        out: list[str] = []
        _emit(tree, rng, out)
        s = "".join(out)
        if rx.search(s) and len(s) >= min_len and (max_len is None or len(s) <= max_len):
            return s
    raise SchemaError(f"could not generate a string matching {pattern!r} within length bounds")


def iter_fields(schema: dict[str, Any], root: dict[str, Any] | None = None, path: tuple = (),
                _depth: int = 0) -> list[tuple[tuple, dict[str, Any], bool]]:
    """All (path, field_schema, required) pairs; array items appear with index 0 in the path."""
    root = root if root is not None else schema
    s = merge_all_of(resolve(schema, root), root)
    out: list[tuple[tuple, dict[str, Any], bool]] = []
    if _depth > 8:
        return out
    types = schema_types(s)
    if "object" in types:
        req = set(s.get("required", []))
        for name, sub in s.get("properties", {}).items():
            sub_r = merge_all_of(resolve(sub, root), root)
            out.append(((*path, name), sub_r, name in req))
            out.extend(iter_fields(sub_r, root, (*path, name), _depth + 1))
    elif "array" in types and isinstance(s.get("items"), dict):
        item = merge_all_of(resolve(s["items"], root), root)
        out.extend(iter_fields(item, root, (*path, 0), _depth + 1))
    return out


def path_str(path: tuple) -> str:
    out = "$"
    for p in path:
        out += f"[{p}]" if isinstance(p, int) else f".{p}"
    return out
