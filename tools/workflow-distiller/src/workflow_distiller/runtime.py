"""Deterministic replacements for LLM calls: the functions distilled workflows run.

This module is deliberately self-contained (standard library only, no package imports):
the code generator embeds its source verbatim in every distilled module, so the
functions that were verified during analysis are byte-for-byte the functions that run
in production. Every function returns a string, or ``None`` to abstain (the router then
falls back to the LLM).
"""
from __future__ import annotations

import json
import math
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

# ----------------------------------------------------------------- prompts
def prompt_text(prompt: Any) -> str:
    """Flatten a prompt (string or chat message list) into text."""
    if prompt is None:
        return ""
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        lines = []
        for m in prompt:
            if isinstance(m, dict):
                content = m.get("content")
                if content is None:
                    content = ""
                elif isinstance(content, list):
                    content = "".join((p.get("text") or "") if isinstance(p, dict) else ("" if p is None else str(p))
                                      for p in content)
                lines.append(f"{m.get('role') or 'user'}: {content}")
            else:
                lines.append("" if m is None else str(m))
        return "\n".join(lines)
    return str(prompt)


def match_slots(pattern: str, prompt: str) -> dict[str, str] | None:
    """Match a call-site template regex; returns slot values or None."""
    try:
        m = re.fullmatch(pattern, prompt, re.DOTALL)
    except re.error:
        return None
    return m.groupdict() if m else None


NORMALIZERS = ("exact", "strip", "loose")


def normalize(text: str | None, mode: str = "strip") -> str | None:
    """How responses are compared: exactly, ignoring outer whitespace, or loosely (case, spaces, final period)."""
    if text is None:
        return None
    if mode == "exact":
        return text
    if mode == "strip":
        return text.strip()
    if mode == "loose":
        return re.sub(r"\s+", " ", text.strip()).casefold().rstrip(".")
    raise ValueError(f"unknown normalisation {mode!r}; use one of {', '.join(NORMALIZERS)}")


# --------------------------------------------------------------- selectors
_QUOTED = re.compile(r'"([^"\n]*)"|\u201c([^\u201d\n]*)\u201d|`([^`\n]*)`|(?<!\w)\'([^\'\n]*)\'(?!\w)')


def select(source: dict[str, Any], prompt: str, slots: dict[str, str]) -> str | None:
    """Pick the text a rule operates on."""
    kind = source.get("kind")
    if kind == "prompt":
        return prompt
    if kind == "slot":
        return slots.get(source["name"])
    if kind == "slots":
        names = source["names"]
        if not names or not all(n in slots for n in names):
            return None
        return source.get("sep", "\n").join(slots[n] for n in names)
    if kind == "after":
        i = prompt.rfind(source["marker"])
        return prompt[i + len(source["marker"]):].strip() if i >= 0 else None
    if kind == "last_line":
        lines = [ln for ln in prompt.strip().splitlines() if ln.strip()]
        return lines[-1].strip() if lines else None
    if kind == "quoted":
        found = [next(g for g in m.groups() if g is not None) for m in _QUOTED.finditer(prompt)]
        idx = int(source.get("index", 0))
        return found[idx] if -len(found) <= idx < len(found) else None
    return None


# ----------------------------------------------------------------- numbers
_NUM = re.compile(r"(?<![\w.\-])-?\d+(?:,\d+)*(?:\.\d+)?")


