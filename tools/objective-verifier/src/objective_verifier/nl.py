"""Natural-language → check-plan compiler (deterministic heuristics) and judge stubs.

The compiler splits an objective into clauses and maps each clause onto checks using a set of
phrasing families. Every parsed clause carries a confidence; clauses no family understands are
returned in ``unparsed`` (or, if ``use_judge`` is set, turned into ``judge`` checks that a
pluggable :class:`~objective_verifier.checks.Judge` decides at verification time).
"""
from __future__ import annotations

import re
import shlex
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .checks import JudgeVerdict
from .spec import Check, Group, Node, Objective

# --------------------------------------------------------------------------------------
# lexical helpers
# --------------------------------------------------------------------------------------
_Q = r"""(?:`[^`]+`|"[^"]+"|'[^']+')"""
PATH = rf"(?:{_Q}|[\w.~$:{{}}/\\-]*[/\\.][\w.~$:{{}}/\\*-]*\w)"
NUM = r"-?\d[\d,]*(?:\.\d+)?"
CMP_WORDS = {
    "at least": "gte", "no fewer than": "gte", "not less than": "gte", "a minimum of": "gte", "minimum": "gte",
    "at most": "lte", "no more than": "lte", "not more than": "lte", "a maximum of": "lte", "up to": "lte",
    "maximum": "lte", "more than": "gt", "over": "gt", "greater than": "gt", "above": "gt", "fewer than": "lt",
    "less than": "lt", "under": "lt", "below": "lt", "exactly": "eq", "precisely": "eq", "equal to": "eq",
    ">=": "gte", "<=": "lte", ">": "gt", "<": "lt", "==": "eq", "=": "eq",
}
_CMP_RX = "|".join(sorted((re.escape(k) for k in CMP_WORDS), key=len, reverse=True))
CMP = rf"(?:(?P<cmp>{_CMP_RX})\s*)?(?P<num>{NUM})"

_MODALS = re.compile(r"\b(?:should|must|shall|will|needs? to|has to|have to|is expected to)\s+(not\s+)?(\w+)", re.I)
_LEAD = re.compile(
    r"^(?:(?:and|also|then|finally|additionally|plus)\s+)?(?:please\s+)?(?:(?:make sure|ensure|verify|check|confirm|"
    r"assert|validate)\s+(?:that\s+)?)?(?:that\s+)?", re.I)


def _third_person(verb: str) -> str:
    v = verb.lower()
    irregular = {"be": "is", "have": "has", "do": "does", "go": "goes"}
    if v in irregular:
        return irregular[v]
    if re.search(r"(?:s|sh|ch|x|z|o)$", v):
        return v + "es"
    if re.search(r"[^aeiou]y$", v):
        return v[:-1] + "ies"
    return v + "s"


def normalize_clause(text: str) -> str:
    s = " ".join(text.strip().split())
    s = s.rstrip(" .!;,")
    s = _LEAD.sub("", s)

    def modal(m: re.Match[str]) -> str:
        neg, verb = m.group(1), m.group(2)
        if neg:
            return f"is not" if verb.lower() == "be" else f"does not {verb}"
        return _third_person(verb)

    s = _MODALS.sub(modal, s)
    s = re.sub(r"(?<!does not )(?<!doesn't )\b(exist|contain|pass|succeed)$", lambda m: _third_person(m.group(1)), s)
    return s


def unquote(token: str) -> str:
    t = token.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "`\"'":
        return t[1:-1]
    return t.rstrip(".,;:")


def parse_value(raw: str) -> Any:
    s = raw.strip().rstrip(".")
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "`\"'":
        return s[1:-1]
    low = s.lower()
    if low in ("true", "on", "enabled"):
        return True
    if low in ("false", "off", "disabled"):
        return False
    if low in ("null", "none", "nil", "empty"):
        return None
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d[\d,]*(?:\.\d+)?", s):
        v = s.replace(",", "")
        return float(v) if "." in v else int(v)
    return s


def _num(text: str) -> int | float:
    v = text.replace(",", "")
    return float(v) if "." in v else int(v)


def cmp_op(word: str | None) -> str:
    return CMP_WORDS.get((word or "").lower().strip(), "eq")


