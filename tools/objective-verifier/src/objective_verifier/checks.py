"""Check implementations and the check registry.

Each check receives its (variable-substituted) params and a :class:`Context` and returns an
:class:`Outcome`. Raising :class:`Skip` marks the check as skipped; any other exception marks it
as ``error``. Both count as "unknown" for the verdict.
"""
from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
import math
import os
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from . import jsonpath
from .compare import CompareError, compare, describe, normalize_op, to_number
from .spec import Check, Objective, SpecError


# --------------------------------------------------------------------------------------
# model
# --------------------------------------------------------------------------------------
class Skip(Exception):
    """Raised by a check that cannot run in this context (e.g. python checks disabled)."""


@dataclass
class Outcome:
    passed: bool
    observed: Any = None
    expected: str = ""
    evidence: str = ""
    message: str = ""
    confidence: float = 1.0  # e.g. a judge's own confidence


@dataclass
class CheckResult:
    id: str
    type: str
    status: str  # pass | fail | error | skipped
    observed: Any = None
    expected: str = ""
    evidence: str = ""
    message: str = ""
    duration_ms: float = 0.0
    weight: float = 1.0
    critical: bool = False
    reliability: float = 1.0
    confidence: float = 1.0
    description: str = ""
    clause: str | None = None
    artifact: str = ""

    @property
    def known(self) -> bool:
        return self.status in ("pass", "fail")

    def to_dict(self) -> dict[str, Any]:
        d = {"id": self.id, "type": self.type, "status": self.status, "observed": _jsonable(self.observed),
             "expected": self.expected, "evidence": self.evidence, "message": self.message,
             "duration_ms": round(self.duration_ms, 2), "weight": self.weight, "critical": self.critical,
             "reliability": self.reliability, "confidence": round(self.confidence, 3)}
        if self.description:
            d["description"] = self.description
        if self.clause:
            d["clause"] = self.clause
        if self.artifact:
            d["artifact"] = self.artifact
        return d


def _jsonable(v: Any) -> Any:
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        return repr(v)


class Judge(Protocol):
    """Pluggable judge for clauses that cannot be checked mechanically (e.g. an LLM)."""

    def judge(self, clause: str, context: dict[str, Any]) -> "JudgeVerdict": ...


@dataclass
class JudgeVerdict:
    passed: bool | None
    confidence: float = 0.5
    rationale: str = ""


@dataclass
class Context:
    objective: Objective
    allow_python: bool = False
    judge: Judge | None = None
    default_timeout: float = 60.0
    _trace_cache: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def path(self, p: Any) -> Path:
        if p is None or p == "":
            raise SpecError("missing 'path'")
        return self.objective.resolve_path(str(p))


@dataclass
class CheckType:
    name: str
    func: Callable[[dict[str, Any], Context], Outcome]
    required: tuple[str, ...]
    reliability: float
    explain: Callable[[dict[str, Any]], str]


REGISTRY: dict[str, CheckType] = {}
ALIASES = {"json_path_equals": "json_path", "json_equals": "json_path", "file_absent": "file_exists",
           "port_open": "port_listening", "trace_run_status": "trace_status", "llm_judge": "judge"}


def register(name: str, required: tuple[str, ...] = (), reliability: float = 1.0,
             explain: Callable[[dict[str, Any]], str] | None = None):
    def deco(fn: Callable[[dict[str, Any], Context], Outcome]):
        REGISTRY[name] = CheckType(name, fn, required, reliability, explain or (lambda p: name))
        return fn
    return deco


def resolve_type(name: str) -> str:
    return ALIASES.get(name, name)


def validate_check(check: Check) -> None:
    t = resolve_type(check.type)
    if t not in REGISTRY:
        raise SpecError(f"check {check.id!r}: unknown type {check.type!r}; known: {', '.join(sorted(REGISTRY))}")
    ct = REGISTRY[t]
    for req in ct.required:
        alts = req.split("|")
        if not any(a in check.params for a in alts):
            raise SpecError(f"check {check.id!r} ({check.type}) requires parameter {' or '.join(alts)!r}")
    if "op" in check.params:
        try:
            normalize_op(str(check.params["op"]))
        except CompareError as exc:
            raise SpecError(f"check {check.id!r}: {exc}") from None


def validate_objective(obj: Objective) -> None:
    for c in obj.leaves():
        validate_check(c)


def _apply_alias_defaults(check_type: str, params: dict[str, Any]) -> dict[str, Any]:
    out = dict(params)
    if check_type == "json_path_equals" and "op" not in out:
        out["op"] = "eq"
    if check_type == "file_absent":
        out["exists"] = False
    return out


def explain_check(check: Check, obj: Objective | None = None) -> str:
    t = resolve_type(check.type)
    params = _apply_alias_defaults(check.type, check.params)
    if obj is not None:
        try:
            params = obj.substitute(params)
        except SpecError:
            pass
    if t not in REGISTRY:
        return f"unknown check type {check.type}"
    try:
        return REGISTRY[t].explain(params)
    except Exception:  # noqa: BLE001 - explanation must never fail
        return f"{t} {json.dumps(params, default=str)}"