def numbers(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(text or ""):
        raw = m.group(0)
        if "," in raw and not re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
            pieces = raw.split(",")  # "1,2,3" is a list, not a grouped number
        else:
            pieces = [raw.replace(",", "")]
        for piece in pieces:
            try:
                out.append(float(piece))
            except ValueError:
                continue
    return out


def format_number(value: float, fmt: dict[str, Any]) -> str:
    v = float(value)
    if not math.isfinite(v):
        raise ValueError("non-finite number")
    decimals = fmt.get("decimals")
    if decimals is None:
        r = round(v, 10)
        if r == 0:
            text = "0"
        elif r.is_integer():
            text = str(int(r))
        else:
            text = format(r, ".10f").rstrip("0").rstrip(".")
        if fmt.get("grouping"):
            whole, _, frac = text.partition(".")
            sign = "-" if whole.startswith("-") else ""
            whole = f"{int(whole.lstrip('-')):,}"
            text = sign + whole + ("." + frac if frac else "")
    else:
        d = int(decimals)
        if d < 0:
            raise ValueError("negative decimals")
        try:
            q = Decimal(repr(v)).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)
        except InvalidOperation as exc:
            raise ValueError("cannot format number") from exc
        if q == 0:
            q = Decimal(0).quantize(Decimal(1).scaleb(-d))
        text = f"{q:,.{d}f}" if fmt.get("grouping") else f"{q:.{d}f}"
    return f"{fmt.get('prefix', '')}{text}{fmt.get('suffix', '')}"


def _compute(op: str, nums: list[float]) -> float | None:
    if not nums:
        return None
    a = nums[0]
    b = nums[1] if len(nums) > 1 else None
    res: float | None = None
    if op == "value":
        res = a
    elif op == "sum":
        res = sum(nums)
    elif op == "mean":
        res = sum(nums) / len(nums)
    elif op == "min":
        res = min(nums)
    elif op == "max":
        res = max(nums)
    elif op == "count":
        res = float(len(nums))
    elif op == "product":
        out = 1.0
        for x in nums:
            out *= x
        res = out
    elif b is not None:
        if op == "diff":
            res = a - b
        elif op == "rdiff":
            res = b - a
        elif op == "ratio":
            res = a / b if b else None
        elif op == "percent_of":
            res = a * b / 100.0
        elif op == "share":
            res = a / b * 100.0 if b else None
        elif op == "pct_change":
            res = (b - a) / a * 100.0 if a else None
    return res if res is not None and math.isfinite(res) else None


def arithmetic(prompt: str, slots: dict[str, str], *, op: str, source: dict[str, Any], fmt: dict[str, Any],
               indices: list[int] | None = None) -> str | None:
    text = select(source, prompt, slots)
    if text is None:
        return None
    nums = numbers(text)
    if indices is not None:
        if any(not isinstance(i, int) or isinstance(i, bool) or i < -len(nums) or i >= len(nums) for i in indices):
            return None
        nums = [nums[i] for i in indices]
    value = _compute(op, nums)
    if value is None:
        return None
    try:
        return format_number(value, fmt)
    except ValueError:
        return None


# -------------------------------------------------------------- extraction
def extract(prompt: str, slots: dict[str, str], *, source: dict[str, Any], pattern: str) -> str | None:
    text = select(source, prompt, slots)
    if text is None:
        return None
    m = re.search(pattern, text, re.DOTALL)
    return m.group(1).strip() if m and m.lastindex and m.group(1) is not None else None