def parse_comparison(raw: str) -> tuple[str, Any, dict[str, Any]]:
    """Parse '>= 5', 'at least 5', 'approximately 3.14 ± 0.01', 'between 1 and 2', 'true', '"x"'."""
    s = raw.strip().rstrip(".")
    m = re.match(rf"^(?:approximately|about|around|roughly|close to|~|≈)\s*({NUM})"
                 rf"(?:\s*(?:±|\+/-|\+-|within|with a tolerance of|give or take)\s*({NUM})(%?))?$", s, re.I)
    if m:
        extra: dict[str, Any] = {}
        if m.group(2):
            if m.group(3):
                extra["rel_tol"] = _num(m.group(2)) / 100.0
            else:
                extra["abs_tol"] = _num(m.group(2))
        else:
            extra["rel_tol"] = 0.01
        return "approx", _num(m.group(1)), extra
    m = re.match(rf"^between\s+({NUM})\s+and\s+({NUM})$", s, re.I)
    if m:
        return "between", [_num(m.group(1)), _num(m.group(2))], {}
    m = re.match(rf"^({_CMP_RX})\s*({NUM})$", s, re.I)
    if m:
        return cmp_op(m.group(1)), _num(m.group(2)), {}
    m = re.match(r"^(?:not|not equal to)\s+(.+)$", s, re.I)
    if m:
        return "ne", parse_value(m.group(1)), {}
    return "eq", parse_value(s), {}


def _json_path(key: str) -> str:
    k = unquote(key)
    return k if k.startswith("$") else "$." + k


def _is_csv(path: str) -> bool:
    return path.lower().endswith((".csv", ".tsv"))


# --------------------------------------------------------------------------------------
# compile model
# --------------------------------------------------------------------------------------
@dataclass
class ClauseParse:
    text: str
    normalized: str
    family: str
    confidence: float
    checks: list[Check]
    mode: str = "all"  # how the clause's checks combine

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "normalized": self.normalized, "family": self.family,
                "confidence": round(self.confidence, 3), "checks": [c.to_dict() for c in self.checks],
                "mode": self.mode}


@dataclass
class CompileResult:
    objective: Objective
    clauses: list[ClauseParse]
    unparsed: list[str]
    warnings: list[str] = field(default_factory=list)

    @property
    def confidence(self) -> float:
        total = len(self.clauses) + len(self.unparsed)
        if not total:
            return 0.0
        return round(sum(c.confidence for c in self.clauses) / total, 3)

    def to_dict(self) -> dict[str, Any]:
        return {"spec": self.objective.to_dict(), "confidence": self.confidence,
                "clauses": [c.to_dict() for c in self.clauses], "unparsed": self.unparsed, "warnings": self.warnings}


@dataclass
class _Opts:
    db: str | None
    trace: str | None
    warnings: list[str]


Rule = tuple[str, re.Pattern[str], Callable[[re.Match[str], _Opts], tuple[list[Check], float, str] | None]]
RULES: list[Rule] = []


def rule(family: str, pattern: str):
    rx = re.compile("^" + pattern + "$", re.IGNORECASE)

    def deco(fn: Callable[[re.Match[str], _Opts], tuple[list[Check], float, str] | None]):
        RULES.append((family, rx, fn))
        return fn
    return deco


def _path_conf(raw: str) -> float:
    if raw[:1] in "`\"'":
        return 0.0
    if re.search(r"[/\\]", raw) or re.search(r"\.\w{1,5}$", raw):
        return -0.03
    return -0.2


# --------------------------------------------------------------------------------------
# phrasing families (order matters: specific before generic)
# --------------------------------------------------------------------------------------
_FILEWORD = r"(?:the\s+)?(?:(?:output|input|result|generated|csv|json|log|config(?:uration)?)\s+)?(?P<kind>file|directory|folder|dir)?\s*"
_UNITS = r"(?P<unit>rows?|lines?|records?|entries|bytes|data rows?)"


def _apply_byte_size(params: dict[str, Any], op: str, n: int | float) -> None:
    val = int(n)
    if op == "eq":
        params["min_size"] = val
        params["max_size"] = val
    elif op == "gt":
        params["min_size"] = val + 1
    elif op == "gte":
        params["min_size"] = val
    elif op == "lt":
        params["max_size"] = max(0, val - 1)
    else:
        params["max_size"] = val


@rule("file_exists", _FILEWORD + rf"(?P<path>{PATH})\s+(?:exists|is present|has been (?:created|written|generated)|"
      rf"was (?:created|written|generated)|is (?:created|written|generated))"
      rf"(?:,?\s+(?:and\s+)?(?:with|has|have|contains|contain|containing|having)\s+{CMP}\s+{_UNITS})?(?P<nonempty>\s+and is not empty)?")