def run_check(check: Check, ctx: Context) -> CheckResult:
    t = resolve_type(check.type)
    ct = REGISTRY.get(t)
    res = CheckResult(id=check.id, type=check.type, status="error", weight=check.weight, critical=check.critical,
                      reliability=ct.reliability if ct else 0.0, confidence=check.confidence,
                      description=check.description, clause=check.clause)
    start = time.perf_counter()
    try:
        if ct is None:
            raise SpecError(f"unknown check type {check.type!r}")
        params = _apply_alias_defaults(check.type, ctx.objective.substitute(dict(check.params)))
        for key in ("path", "db", "trace", "dir", "cwd"):
            raw_loc = params.get(key)
            if isinstance(raw_loc, str) and raw_loc.strip():
                try:
                    resolved = ctx.objective.resolve_path(raw_loc)
                    try:
                        res.artifact = resolved.relative_to(ctx.objective.root).as_posix()
                    except ValueError:
                        res.artifact = raw_loc.replace("\\", "/")
                except Exception:  # noqa: BLE001
                    res.artifact = raw_loc.replace("\\", "/")
                break
        out = ct.func(params, ctx)
        res.status = "pass" if out.passed else "fail"
        res.observed, res.expected, res.evidence, res.message = out.observed, out.expected, out.evidence, out.message
        res.confidence = check.confidence * out.confidence
    except Skip as exc:
        res.status, res.message = "skipped", str(exc)
    except Exception as exc:  # noqa: BLE001 - errors are evidence too
        res.status, res.message = "error", f"{type(exc).__name__}: {exc}"
    res.duration_ms = (time.perf_counter() - start) * 1000
    return res


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------
def _clip(text: str, n: int = 300) -> str:
    text = text if isinstance(text, str) else str(text)
    return text if len(text) <= n else text[: n - 1] + "…"


def _op_value(params: dict[str, Any], default_op: str = "eq") -> tuple[str, Any]:
    op = normalize_op(str(params.get("op", default_op)))
    return op, params.get("value")


def _tol(params: dict[str, Any]) -> dict[str, Any]:
    return {"abs_tol": params.get("abs_tol", params.get("tolerance")), "rel_tol": params.get("rel_tol")}


def _read_text(path: Path, params: dict[str, Any]) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"no such file: {path}")
    return path.read_text(encoding=params.get("encoding", "utf-8"), errors="replace")


def _rel(path: Path, ctx: Context) -> str:
    try:
        return str(path.relative_to(ctx.objective.root)).replace("\\", "/")
    except ValueError:
        return str(path)


# --------------------------------------------------------------------------------------
# file checks
# --------------------------------------------------------------------------------------
@register("file_exists", ("path",), explain=lambda p: (
    f"{p.get('kind', 'path')} `{p['path']}` " + ("exists" if p.get("exists", True) else "does not exist")
    + (f" (size >= {p['min_size']} bytes)" if p.get("min_size") is not None else "")
    + (" and is non-empty" if p.get("non_empty") else "")))