# -------------------------------------------------------------------- JSON
def find_json(text: str) -> Any:
    """First JSON object or array embedded in ``text``."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(text or ""):
        if ch in "{[":
            try:
                value, end = dec.raw_decode(text, i)
            except ValueError:
                continue
            if isinstance(value, (dict, list)) and end - i >= 2:
                return value
    return None


def get_path(value: Any, path: list[Any]) -> Any:
    for key in path:
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and isinstance(key, int) and not isinstance(key, bool) \
                and -len(value) <= key < len(value):
            value = value[key]
        else:
            raise KeyError(key)
    return value


def dump_json(value: Any, style: dict[str, Any]) -> str:
    seps = style.get("separators")
    return json.dumps(value, indent=style.get("indent"), separators=tuple(seps) if seps else None,
                      sort_keys=bool(style.get("sort_keys")), ensure_ascii=bool(style.get("ensure_ascii", False)))


def scalar_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def json_op(prompt: str, slots: dict[str, str], *, source: dict[str, Any], op: str, style: dict[str, Any],
            path: list[Any] | None = None, fields: list[list[Any]] | None = None, key: str | None = None) -> str | None:
    text = select(source, prompt, slots)
    doc = find_json(text or "")
    if doc is None:
        return None
    try:
        if op == "get":
            value = get_path(doc, path or [])
            return scalar_text(value) if not isinstance(value, (dict, list)) else dump_json(value, style)
        if op == "project":
            return dump_json({out: get_path(doc, p) for out, p in (fields or [])}, style)
        if op == "pluck":
            items = get_path(doc, path or [])
            if not isinstance(items, list) or not all(isinstance(it, dict) and key in it for it in items):
                return None
            return dump_json([it[key] for it in items], style)
        if op == "reformat":
            return dump_json(get_path(doc, path or []), style)
    except (KeyError, TypeError, IndexError):
        return None
    return None


# ---------------------------------------------------------- classification
def words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_](?:[^\W_]|['\-])*", (text or "").lower()))


def classify(prompt: str, slots: dict[str, str], *, source: dict[str, Any], rules: list[list[str]],
             default: str | None) -> str | None:
    text = select(source, prompt, slots)
    if text is None:
        return None
    present = words(text)
    for keyword, label in rules:
        if keyword in present:
            return label
    return default


def lookup(prompt: str, slots: dict[str, str], *, source: dict[str, Any], table: dict[str, str]) -> str | None:
    text = select(source, prompt, slots)
    return None if text is None else table.get(text.strip())


def constant(prompt: str, slots: dict[str, str], *, value: str) -> str:
    return value


# ----------------------------------------------------------- case & format
def case(text: str, op: str) -> str:
    text = text.strip()
    if op == "identity":
        return text
    if op == "upper":
        return text.upper()
    if op == "lower":
        return text.lower()
    if op == "title":
        return " ".join(w[:1].upper() + w[1:].lower() for w in text.split(" "))
    if op == "capitalize":
        return text[:1].upper() + text[1:].lower()
    parts = re.findall(r"[A-Za-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2",
                                               re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)))
    if op == "snake":
        return "_".join(p.lower() for p in parts)
    if op == "kebab":
        return "-".join(p.lower() for p in parts)
    if op == "camel":
        return (parts[0].lower() + "".join(p.capitalize() for p in parts[1:])) if parts else ""
    if op == "pascal":
        return "".join(p.capitalize() for p in parts)
    if op == "strip_punct":
        return text.strip(" .,:;!?\"'`")
    raise ValueError(op)


def transform(prompt: str, slots: dict[str, str], *, source: dict[str, Any], op: str) -> str | None:
    text = select(source, prompt, slots)
    return None if text is None else case(text, op)


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y", "%Y/%m/%d", "%B %d, %Y", "%b %d, %Y",
                "%d %B %Y", "%d %b %Y", "%B %d %Y", "%Y%m%d", "%d-%m-%Y", "%m-%d-%Y"]
_FMT_RE = {"%Y": r"(?P<Y>\d{4})", "%m": r"(?P<m>\d{1,2})", "%d": r"(?P<d>\d{1,2})",
           "%B": r"(?P<B>[A-Za-z]+)", "%b": r"(?P<b>[A-Za-z]{3})\.?"}


def parse_date(text: str, fmt: str) -> tuple[int, int, int] | None:
    pattern = re.escape(fmt)
    for token, rx in _FMT_RE.items():
        pattern = pattern.replace(re.escape(token), rx)
    if fmt == "%Y%m%d":
        pattern = r"(?P<Y>\d{4})(?P<m>\d{2})(?P<d>\d{2})"
    m = re.fullmatch(pattern, (text or "").strip(), re.IGNORECASE)
    if not m:
        return None
    g = m.groupdict()
    if "Y" not in g or "d" not in g:
        return None
    if g.get("B"):
        name = g["B"].lower()
        month = next((i + 1 for i, mn in enumerate(MONTHS) if mn == name), None)
    elif g.get("b"):
        name = g["b"].lower()
        month = next((i + 1 for i, mn in enumerate(MONTHS) if mn[:3] == name), None)
    elif g.get("m"):
        month = int(g["m"])
    else:
        return None
    if month is None:
        return None
    year, day = int(g["Y"]), int(g["d"])
    try:
        date(year, month, day)
    except ValueError:
        return None
    return year, month, day


def format_date(ymd: tuple[int, int, int], fmt: str) -> str:
    y, m, d = ymd
    out = fmt.replace("%Y", f"{y:04d}").replace("%y", f"{y % 100:02d}")
    out = out.replace("%-m", str(m)).replace("%-d", str(d))
    out = out.replace("%m", f"{m:02d}").replace("%d", f"{d:02d}")
    out = out.replace("%B", MONTHS[m - 1].capitalize()).replace("%b", MONTHS[m - 1][:3].capitalize())
    return out


def date_format(prompt: str, slots: dict[str, str], *, source: dict[str, Any], in_format: str,
                out_format: str) -> str | None:
    text = select(source, prompt, slots)
    ymd = parse_date(text or "", in_format)
    return None if ymd is None else format_date(ymd, out_format)


# ----------------------------------------------------------- templates
def fill(prompt: str, slots: dict[str, str], *, parts: list[dict[str, Any]]) -> str | None:
    out = []
    for p in parts:
        if "lit" in p:
            out.append(p["lit"])
        else:
            value = slots.get(p["slot"])
            if value is None:
                return None
            out.append(case(value, p.get("op", "identity")))
    return "".join(out)


# ----------------------------------------------------------------- lists
def parse_list(text: str, fmt: dict[str, Any]) -> list[str] | None:
    if text is None:
        return None
    if fmt.get("type") == "json":
        value = find_json(text)
        return [scalar_text(v) for v in value] if isinstance(value, list) else None
    sep = fmt.get("sep", ",")
    items = [x.strip() for x in text.strip().split(sep.strip() or sep)]
    return [x for x in items if x]


def render_list(items: list[str], fmt: dict[str, Any]) -> str:
    if fmt.get("type") == "json":
        values: list[Any] = []
        for x in items:
            try:
                values.append(json.loads(x) if fmt.get("numbers") else x)
            except ValueError:
                values.append(x)
        return dump_json(values, fmt.get("style", {}))
    return fmt.get("sep", ", ").join(items)


def sort_list(prompt: str, slots: dict[str, str], *, source: dict[str, Any], in_format: dict[str, Any],
              out_format: dict[str, Any], dedupe: bool, order: str | None, key: str = "text") -> str | None:
    text = select(source, prompt, slots)
    if text is None:
        return None
    items = parse_list(text, in_format)
    if items is None or (not items and in_format.get("type") != "json"):
        return None
    if dedupe:
        seen: set[str] = set()
        uniq = []
        for x in items:
            k = x.casefold() if key == "casefold" else x
            if k not in seen:
                seen.add(k)
                uniq.append(x)
        items = uniq
    if order in ("asc", "desc"):
        if key == "number":
            try:
                items = sorted(items, key=lambda x: float(x.replace(",", "")), reverse=order == "desc")
            except ValueError:
                return None
        elif key == "casefold":
            items = sorted(items, key=str.casefold, reverse=order == "desc")
        else:
            items = sorted(items, reverse=order == "desc")
    elif order == "reverse":
        items = list(reversed(items))
    return render_list(items, out_format)


# ---------------------------------------------------------------- dispatch
APPLY = {
    "constant": constant,
    "lookup": lookup,
    "arithmetic": arithmetic,
    "extract": extract,
    "json": json_op,
    "classify": classify,
    "fill": fill,
    "transform": transform,
    "date": date_format,
    "sort": sort_list,
}


def apply(spec: dict[str, Any], prompt: str, slots: dict[str, str]) -> str | None:
    """Run a candidate spec; any failure means 'abstain' (None)."""
    fn = APPLY.get(spec.get("kind", ""))
    if fn is None:
        return None
    params = {k: v for k, v in spec.items() if k != "kind"}
    try:
        return fn(prompt, slots, **params)
    except Exception:  # noqa: BLE001 - abstain on any malformed input
        return None