def _file_exists(m: re.Match[str], o: _Opts):
    raw = m.group("path")
    path = unquote(raw)
    kind = {"directory": "dir", "folder": "dir", "dir": "dir", "file": "file"}.get((m.group("kind") or "").lower(), "any")
    base = Check("file_exists", {"path": path, **({"kind": kind} if kind != "any" else {})})
    if m.group("nonempty"):
        base.params["non_empty"] = True
    checks = [base]
    conf = 0.95 + _path_conf(raw)
    if m.group("num"):
        n, op, unit = _num(m.group("num")), cmp_op(m.group("cmp")), m.group("unit").lower()
        if unit.startswith("byte"):
            _apply_byte_size(base.params, op, n)
        elif unit.startswith(("row", "record", "entr", "data")) and _is_csv(path):
            checks.append(Check("csv_row_count", {"path": path, "op": op, "value": n}))
        else:
            checks.append(Check("file_lines", {"path": path, "op": op, "value": n}))
            if unit.startswith(("row", "record")):
                conf -= 0.1
    return checks, conf, "all"


@rule("file_absent", _FILEWORD + rf"(?P<path>{PATH})\s+(?:does not exist|doesn't exist|is absent|is missing|"
      r"(?:was|has been|is) (?:deleted|removed)|no longer exists|is not present)")
def _file_absent(m: re.Match[str], o: _Opts):
    raw = m.group("path")
    return [Check("file_exists", {"path": unquote(raw), "exists": False})], 0.93 + _path_conf(raw), "all"


@rule("dir_count", r"(?:the\s+)?(?:directory|folder|dir)\s+(?P<path>" + PATH + r"|\S+)\s+(?:contains|has|holds)\s+"
      + CMP + r"\s+(?:(?P<ext>\.?\w+)\s+)?files?")
def _dir_count(m: re.Match[str], o: _Opts):
    params: dict[str, Any] = {"path": unquote(m.group("path")), "count": _num(m.group("num")), "op": cmp_op(m.group("cmp"))}
    if m.group("ext"):
        ext = m.group("ext").lstrip(".")
        params["include"] = f"*.{ext}"
    return [Check("dir_listing", params)], 0.9, "all"


@rule("dir_not_empty", r"(?:the\s+)?(?:directory|folder|dir)\s+(?P<path>" + PATH + r"|\S+)\s+is not empty")
def _dir_not_empty(m: re.Match[str], o: _Opts):
    return [Check("dir_listing", {"path": unquote(m.group("path")), "count": 1, "op": "gte"})], 0.9, "all"


@rule("row_count", _FILEWORD + rf"(?P<path>{PATH})\s+(?:has|contains|includes|holds|with)\s+{CMP}\s+{_UNITS}")
def _row_count(m: re.Match[str], o: _Opts):
    raw = m.group("path")
    path = unquote(raw)
    n, op, unit = _num(m.group("num")), cmp_op(m.group("cmp")), m.group("unit").lower()
    if unit.startswith("byte"):
        params: dict[str, Any] = {"path": path}
        _apply_byte_size(params, op, n)
        return [Check("file_exists", params)], 0.85, "all"
    if _is_csv(path) and not unit.startswith("line"):
        return [Check("csv_row_count", {"path": path, "op": op, "value": n})], 0.93 + _path_conf(raw), "all"
    return [Check("file_lines", {"path": path, "op": op, "value": n})], 0.85 + _path_conf(raw), "all"