def check_file_exists(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    want = bool(params.get("exists", True))
    kind = str(params.get("kind", "any"))
    if kind not in ("any", "file", "dir"):
        raise SpecError(f"file_exists kind must be 'any', 'file', or 'dir', got {kind!r}")
    exists = path.exists() and (kind == "any" or (kind == "file" and path.is_file()) or (kind == "dir" and path.is_dir()))
    obs: dict[str, Any] = {"exists": exists}
    if exists and path.is_file():
        obs["size"] = path.stat().st_size
    passed = exists == want
    reasons = []
    if passed and want:
        if path.is_file():
            size = obs["size"]
            if params.get("min_size") is not None and size < int(params["min_size"]):
                passed = False
                reasons.append(f"size {size} < {params['min_size']}")
            if params.get("max_size") is not None and size > int(params["max_size"]):
                passed = False
                reasons.append(f"size {size} > {params['max_size']}")
            if params.get("non_empty") and size == 0:
                passed = False
                reasons.append("file is empty")
        elif path.is_dir() and params.get("non_empty") and not any(path.iterdir()):
            passed = False
            reasons.append("directory is empty")
    exp_parts = [("exists" if want else "absent") + (f" as {kind}" if kind != "any" else "")]
    if want:
        if params.get("non_empty"):
            exp_parts.append("non-empty")
        if params.get("min_size") is not None:
            exp_parts.append(f"size >= {params['min_size']}")
        if params.get("max_size") is not None:
            exp_parts.append(f"size <= {params['max_size']}")
    expected = ", ".join(exp_parts)
    ev = f"{_rel(path, ctx)}: " + ("present" if exists else "missing") + (f", {obs.get('size')} bytes" if "size" in obs else "")
    return Outcome(passed, obs, expected, ev, "; ".join(reasons))


@register("file_contains", ("path", "text|regex"), explain=lambda p: (
    f"`{p['path']}` " + ("does not contain " if p.get("negate") else "contains ")
    + (f"text {p['text']!r}" if "text" in p else f"a match for /{p['regex']}/")
    + (f" at least {p['min_count']} times" if int(p.get("min_count", 1)) > 1 else "")))
def check_file_contains(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    text = _read_text(path, params)
    flags = str(params.get("flags", ""))
    lines = text.splitlines()
    hits: list[tuple[int, str]] = []
    seen_lines: set[int] = set()
    if "regex" in params:
        f = (re.I if "i" in flags else 0) | (re.M if "m" in flags else 0) | (re.S if "s" in flags else 0)
        rx = re.compile(str(params["regex"]), f)
        count = 0
        for m in rx.finditer(text):
            count += 1
            if len(hits) < 3:
                lineno = text.count("\n", 0, m.start()) + 1
                if lineno not in seen_lines:
                    seen_lines.add(lineno)
                    snippet = lines[lineno - 1] if 1 <= lineno <= len(lines) else m.group(0)
                    hits.append((lineno, snippet))
        what = f"/{params['regex']}/"
    else:
        needle = str(params["text"])
        if needle == "":
            raise SpecError("file_contains 'text' must be non-empty")
        hay = text.lower() if "i" in flags else text
        nd = needle.lower() if "i" in flags else needle
        count = 0
        pos = 0
        while True:
            idx = hay.find(nd, pos)
            if idx < 0:
                break
            count += 1
            if len(hits) < 3:
                lineno = text.count("\n", 0, idx) + 1
                if lineno not in seen_lines:
                    seen_lines.add(lineno)
                    snippet = lines[lineno - 1] if 1 <= lineno <= len(lines) else needle
                    hits.append((lineno, snippet))
            pos = idx + len(nd)
        what = repr(needle)
    min_count = int(params.get("min_count", 1))
    max_count = params.get("max_count")
    if params.get("negate"):
        passed = count == 0
        expected = f"no occurrence of {what}"
    else:
        passed = count >= min_count and (max_count is None or count <= int(max_count))
        expected = f">= {min_count} occurrence(s) of {what}" + (f", <= {max_count}" if max_count is not None else "")
    ev = "; ".join(f"L{i}: {_clip(line.strip(), 120)}" for i, line in hits[:3]) or f"no match in {len(lines)} lines"
    return Outcome(passed, {"count": count}, expected, ev)


@register("file_hash", ("path",), explain=lambda p: f"`{p['path']}` has the expected {p.get('algorithm', 'sha256')} digest")
def check_file_hash(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    if not path.is_file():
        raise FileNotFoundError(f"no such file: {path}")
    algo, digest = params.get("algorithm"), params.get("digest")
    for name in ("sha256", "sha1", "md5", "sha512"):
        if name in params:
            algo, digest = name, params[name]
    if not algo or not digest:
        raise SpecError("file_hash needs e.g. 'sha256': '<hex>' or 'algorithm' + 'digest'")
    h = hashlib.new(str(algo))
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    actual = h.hexdigest()
    return Outcome(actual.lower() == str(digest).lower(), actual, f"{algo} {digest}", f"{algo}({_rel(path, ctx)}) = {actual}")


@register("file_lines", ("path",), explain=lambda p: f"`{p['path']}` has line count {describe(p.get('op', 'eq'), p.get('value'))}")
def check_file_lines(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    lines = _read_text(path, params).splitlines()
    if params.get("skip_blank", True):
        lines = [x for x in lines if x.strip()]
    op, value = _op_value(params)
    return Outcome(compare(len(lines), op, value), len(lines), describe(op, value), f"{len(lines)} lines in {_rel(path, ctx)}")


# --------------------------------------------------------------------------------------
# structured data checks
# --------------------------------------------------------------------------------------
def _load_json(path: Path, params: dict[str, Any]) -> Any:
    try:
        return json.loads(_read_text(path, params))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name} is not valid JSON: {exc}") from exc


def _json_eval(data: Any, params: dict[str, Any], label: str) -> Outcome:
    q = str(params.get("json_path", params.get("query", "$")))
    values = jsonpath.find(data, q)
    default_op = "exists" if "value" not in params else "eq"
    op, expected = normalize_op(str(params.get("op", default_op))), params.get("value")
    tol = _tol(params)
    mode = str(params.get("match", "first"))
    if mode not in ("first", "all", "any", "count"):
        raise SpecError(f"json_path match must be 'first', 'all', 'any', or 'count', got {mode!r}")
    if mode == "count":
        n = len(values)
        return Outcome(compare(n, op, expected), n, f"count {describe(op, expected)}", f"{q} matched {n} value(s) in {label}")
    if mode in ("all", "any") and values:
        oks = [compare(v, op, expected, **tol) for v in values]
        passed = all(oks) if mode == "all" else any(oks)
        bad = [v for v, ok in zip(values, oks) if not ok][:3]
        ev = f"{q} → {len(values)} values" + (f"; failing: {_clip(json.dumps(bad, default=str), 150)}" if bad else "")
        return Outcome(passed, values if len(values) <= 20 else values[:20], f"{mode} {describe(op, expected, **tol)}", ev)
    present = bool(values)
    observed = values[0] if present else None
    passed = compare(observed, op, expected, present=present, **tol)
    ev = f"{q} = {_clip(json.dumps(observed, default=str), 200)}" if present else f"{q} not found in {label}"
    return Outcome(passed, observed, describe(op, expected, **tol), ev)


@register("json_path", ("path|json", "json_path|query"), explain=lambda p: (
    f"in `{p.get('path', '<inline json>')}`, {p.get('json_path', p.get('query'))} "
    + describe(p.get("op", "exists" if "value" not in p else "eq"), p.get("value"), p.get("abs_tol", p.get("tolerance")), p.get("rel_tol"))))
def check_json_path(params: dict[str, Any], ctx: Context) -> Outcome:
    if "json" in params and "path" not in params:
        data = params["json"]
        if isinstance(data, str):
            data = json.loads(data)
        return _json_eval(data, params, "inline JSON")
    path = ctx.path(params["path"])
    return _json_eval(_load_json(path, params), params, _rel(path, ctx))


def _read_csv(path: Path, params: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
    text = _read_text(path, {"encoding": params.get("encoding", "utf-8-sig")})
    delim = params.get("delimiter")
    if not delim:
        try:
            delim = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
        except csv.Error:
            delim = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if params.get("skip_blank", True):
        rows = [r for r in rows if any(c.strip() for c in r)]
    if params.get("header", True):
        header = [h.strip() for h in rows[0]] if rows else []
        return header, rows[1:]
    return [], rows


@register("csv_row_count", ("path",), explain=lambda p: f"CSV `{p['path']}` has row count {describe(p.get('op', 'eq'), p.get('value'))}")
def check_csv_row_count(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    header, rows = _read_csv(path, params)
    op, value = _op_value(params)
    return Outcome(compare(len(rows), op, value), len(rows), describe(op, value),
                   f"{len(rows)} data rows; header={header[:8]}")


@register("csv_columns", ("path",), explain=lambda p: f"CSV `{p['path']}` has columns {p.get('required', [])}"
          + (" exactly" if p.get("exact") else ""))
def check_csv_columns(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    header, _ = _read_csv(path, params)
    norm = (lambda s: s.lower()) if params.get("ignore_case", True) else (lambda s: s)
    have = [norm(h) for h in header]
    required = [str(c) for c in params.get("required", [])]
    missing = [c for c in required if norm(c) not in have]
    forbidden = [c for c in params.get("forbidden", []) if norm(str(c)) in have]
    extra: list[str] = []
    passed = not missing and not forbidden
    if params.get("exact"):
        req_norm = [norm(c) for c in required]
        if sorted(have) != sorted(req_norm):
            passed = False
            extra = [h for h in header if norm(h) not in req_norm]
    msg = "; ".join(x for x in (
        f"missing {missing}" if missing else "",
        f"forbidden present {forbidden}" if forbidden else "",
        f"unexpected {extra}" if extra else "",
    ) if x)
    return Outcome(passed, header, f"columns ⊇ {required}" if not params.get("exact") else f"columns == {required}",
                   f"header: {header}", msg)


def _column_index(header: list[str], column: Any) -> int:
    if isinstance(column, int) and not isinstance(column, bool):
        if column < 0 or (header and column >= len(header)):
            raise IndexError(f"column index {column} out of range (header has {len(header)} column(s))")
        return column
    lowered = [h.lower() for h in header]
    if str(column).lower() not in lowered:
        raise KeyError(f"column {column!r} not in header {header}")
    return lowered.index(str(column).lower())


def _explain_csv_column(p: dict[str, Any]) -> str:
    agg = p.get("aggregate", "each")
    if agg in ("unique", "not_empty") and p.get("op", "truthy") == "truthy":
        return f"CSV `{p['path']}` column {p['column']!r} is {'unique' if agg == 'unique' else 'never empty'}"
    what = "every value" if agg == "each" else agg
    return f"CSV `{p['path']}` column {p['column']!r}: {what} {describe(p.get('op', 'eq'), p.get('value'), p.get('abs_tol', p.get('tolerance')), p.get('rel_tol'))}"


@register("csv_column", ("path", "column"), explain=_explain_csv_column)
def check_csv_column(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    header, rows = _read_csv(path, params)
    idx = _column_index(header, params["column"])
    cells = [r[idx].strip() if idx < len(r) else "" for r in rows]
    agg = params.get("aggregate", "each")
    op, value = _op_value(params, "truthy" if agg in ("unique", "not_empty") else "eq")
    tol = _tol(params)
    line_offset = 2 if params.get("header", True) else 1
    if agg == "each":
        bad = [(i + line_offset, c) for i, c in enumerate(cells) if not compare(
            to_number(c) if to_number(c) is not None and op in ("gt", "gte", "lt", "lte", "approx", "between") else c,
            op, value, **tol)]
        return Outcome(not bad, len(cells) - len(bad), f"every cell {describe(op, value, **tol)}",
                       f"{len(bad)} of {len(cells)} cells fail" + (f", e.g. line {bad[0][0]}: {bad[0][1]!r}" if bad else ""))
    observed: Any
    if agg in ("sum", "min", "max", "mean"):
        nums: list[float] = []
        for i, c in enumerate(cells):
            if c == "":
                continue
            n = to_number(c)
            if n is None:
                raise ValueError(f"non-numeric value {c!r} at line {i + line_offset} in column {params['column']!r}")
            nums.append(n)
        if agg == "sum":
            total = math.fsum(nums)
            observed = round(total, 10) if (total == 0.0 or abs(total) >= 1e-9) else total
        elif agg == "min":
            observed = min(nums) if nums else None
        elif agg == "max":
            observed = max(nums) if nums else None
        else:
            observed = math.fsum(nums) / len(nums) if nums else None
    elif agg == "count":
        observed = sum(1 for c in cells if c != "")
    elif agg == "distinct":
        observed = len(set(cells))
    elif agg == "empty":
        observed = sum(1 for c in cells if c == "")
    elif agg == "not_empty":
        observed = all(c != "" for c in cells)
    elif agg == "unique":
        observed = len(set(cells)) == len(cells)
    else:
        raise SpecError(f"unknown aggregate {agg!r}")
    passed = compare(observed, op, value, present=observed is not None, **tol)
    return Outcome(passed, observed, f"{agg} {describe(op, value, **tol)}",
                   f"{agg}({header[idx] if idx < len(header) else idx}) over {len(cells)} rows = {observed}")


@register("dir_listing", ("path",), explain=lambda p: (
    f"directory `{p['path']}`" + (f" contains {p['contains']}" if p.get("contains") else "")
    + (f" without {p['not_contains']}" if p.get("not_contains") else "")
    + (f" with entry count ({p['include']}) {describe(p.get('op', 'eq'), p['count'])}" if "count" in p and p.get("include", "*") != "*"
       else f" with entry count {describe(p.get('op', 'eq'), p['count'])}" if "count" in p else "")))
def check_dir_listing(params: dict[str, Any], ctx: Context) -> Outcome:
    path = ctx.path(params["path"])
    if not path.is_dir():
        raise FileNotFoundError(f"no such directory: {path}")
    it = path.rglob("*") if params.get("recursive") else path.iterdir()
    entries = sorted(p for p in it if not (params.get("files_only", True) and p.is_dir()))
    names = [str(p.relative_to(path)).replace("\\", "/") for p in entries]
    include = params.get("include", "*")
    counted = [n for n in names if fnmatch.fnmatch(n, include) or fnmatch.fnmatch(Path(n).name, include)]
    contains = params.get("contains") or []
    if isinstance(contains, str):
        contains = [contains]
    not_contains = params.get("not_contains") or []
    if isinstance(not_contains, str):
        not_contains = [not_contains]
    problems = []
    for pat in contains:
        if not any(fnmatch.fnmatch(n, pat) or fnmatch.fnmatch(Path(n).name, pat) for n in names):
            problems.append(f"no entry matches {pat!r}")
    for pat in not_contains:
        hits = [n for n in names if fnmatch.fnmatch(n, pat) or fnmatch.fnmatch(Path(n).name, pat)]
        if hits:
            problems.append(f"unexpected {hits[:3]}")
    expected_parts = []
    if "count" in params:
        op = normalize_op(str(params.get("op", "eq")))
        if not compare(len(counted), op, params["count"]):
            problems.append(f"{len(counted)} entries matching {include!r}, expected {describe(op, params['count'])}")
        expected_parts.append(f"count({include}) {describe(op, params['count'])}")
    if contains:
        expected_parts.append(f"contains {contains}")
    if not_contains:
        expected_parts.append(f"lacks {not_contains}")
    return Outcome(not problems, {"entries": len(names), "matching": len(counted)}, "; ".join(expected_parts) or "exists",
                   f"{len(names)} entries: {_clip(', '.join(names[:12]), 200)}", "; ".join(problems))


# --------------------------------------------------------------------------------------
# command
# --------------------------------------------------------------------------------------
def _argv(value: Any) -> list[str]:
    if isinstance(value, list) and value:
        return [str(v) for v in value]
    if isinstance(value, str) and value.strip():
        if os.name == "nt":
            # Preserve Windows backslashes in unquoted paths while stripping outer quotes.
            raw_tokens = shlex.split(value, posix=False)
            out: list[str] = []
            for tok in raw_tokens:
                if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
                    inner = tok[1:-1]
                    if tok[0] == '"':
                        inner = inner.replace('\\"', '"')
                    out.append(inner)
                else:
                    out.append(tok)
            return out
        return shlex.split(value, posix=True)
    raise SpecError("command needs a non-empty 'argv' list")


def run_argv(argv: list[str], cwd: Path, timeout: float, env: dict[str, str] | None = None,
             stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    exe = shutil.which(argv[0]) if not os.path.isabs(argv[0]) else None
    full = [exe or argv[0], *argv[1:]]
    return subprocess.run(full, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **(env or {})}, input=stdin, shell=False,
                          encoding="utf-8", errors="replace")


@register("command", ("argv|cmd",), reliability=0.95, explain=lambda p: (
    f"command `{' '.join(_argv(p.get('argv', p.get('cmd'))))}` exits with "
    + describe(p.get("exit_code_op", "eq"), p.get("exit_code", 0))
    + (f" and stdout contains {p['stdout_contains']!r}" if p.get("stdout_contains") else "")
    + (f" and stdout matches /{p['stdout_regex']}/" if p.get("stdout_regex") else "")))
def check_command(params: dict[str, Any], ctx: Context) -> Outcome:
    argv = _argv(params.get("argv", params.get("cmd")))
    cwd = ctx.path(params["cwd"]) if params.get("cwd") else ctx.objective.root
    if not cwd.is_dir():
        raise FileNotFoundError(f"working directory does not exist: {cwd}")
    timeout = float(params.get("timeout", ctx.default_timeout))
    start = time.perf_counter()
    try:
        proc = run_argv(argv, cwd, timeout, {k: str(v) for k, v in (params.get("env") or {}).items()}, params.get("stdin"))
    except subprocess.TimeoutExpired:
        return Outcome(False, {"timeout": True}, f"finishes within {timeout}s", f"timed out after {timeout}s",
                       "command timed out")
    except FileNotFoundError as exc:
        return Outcome(False, {"exit_code": None}, "command exists", str(exc), f"executable not found: {argv[0]}")
    elapsed = time.perf_counter() - start
    problems = []
    code_op = normalize_op(str(params.get("exit_code_op", "eq")))
    want_code = params.get("exit_code", 0)
    if not compare(proc.returncode, code_op, want_code):
        problems.append(f"exit code {proc.returncode}, expected {describe(code_op, want_code)}")
    out, err = proc.stdout or "", proc.stderr or ""
    exp_parts = [f"exit code {describe(code_op, want_code)}"]
    for key, stream, neg in (("stdout_contains", out, False), ("stderr_contains", err, False),
                             ("stdout_not_contains", out, True), ("stderr_not_contains", err, True)):
        if key in params:
            needles = params[key] if isinstance(params[key], list) else [params[key]]
            exp_parts.append(f"{key} {needles!r}" if len(needles) > 1 else f"{key} {needles[0]!r}")
            for n in needles:
                if (str(n) in stream) == neg:
                    problems.append(f"{key.split('_')[0]} {'contains' if neg else 'lacks'} {n!r}")
    for key, stream in (("stdout_regex", out), ("stderr_regex", err)):
        if key in params:
            exp_parts.append(f"{key} /{params[key]}/")
            if not re.search(str(params[key]), stream, re.M):
                problems.append(f"{key.split('_')[0]} does not match /{params[key]}/")
    if "max_seconds" in params:
        exp_parts.append(f"<= {params['max_seconds']}s")
        if elapsed > float(params["max_seconds"]):
            problems.append(f"took {elapsed:.2f}s > {params['max_seconds']}s")
    tail = (out.strip().splitlines() or [""])[-3:]
    etail = (err.strip().splitlines() or [""])[-2:]
    ev = f"exit={proc.returncode} in {elapsed:.2f}s; stdout: {_clip(' | '.join(tail), 200)}"
    if err.strip():
        ev += f"; stderr: {_clip(' | '.join(etail), 160)}"
    return Outcome(not problems, {"exit_code": proc.returncode, "seconds": round(elapsed, 3)}, "; ".join(exp_parts), ev, "; ".join(problems))


# --------------------------------------------------------------------------------------
# sqlite / http / port / process
# --------------------------------------------------------------------------------------
@register("sqlite_query", ("db|path", "query"), explain=lambda p: (
    f"SQLite `{p.get('db', p.get('path'))}`: `{p['query']}` "
    + ("returns the expected rows" if "rows" in p else f"row count {describe(p.get('op', 'eq'), p['row_count'])}" if "row_count" in p
       else describe(p.get("op", "eq"), p.get("value")))))
def check_sqlite_query(params: dict[str, Any], ctx: Context) -> Outcome:
    db = ctx.path(params.get("db", params.get("path")))
    if not db.is_file():
        raise FileNotFoundError(f"no such database: {db}")
    uri = db.resolve().as_uri() + "?mode=ro"
    max_rows = int(params.get("max_rows", 1000))
    conn = sqlite3.connect(uri, uri=True, timeout=float(params.get("timeout", 5)))
    try:
        cur = conn.execute(str(params["query"]), params.get("params", []))
        rows = [list(r) for r in cur.fetchmany(max_rows)]
        extra_count = sum(1 for _ in cur) if "row_count" in params else (1 if cur.fetchone() is not None else 0)
    finally:
        conn.close()
    total_rows = len(rows) + extra_count
    ev = f"{total_rows if 'row_count' in params else len(rows)} row(s)" + (
        f" (truncated at {max_rows})" if extra_count and "row_count" not in params else ""
    ) + f": {_clip(json.dumps(rows[:3], default=str), 200)}"
    if "rows" in params:
        expected_rows = [list(r) if isinstance(r, (list, tuple)) else [r] for r in params["rows"]]
        ok = not extra_count and len(rows) == len(expected_rows) and all(
            len(a) == len(b) and all(compare(x, "eq", y) for x, y in zip(a, b)) for a, b in zip(rows, expected_rows))
        return Outcome(ok, rows[:20], f"rows == {expected_rows[:5]}", ev)
    if "row_count" in params:
        op = normalize_op(str(params.get("op", "eq")))
        return Outcome(compare(total_rows, op, params["row_count"]), total_rows, f"row count {describe(op, params['row_count'])}", ev)
    present = bool(rows) and bool(rows[0])
    scalar = rows[0][0] if present else None
    op, value = _op_value(params, "exists" if "value" not in params else "eq")
    return Outcome(compare(scalar, op, value, present=present, **_tol(params)), scalar,
                   describe(op, value, **_tol(params)), ev)


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


@register("http_get", ("url",), reliability=0.9, explain=lambda p: (
    f"GET {p['url']} returns status {p.get('status', 200)}"
    + (f" and body contains {p['body_contains']!r}" if p.get("body_contains") else "")
    + (f" and {p['json_path']} {describe(p.get('op', 'eq'), p.get('value'))}" if p.get("json_path") else "")))
def check_http_get(params: dict[str, Any], ctx: Context) -> Outcome:
    url = str(params["url"])
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SpecError(f"unsupported URL scheme {parsed.scheme!r}")
    handlers: list[Any] = []
    if (parsed.hostname or "").lower() in _LOCAL_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": "objective-verifier/0.1", **(params.get("headers") or {})})
    timeout = float(params.get("timeout", 5))
    start = time.perf_counter()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status, body = resp.status, resp.read(int(params.get("max_bytes", 2_000_000)))
    except urllib.error.HTTPError as exc:
        try:
            status, body = exc.code, exc.read(200_000) if exc.fp else b""
        finally:
            exc.close()
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return Outcome(False, {"status": None}, f"status {params.get('status', 200)}", f"request failed: {reason}",
                       f"unreachable: {reason}")
    ms = (time.perf_counter() - start) * 1000
    text = body.decode("utf-8", errors="replace")
    want = params.get("status", 200)
    wants = want if isinstance(want, list) else [want]
    problems = []
    exp_parts = [f"status in {wants}"]
    if status not in [int(w) for w in wants]:
        problems.append(f"status {status} not in {wants}")
    if params.get("body_contains"):
        exp_parts.append(f"body contains {params['body_contains']!r}")
        if str(params["body_contains"]) not in text:
            problems.append(f"body lacks {params['body_contains']!r}")
    if params.get("body_regex"):
        exp_parts.append(f"body matches /{params['body_regex']}/")
        if not re.search(str(params["body_regex"]), text):
            problems.append(f"body does not match /{params['body_regex']}/")
    if params.get("json_path"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            problems.append("body is not JSON")
        else:
            sub = _json_eval(data, params, url)
            exp_parts.append(f"{params['json_path']} {sub.expected}")
            if not sub.passed:
                problems.append(f"{params['json_path']}: {sub.evidence}, expected {sub.expected}")
    if params.get("max_ms") is not None:
        exp_parts.append(f"<= {params['max_ms']}ms")
        if ms > float(params["max_ms"]):
            problems.append(f"took {ms:.0f}ms > {params['max_ms']}ms")
    return Outcome(not problems, {"status": status, "ms": round(ms, 1), "bytes": len(body)}, "; ".join(exp_parts),
                   f"HTTP {status} in {ms:.0f}ms; body: {_clip(text.strip(), 160)}", "; ".join(problems))


@register("port_listening", ("port",), reliability=0.85, explain=lambda p: (
    f"port {p['port']} on {p.get('host', '127.0.0.1')} is " + ("listening" if p.get("listening", True) else "closed")))
def check_port_listening(params: dict[str, Any], ctx: Context) -> Outcome:
    host, port = str(params.get("host", "127.0.0.1")), int(params["port"])
    if not 1 <= port <= 65535:
        raise SpecError(f"port must be in 1..65535, got {port}")
    want = bool(params.get("listening", True))
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=float(params.get("timeout", 2))):
            listening, detail = True, f"connected in {(time.perf_counter() - start) * 1000:.1f}ms"
    except OSError as exc:
        listening, detail = False, f"{type(exc).__name__}: {exc}"
    return Outcome(listening == want, {"listening": listening}, "listening" if want else "closed", f"{host}:{port} {detail}")


def list_processes() -> list[str]:
    """Names of running processes (best effort, cross-platform, no third-party deps)."""
    if sys.platform == "win32":
        proc = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=20,
                              encoding="utf-8", errors="replace")
        return [row[0] for row in csv.reader(io.StringIO(proc.stdout)) if row]
    proc_dir = Path("/proc")
    if proc_dir.is_dir():
        names = []
        for d in proc_dir.iterdir():
            if d.name.isdigit():
                try:
                    names.append((d / "comm").read_text(encoding="utf-8", errors="replace").strip())
                    names.append((d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip())
                except OSError:
                    continue
        return [n for n in names if n]
    proc = subprocess.run(["ps", "-A", "-o", "command="], capture_output=True, text=True, timeout=20,
                          encoding="utf-8", errors="replace")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


@register("process_running", ("name",), reliability=0.8, explain=lambda p: (
    f"a process matching {p['name']!r} is " + ("running" if p.get("running", True) else "not running")))
def check_process_running(params: dict[str, Any], ctx: Context) -> Outcome:
    name = str(params["name"]).lower()
    want = bool(params.get("running", True))
    matches = sorted({p for p in list_processes() if name in p.lower()})
    found = bool(matches)
    return Outcome(found == want, {"matches": len(matches)}, "running" if want else "not running",
                   f"{len(matches)} matching process(es): {_clip(', '.join(matches[:5]), 160)}")


# --------------------------------------------------------------------------------------
# numeric
# --------------------------------------------------------------------------------------
def _numeric_source(params: dict[str, Any], ctx: Context) -> tuple[Any, str]:
    default_rx = r"(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    if "actual" in params:
        return params["actual"], "literal"
    if "argv" in params or "cmd" in params:
        argv = _argv(params.get("argv", params.get("cmd")))
        proc = run_argv(argv, ctx.objective.root, float(params.get("timeout", ctx.default_timeout)))
        if proc.returncode != 0 and not params.get("allow_nonzero"):
            raise RuntimeError(f"command exited with {proc.returncode}: {_clip((proc.stderr or proc.stdout).strip(), 160)}")
        text = proc.stdout
        rx = params.get("regex", default_rx)
        m = re.search(str(rx), text)
        if not m:
            raise ValueError(f"no match for /{rx}/ in command output")
        return (m.group(1) if m.groups() else m.group(0)), f"stdout of `{' '.join(argv)}`"
    path = ctx.path(params.get("path"))
    if "json_path" in params:
        ok, v = jsonpath.first(_load_json(path, params), str(params["json_path"]))
        if not ok:
            raise KeyError(f"{params['json_path']} not found in {path.name}")
        return v, f"{_rel(path, ctx)}:{params['json_path']}"
    text = _read_text(path, params)
    rx = params.get("regex", default_rx)
    m = re.search(str(rx), text)
    if not m:
        raise ValueError(f"no match for /{rx}/ in {path.name}")
    return (m.group(1) if m.groups() else m.group(0)), f"{_rel(path, ctx)} /{rx}/"


@register("numeric", ("value",), explain=lambda p: (
    f"number from {p.get('path', 'command' if 'argv' in p else 'literal')}"
    + (f":{p['json_path']}" if p.get("json_path") else "")
    + f" {describe(p.get('op', 'approx'), p['value'], p.get('abs_tol', p.get('tolerance')), p.get('rel_tol'))}"))
def check_numeric(params: dict[str, Any], ctx: Context) -> Outcome:
    raw, where = _numeric_source(params, ctx)
    n = to_number(raw)
    if n is None:
        raise ValueError(f"{raw!r} from {where} is not a number")
    op = normalize_op(str(params.get("op", "approx")))
    tol = _tol(params)
    return Outcome(compare(n, op, params["value"], **tol), n, describe(op, params["value"], **tol), f"{where} = {n}")


# --------------------------------------------------------------------------------------
# IronTrace
# --------------------------------------------------------------------------------------
def _event_data(ev: dict[str, Any]) -> dict[str, Any]:
    d = ev.get("data")
    return d if isinstance(d, dict) else {}


def load_trace(path: Path) -> list[dict[str, Any]]:
    raw_lines = [(i, line) for i, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1) if line.strip()]
    events: list[dict[str, Any]] = []
    for idx, (lineno, line) in enumerate(raw_lines):
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as exc:
            # Tolerate a crash-truncated trailing line when earlier valid events exist
            if idx == len(raw_lines) - 1 and events:
                break
            raise ValueError(f"{path.name}:{lineno}: invalid JSON ({exc.msg})") from exc
        if isinstance(ev, dict):
            events.append(ev)
    return events


def _trace(params: dict[str, Any], ctx: Context) -> tuple[list[dict[str, Any]], str]:
    path = ctx.path(params.get("trace", params.get("path")))
    key = str(path)
    if key not in ctx._trace_cache:
        if not path.is_file():
            raise FileNotFoundError(f"no such trace: {path}")
        ctx._trace_cache[key] = load_trace(path)
    return ctx._trace_cache[key], _rel(path, ctx)


@register("trace_status", ("trace|path",), explain=lambda p: f"IronTrace run ends with status {p.get('status', 'success')!r}")
def check_trace_status(params: dict[str, Any], ctx: Context) -> Outcome:
    events, label = _trace(params, ctx)
    ends = [e for e in events if e.get("type") == "run_end"]
    want = params.get("status", "success")
    if not ends:
        return Outcome(False, None, f"status {want!r}", f"{label}: no run_end event (run incomplete?)", "no run_end")
    data = _event_data(ends[-1])
    status = data.get("status")
    return Outcome(status == want, status, f"status {want!r}", f"{label}: run_end status={status!r} summary={_clip(str(data.get('summary', '')), 120)!r}")


@register("trace_tool_called", ("trace|path", "tool"), explain=lambda p: (
    f"IronTrace run called tool {p['tool']!r} at least {p.get('min_count', 1)} time(s)" + (" successfully" if p.get("ok") else "")))
def check_trace_tool_called(params: dict[str, Any], ctx: Context) -> Outcome:
    events, label = _trace(params, ctx)
    tool = str(params["tool"])
    results: dict[str, dict[str, Any]] = {}
    for e in events:
        if e.get("type") == "tool_result":
            d = _event_data(e)
            cid = d.get("call_id")
            if cid is not None:
                results[str(cid)] = d
    calls = []
    for e in events:
        d = _event_data(e)
        if e.get("type") == "tool_call" and (d.get("tool") == tool or fnmatch.fnmatch(str(d.get("tool")), tool)):
            want_args = params.get("args_contains") or {}
            args = d.get("args") if isinstance(d.get("args"), dict) else {}
            if all(args.get(k) == v for k, v in want_args.items()):
                cid = d.get("call_id")
                calls.append((d, results.get(str(cid)) if cid is not None else None))
    if "ok" in params and params["ok"] is not None:
        want_ok = bool(params["ok"])
        calls = [c for c in calls if c[1] is not None and c[1].get("ok") is want_ok]
    n = len(calls)
    min_count = int(params.get("min_count", 1))
    max_count = params.get("max_count")
    passed = n >= min_count and (max_count is None or n <= int(max_count))
    return Outcome(passed, n, f">= {min_count} call(s)" + (f", <= {max_count}" if max_count is not None else ""),
                   f"{label}: {n} matching call(s) to {tool!r}")


@register("trace_no_errors", ("trace|path",), explain=lambda p: "IronTrace run has no error events or failed tool results")
def check_trace_no_errors(params: dict[str, Any], ctx: Context) -> Outcome:
    events, label = _trace(params, ctx)
    allow = set(params.get("allow_kinds", []))
    errors = [e for e in events if e.get("type") == "error" and _event_data(e).get("kind") not in allow]
    failed = [] if params.get("include_failed_tools") is False else [
        e for e in events if e.get("type") == "tool_result" and _event_data(e).get("ok") is False]
    msgs = [str(_event_data(e).get("message") or _event_data(e).get("error")) for e in errors + failed]
    return Outcome(not errors and not failed, {"errors": len(errors), "failed_tool_results": len(failed)}, "0 errors",
                   f"{label}: {len(errors)} error event(s), {len(failed)} failed tool result(s)"
                   + (f"; first: {_clip(msgs[0], 140)}" if msgs else ""))


# --------------------------------------------------------------------------------------
# python predicate (opt-in) and judge
# --------------------------------------------------------------------------------------
_PY_RUNNER = r'''
import json, sys
from pathlib import Path
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
root = Path(sys.argv[1])
out_file = Path(sys.argv[2])
def read_text(p, encoding="utf-8"):
    return (root / p).read_text(encoding=encoding)
def load_json(p):
    return json.loads(read_text(p))
src = sys.stdin.buffer.read().decode("utf-8")
ns = {"root": root, "Path": Path, "json": json, "read_text": read_text, "load_json": load_json}
missing_result = False
try:
    result = eval(compile(src, "<predicate>", "eval"), ns)
except SyntaxError:
    exec(compile(src, "<predicate>", "exec"), ns)
    missing_result = "result" not in ns
    result = ns.get("result")
out_file.write_text(json.dumps({"result": bool(result), "observed": repr(result)[:500], "missing_result": missing_result}), encoding="utf-8")
'''


@register("python", ("code|expr",), reliability=0.95, explain=lambda p: f"python predicate `{_clip(p.get('code', p.get('expr', '')), 80)}` is true")
def check_python(params: dict[str, Any], ctx: Context) -> Outcome:
    if not ctx.allow_python:
        raise Skip("python predicates are disabled (use --allow-python)")
    code = str(params.get("code", params.get("expr")))
    with tempfile.TemporaryDirectory(prefix="ov-py-") as tmp:
        runner = Path(tmp) / "runner.py"
        out_file = Path(tmp) / "result.json"
        runner.write_text(_PY_RUNNER, encoding="utf-8")
        proc = subprocess.run([sys.executable, "-I", str(runner), str(ctx.objective.root), str(out_file)],
                              input=code, capture_output=True, text=True, timeout=float(params.get("timeout", 10)),
                              cwd=str(ctx.objective.root), encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise RuntimeError(_clip((proc.stderr.strip().splitlines() or ["predicate failed"])[-1], 200))
        if not out_file.is_file():
            raise RuntimeError("predicate exited without writing a result")
        data = json.loads(out_file.read_text(encoding="utf-8"))
    msg = "predicate did not assign 'result'" if data.get("missing_result") else ""
    return Outcome(bool(data["result"]), data["observed"], "truthy", f"predicate returned {data['observed']}", msg)


@register("judge", ("clause",), reliability=0.6, explain=lambda p: f"judge decides: {p['clause']!r}")
def check_judge(params: dict[str, Any], ctx: Context) -> Outcome:
    if ctx.judge is None:
        raise Skip("no judge configured for clause")
    verdict = ctx.judge.judge(str(params["clause"]), {"root": str(ctx.objective.root), **(params.get("context") or {})})
    if verdict.passed is None:
        raise Skip(f"judge abstained: {verdict.rationale}")
    return Outcome(bool(verdict.passed), verdict.passed, "judge says true", _clip(verdict.rationale, 300),
                   confidence=max(0.0, min(1.0, verdict.confidence)))