@rule("csv_columns", _FILEWORD + rf"(?P<path>{PATH})\s+(?:has|contains|includes)\s+(?:the\s+)?(?:columns?|headers?|fields?)\s+(?P<cols>.+)")
def _csv_columns(m: re.Match[str], o: _Opts):
    cols = [unquote(c) for c in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", m.group("cols")) if c.strip()]
    return [Check("csv_columns", {"path": unquote(m.group("path")), "required": cols})], 0.88, "all"


@rule("csv_column", r"(?:the\s+)?column\s+(?P<col>" + _Q + r"|\S+)\s+(?:in|of)\s+(?P<path>" + PATH + r")\s+"
      r"(?P<pred>has no empty values|has no blanks|is never empty|is always filled|is not empty|is unique|has unique values|"
      r"has no duplicates|sums to\s+(?P<sum>.+)|(?:has (?:a )?)?(?:maximum|max) (?:of\s+)?(?P<max>.+)|(?:has (?:a )?)?(?:minimum|min) (?:of\s+)?(?P<min>.+))")
def _csv_column(m: re.Match[str], o: _Opts):
    params: dict[str, Any] = {"path": unquote(m.group("path")), "column": unquote(m.group("col"))}
    pred = m.group("pred").lower()
    if m.group("sum"):
        op, val, extra = parse_comparison(m.group("sum"))
        params.update({"aggregate": "sum", "op": "approx" if op == "eq" and isinstance(val, float) else op, "value": val, **extra})
        if params["op"] == "approx" and not extra:
            params["abs_tol"] = 0.005
    elif m.group("max") or m.group("min"):
        agg = "max" if m.group("max") else "min"
        op, val, extra = parse_comparison(m.group("max") or m.group("min"))
        params.update({"aggregate": agg, "op": op, "value": val, **extra})
    elif "unique" in pred or "duplicates" in pred:
        params.update({"aggregate": "unique", "op": "truthy"})
    else:
        params.update({"aggregate": "not_empty", "op": "truthy"})
    return [Check("csv_column", params)], 0.88, "all"


@rule("file_hash", _FILEWORD + rf"(?P<path>{PATH})\s+(?:has|matches)\s+(?:the\s+)?(?P<algo>sha256|sha1|md5|sha512)\s+"
      r"(?:hash|checksum|digest)?\s*(?:of\s+)?(?P<digest>[0-9a-fA-F]{32,128})")
def _file_hash(m: re.Match[str], o: _Opts):
    return [Check("file_hash", {"path": unquote(m.group("path")), m.group("algo").lower(): m.group("digest").lower()})], 0.97, "all"


_JSONFILE = r"(?P<path>(?:" + _Q + r"|[\w.~$:{}/\\-]+)\.json[`\"']?)"
_KEY = r"(?P<key>" + _Q + r"|\$?[\w$.\[\]*-]+)"
_SETTO = r"(?:set to|equal to|equals|equalling|=|==|of|as|is|should be|with value|with a value of)"


@rule("json_key_value", rf"(?:the\s+)?(?:file\s+|config(?:uration)?\s+)?{_JSONFILE}\s+(?:has|contains|sets)\s+"
      rf"(?:the\s+|a\s+)?(?:key\s+|field\s+|setting\s+|property\s+|value\s+)?{_KEY}\s+{_SETTO}\s+(?P<val>.+)")
def _json_kv(m: re.Match[str], o: _Opts):
    op, val, extra = parse_comparison(m.group("val"))
    return [Check("json_path", {"path": unquote(m.group("path")), "json_path": _json_path(m.group("key")), "op": op,
                                "value": val, **extra})], 0.92, "all"


@rule("json_key_value", rf"(?:in\s+)?{_JSONFILE},?\s+(?:the\s+)?(?:key\s+|field\s+|setting\s+|value of\s+)?{_KEY}\s+"
      rf"(?:is|equals|==|=|should be)\s+(?P<val>.+)")
def _json_kv2(m: re.Match[str], o: _Opts):
    return _json_kv(m, o)


@rule("json_key_value", rf"(?:the\s+)?(?:key\s+|field\s+|setting\s+|value of\s+)?{_KEY}\s+(?:in|of|from)\s+{_JSONFILE}\s+"
      rf"(?:is|equals|==|=|should be)\s+(?P<val>.+)")
def _json_kv3(m: re.Match[str], o: _Opts):
    return _json_kv(m, o)


@rule("json_key_exists", rf"(?:the\s+)?(?:file\s+|config(?:uration)?\s+)?{_JSONFILE}\s+(?P<neg>has|contains|does not have|"
      rf"doesn't have|lacks)\s+(?:a\s+|the\s+|an\s+)?(?:key|field|property|setting|entry)\s+{_KEY}")
def _json_key_exists(m: re.Match[str], o: _Opts):
    neg = m.group("neg").lower() in ("does not have", "doesn't have", "lacks")
    return [Check("json_path", {"path": unquote(m.group("path")), "json_path": _json_path(m.group("key")),
                                "op": "not_exists" if neg else "exists"})], 0.9, "all"


@rule("file_contains", _FILEWORD + rf"(?P<path>{PATH})\s+(?P<neg>does not contain|doesn't contain|does not mention|"
      r"contains|includes|mentions|has the (?:text|string|word|phrase))\s+(?:the\s+(?:text|string|word|phrase)\s+)?(?P<text>.+)")
def _file_contains(m: re.Match[str], o: _Opts):
    raw = m.group("path")
    text = m.group("text").strip()
    quoted = text[:1] in "`\"'" and text[-1:] == text[:1]
    neg = m.group("neg").lower().startswith("does") or m.group("neg").lower().startswith("doesn")
    params: dict[str, Any] = {"path": unquote(raw), "text": unquote(text) if quoted else text}
    if neg:
        params["negate"] = True
    return [Check("file_contains", params)], (0.92 if quoted else 0.75) + _path_conf(raw), "all"


_CMD = r"(?P<cmd>`[^`]+`|\"[^\"]+\")"


def _safe_shlex(cmd: str) -> list[str] | None:
    try:
        argv = shlex.split(cmd, posix=True)
    except ValueError:
        return None
    return argv or None


@rule("command_passes", rf"(?:running\s+)?(?:the\s+)?(?:command|cmd|script|test command|build|tests?)?\s*{_CMD}\s+"
      r"(?P<verb>passes|succeeds|runs successfully|completes successfully|works|exits (?:with (?:code |status )?)?0|"
      r"returns 0|exits cleanly|fails|exits (?:with (?:code |status )?)?(?P<code>\d+)|returns (?P<code2>\d+))")
def _command(m: re.Match[str], o: _Opts):
    argv = _safe_shlex(unquote(m.group("cmd")))
    if not argv:
        return None
    verb = m.group("verb").lower()
    params: dict[str, Any] = {"argv": argv}
    code = m.group("code") or m.group("code2")
    if verb == "fails":
        params.update({"exit_code": 0, "exit_code_op": "ne"})
    elif code is not None:
        params["exit_code"] = int(code)
    return [Check("command", params)], 0.95, "all"


@rule("command_output", rf"(?:running\s+)?(?:the\s+)?(?:command\s+)?{_CMD}\s+(?:outputs|prints|returns|shows|writes|emits|displays)\s+(?P<text>.+)")
def _command_output(m: re.Match[str], o: _Opts):
    argv = _safe_shlex(unquote(m.group("cmd")))
    if not argv:
        return None
    text = m.group("text").strip()
    return [Check("command", {"argv": argv, "stdout_contains": unquote(text)})], 0.9 if text[:1] in "`\"'" else 0.75, "all"


@rule("tests_pass", r"(?:all\s+)?(?:of\s+)?(?:the\s+)?(?:unit\s+|python\s+)?tests\s+(?:pass|passes|are passing|succeed|succeeds|are green)")
def _tests_pass(m: re.Match[str], o: _Opts):
    return [Check("command", {"argv": ["${python}", "-m", "pytest", "-q"], "timeout": 600})], 0.6, "all"


@rule("port", r"(?:the\s+)?(?:server\s+|service\s+|app\s+)?(?:on\s+)?port\s+(?P<port>\d{1,5})(?:\s+on\s+(?P<host>[\w.:-]+))?\s+"
      r"(?:is\s+)?(?P<state>listening|open|accepting connections|in use|bound|up|closed|not listening|not open|free|down)")
def _port(m: re.Match[str], o: _Opts):
    state = m.group("state").lower()
    params: dict[str, Any] = {"port": int(m.group("port"))}
    if m.group("host"):
        params["host"] = m.group("host")
    if state in ("closed", "not listening", "not open", "free", "down"):
        params["listening"] = False
    return [Check("port_listening", params)], 0.95, "all"


@rule("port", r"(?:something|a server|a service|the server|the service|the app|[\w-]+)\s+is\s+(?:listening|running|serving)\s+on\s+"
      r"(?:port\s+)?(?:(?P<host>[\w.-]+):)?(?P<port>\d{1,5})")
def _port2(m: re.Match[str], o: _Opts):
    params: dict[str, Any] = {"port": int(m.group("port"))}
    if m.group("host"):
        params["host"] = m.group("host")
    return [Check("port_listening", params)], 0.88, "all"


@rule("http", r"(?:a\s+)?(?:GET\s+(?:request\s+(?:to\s+)?)?)?(?:the\s+)?(?:endpoint\s+|url\s+)?(?P<url>https?://\S+?)\s+"
      r"(?:returns|responds with|gives|answers with|returns status|returns http|responds)\s*(?:status\s+|http\s+)?(?P<status>\d{3})?"
      r"(?:\s+(?:and|with)\s+(?:the\s+|a\s+)?(?:body|response)\s+(?:that\s+)?(?:contains|containing|includes)\s+(?P<body>.+))?")
def _http(m: re.Match[str], o: _Opts):
    params: dict[str, Any] = {"url": m.group("url").rstrip(".,;")}
    if m.group("status"):
        params["status"] = int(m.group("status"))
    if m.group("body"):
        params["body_contains"] = unquote(m.group("body"))
    return [Check("http_get", params)], 0.93, "all"


@rule("http", r"(?:the\s+)?(?:endpoint\s+|url\s+|site\s+|service at\s+)?(?P<url>https?://\S+?)\s+is\s+(?P<state>up|healthy|reachable|available|ok|down|unreachable)")
def _http_up(m: re.Match[str], o: _Opts):
    state = m.group("state").lower()
    params: dict[str, Any] = {"url": m.group("url").rstrip(".,;")}
    if state in ("down", "unreachable"):
        return [Check("port_listening", {"port": _url_port(params["url"]), "host": _url_host(params["url"]),
                                         "listening": False})], 0.75, "all"
    return [Check("http_get", params)], 0.88, "all"


def _url_host(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    return parsed.hostname or "127.0.0.1"


def _url_port(url: str) -> int:
    parsed = urllib.parse.urlparse(url)
    if parsed.port is not None:
        return parsed.port
    return 443 if parsed.scheme == "https" else 80


@rule("sqlite_rows", r"(?:the\s+)?(?:table\s+(?P<t1>[\w.]+)|(?P<t2>[\w.]+)\s+table)(?:\s+in\s+(?P<db>" + PATH + r"))?\s+"
      r"(?:has|contains|holds|stores|now has)\s+" + CMP + r"\s+(?:rows?|records?|entries|items)")
def _sqlite_rows(m: re.Match[str], o: _Opts):
    table = m.group("t1") or m.group("t2")
    db = unquote(m.group("db")) if m.group("db") else o.db
    conf = 0.93
    if not db:
        db = "${db}"
        conf = 0.7
        o.warnings.append(f"no database named for table {table!r}: set vars.db or pass --db")
    query = 'SELECT COUNT(*) FROM "' + table.replace('"', '""') + '"'
    return [Check("sqlite_query", {"db": db, "query": query, "op": cmp_op(m.group("cmp")), "value": _num(m.group("num"))})], conf, "all"


@rule("process", r"(?:a\s+|the\s+)?process\s+(?:named\s+|called\s+)?(?P<name>" + _Q + r"|[\w.-]+)\s+is\s+(?P<state>running|not running|stopped|alive)")
def _process(m: re.Match[str], o: _Opts):
    running = m.group("state").lower() in ("running", "alive")
    return [Check("process_running", {"name": unquote(m.group("name")), "running": running})], 0.85, "all"


@rule("process", r"(?P<name>" + _Q + r"|[\w.-]+)\s+process\s+is\s+(?P<state>running|not running|stopped|alive)")
def _process2(m: re.Match[str], o: _Opts):
    return _process(m, o)


def _trace_param(o: _Opts) -> str:
    if o.trace:
        return o.trace
    o.warnings.append("trace clause without a trace file: set vars.trace or pass --trace")
    return "${trace}"


@rule("trace_tool", r"(?:the\s+)?(?:agent|run|assistant|model)\s+(?:called|used|invoked|ran)\s+(?:the\s+)?(?:tool\s+)?(?P<tool>"
      + _Q + r"|[\w.*-]+)(?:\s+tool)?(?:\s+(?:at least\s+)?(?P<n>\d+)\s+times?)?")
def _trace_tool(m: re.Match[str], o: _Opts):
    params: dict[str, Any] = {"trace": _trace_param(o), "tool": unquote(m.group("tool"))}
    if m.group("n"):
        params["min_count"] = int(m.group("n"))
    return [Check("trace_tool_called", params)], 0.9 if o.trace else 0.7, "all"


@rule("trace_status", r"(?:the\s+)?(?:agent\s+)?(?:run|agent|task)\s+(?:succeeded|completed successfully|finished successfully|"
      r"ended successfully|was successful|is successful|ended with (?:status\s+)?success)")
def _trace_status(m: re.Match[str], o: _Opts):
    return [Check("trace_status", {"trace": _trace_param(o), "status": "success"})], 0.9 if o.trace else 0.7, "all"


@rule("trace_no_errors", r"(?:there (?:were|are) )?no errors(?: (?:occurred|were raised|happened|in the run|during the run))?|"
      r"the (?:agent )?run (?:has|had) no errors|(?:the agent|it) (?:did not|didn't) (?:hit|raise|encounter) any errors")
def _trace_no_errors(m: re.Match[str], o: _Opts):
    return [Check("trace_no_errors", {"trace": _trace_param(o)})], 0.85 if o.trace else 0.65, "all"


# --------------------------------------------------------------------------------------
# clause splitting / compile
# --------------------------------------------------------------------------------------
_SUBJECT_START = (r"(?:the\s+|a\s+|an\s+)?(?:file|directory|folder|dir|command|cmd|script|port|table|database|config|"
                  r"configuration|process|service|server|endpoint|url|get\b|https?://|run\b|agent|column|tests?|all tests|"
                  r"no errors|`|\"|'|[\w~.-]*[/\\.][\w.-]*\w\s)")
_AND_SPLIT = re.compile(r",?\s+(?:and|also|plus)\s+(?=" + _SUBJECT_START + ")", re.I)
_ANY_AND = re.compile(r",?\s+and\s+(?=(?:[^\"`']|[\"`'][^\"`']*[\"`'])*$)", re.I)  # 'and' outside quotes
_OR_SPLIT = re.compile(r",?\s+or\s+(?=" + _SUBJECT_START + ")", re.I)


def _split_line_quote_aware(line: str) -> list[str]:
    """Split a line on sentence boundaries ('. ', '! ', '? ', ';') without splitting inside quotes/backticks."""
    out: list[str] = []
    quote: str | None = None
    start = 0
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == "\\" and quote != "`" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("`", '"'):
            quote = ch
            i += 1
            continue
        if ch == "'" and (i == 0 or not line[i - 1].isalnum()):
            # Avoid treating apostrophes inside contractions (doesn't, won't) as opening quotes.
            quote = ch
            i += 1
            continue
        if ch == ";":
            piece = line[start:i].strip()
            if piece:
                out.append(piece)
            i += 1
            while i < n and line[i].isspace():
                i += 1
            start = i
            continue
        if ch == "." and i > start and line[i - 1] not in (" ", "\t", "."):
            j = i + 1
            if j < n and line[j].isspace():
                while j < n and line[j].isspace():
                    j += 1
                if j < n and (line[j].isalpha() or line[j] in '`"\''):
                    piece = line[start:i].strip()
                    if piece:
                        out.append(piece)
                    start = j
                    i = j
                    continue
        if ch in ("!", "?") and i > start and line[i - 1].isalnum():
            j = i + 1
            while j < n and line[j] in ("!", "?"):
                j += 1
            if j < n and line[j].isspace():
                while j < n and line[j].isspace():
                    j += 1
                piece = line[start:i].strip()
                if piece:
                    out.append(piece)
                start = j
                i = j
                continue
        i += 1
    tail = line[start:].strip()
    if tail:
        out.append(tail)
    return out


def split_sentences(text: str) -> list[str]:
    parts: list[str] = []
    for line in re.split(r"[\r\n]+", text):
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line)
        parts.extend(_split_line_quote_aware(line))
    return parts


def parse_clause(text: str, opts: _Opts) -> ClauseParse | None:
    text = text.strip().rstrip(" .;!")
    norm = normalize_clause(text)
    for family, rx, fn in RULES:
        m = rx.match(norm)
        if m:
            out = fn(m, opts)
            if out is None:
                continue
            checks, conf, mode = out
            for c in checks:
                c.confidence = max(0.05, min(1.0, conf))
                c.clause = text
            return ClauseParse(text, norm, family, max(0.05, min(1.0, conf)), checks, mode)
    return None


def _parse_with_splits(sentence: str, opts: _Opts) -> tuple[list[tuple[ClauseParse, bool]], list[str]]:
    """Return ([(clause, is_or_group_member)], unparsed)."""
    and_parts = [p for p in _ANY_AND.split(sentence) if p.strip()]
    if len(and_parts) > 1:
        trial_opts = _Opts(db=opts.db, trace=opts.trace, warnings=[])
        parsed_parts = [parse_clause(p, trial_opts) for p in and_parts]
        if all(parsed_parts):
            opts.warnings.extend(trial_opts.warnings)
            return [(p, False) for p in parsed_parts if p], []
    whole = parse_clause(sentence, opts)
    if whole is not None:
        return [(whole, False)], []
    or_parts = _OR_SPLIT.split(sentence)
    if len(or_parts) > 1:
        trial_opts = _Opts(db=opts.db, trace=opts.trace, warnings=[])
        parsed = [parse_clause(re.sub(r"^either\s+", "", p, flags=re.I), trial_opts) for p in or_parts]
        if all(parsed):
            opts.warnings.extend(trial_opts.warnings)
            return [(p, True) for p in parsed if p], []
    out: list[tuple[ClauseParse, bool]] = []
    unparsed: list[str] = []
    for part in _AND_SPLIT.split(sentence):
        cp = parse_clause(part, opts)
        if cp is not None:
            out.append((cp, False))
        elif part.strip():
            unparsed.append(part.strip().rstrip(" .;,!"))
    return out, unparsed


def compile_objective(text: str, *, title: str | None = None, db: str | None = None, trace: str | None = None,
                      root: str | Path | None = None, use_judge: bool = False) -> CompileResult:
    """Compile a natural-language objective into an :class:`Objective` with per-clause confidence."""
    opts = _Opts(db=db, trace=trace, warnings=[])
    clauses: list[ClauseParse] = []
    unparsed: list[str] = []
    nodes: list[Node] = []
    for sentence in split_sentences(text):
        parsed, rest = _parse_with_splits(sentence, opts)
        group_members: list[Node] = []
        for cp, is_or in parsed:
            clauses.append(cp)
            node: Node = cp.checks[0] if len(cp.checks) == 1 else Group("all", list(cp.checks))
            (group_members if is_or else nodes).append(node)
        if group_members:
            nodes.append(Group("any", group_members))
        for u in rest:
            if use_judge:
                chk = Check("judge", {"clause": u}, confidence=0.5, clause=u)
                cp = ClauseParse(u, normalize_clause(u), "judge", 0.5, [chk])
                clauses.append(cp)
                nodes.append(chk)
            else:
                unparsed.append(u)
    counter: dict[str, int] = {}
    for c in (c for cp in clauses for c in cp.checks):
        counter[c.type] = counter.get(c.type, 0) + 1
        c.id = f"{c.type}-{counter[c.type]}"
    if not nodes:
        root_node: Node = Group("all", [Check("judge", {"clause": text.strip() or "(empty objective)"}, id="judge-0",
                                              confidence=0.1)])
        opts.warnings.append("no clause could be compiled; the objective can only be judged")
    else:
        root_node = nodes[0] if len(nodes) == 1 and isinstance(nodes[0], Group) and nodes[0].mode == "all" else Group("all", nodes)
    vars_: dict[str, Any] = {}
    if db:
        vars_["db"] = db
    if trace:
        vars_["trace"] = trace
    if not title:
        flat = " ".join(text.split())
        title = flat if len(flat) <= 100 else flat[:99].rstrip() + "…"
    obj = Objective(objective=title, checks=root_node,
                    root=Path(root).resolve() if root else Path.cwd(), vars=vars_)
    return CompileResult(obj, clauses, unparsed, sorted(set(opts.warnings)))


# --------------------------------------------------------------------------------------
# judges
# --------------------------------------------------------------------------------------
class StubJudge:
    """Deterministic offline judge: regex → (passed, confidence) table, first match wins."""

    def __init__(self, answers: dict[str, tuple[bool | None, float]] | None = None,
                 default: tuple[bool | None, float] = (None, 0.0)) -> None:
        self.answers = [(re.compile(k, re.I), v) for k, v in (answers or {}).items()]
        self.default = default
        self.calls: list[str] = []

    def judge(self, clause: str, context: dict[str, Any]) -> JudgeVerdict:
        self.calls.append(clause)
        for rx, (passed, conf) in self.answers:
            if rx.search(clause):
                return JudgeVerdict(passed, conf, f"stub rule /{rx.pattern}/")
        passed, conf = self.default
        return JudgeVerdict(passed, conf, "stub default")


class CallableJudge:
    """Adapter turning ``fn(clause, context) -> (passed, confidence, rationale)`` into a Judge."""

    def __init__(self, fn: Callable[[str, dict[str, Any]], tuple[bool | None, float, str]]) -> None:
        self.fn = fn

    def judge(self, clause: str, context: dict[str, Any]) -> JudgeVerdict:
        passed, conf, why = self.fn(clause, context)
        return JudgeVerdict(passed, conf, why)
