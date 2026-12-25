"""Placeholder detection, parameter naming, type inference, coercion and substitution.

Supported placeholder syntaxes:

* ``<HOST>`` / ``<db-name>``           (angle)
* ``{{name}}`` / ``{{ name | default('x') }}``   (mustache)
* ``${VAR}`` / ``${VAR:-default}``     (dollar_brace)
* ``$VAR``                             (dollar)
* ``[your-token]`` / ``[YOUR_TOKEN]``  (bracket)
* ``{param}`` / ``:param``             (path; API paths only)
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

HTML_TAGS = {
    "a", "b", "i", "u", "p", "br", "hr", "em", "strong", "code", "pre", "div", "span", "img", "ul",
    "ol", "li", "table", "tr", "td", "th", "thead", "tbody", "sup", "sub", "kbd", "details",
    "summary", "small", "big", "center", "font", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6",
    "html", "head", "body", "script", "style", "link", "meta", "title", "section", "article",
    "nav", "header", "footer", "main", "figure", "figcaption", "video", "audio", "source", "iframe",
    "input", "button", "form", "label", "select", "option", "textarea", "svg", "path", "stdin",
    "stdout", "stderr", "module", "string", "lambda", "listcomp", "genexpr", "none", "class",
}

# Environment variables that are runtime context, never procedure parameters.
WELL_KNOWN_ENV = {
    "HOME", "PATH", "PWD", "OLDPWD", "USER", "USERNAME", "LOGNAME", "SHELL", "TERM", "LANG",
    "LC_ALL", "TMPDIR", "TEMP", "TMP", "HOSTNAME", "UID", "EUID", "PPID", "RANDOM", "SECONDS",
    "LINENO", "IFS", "PS1", "PS2", "EDITOR", "VISUAL", "PAGER", "DISPLAY", "SHLVL", "OSTYPE",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "SYSTEMROOT", "WINDIR", "COMSPEC",
    "PATHEXT", "PYTHONPATH", "VIRTUAL_ENV", "CI", "GITHUB_ACTIONS", "XDG_CONFIG_HOME",
    "XDG_DATA_HOME", "XDG_CACHE_HOME", "PIPESTATUS", "BASH_SOURCE", "FUNCNAME", "REPLY", "OPTARG",
    "OPTIND",
}

ANGLE_RE = re.compile(r"(?<![\w<\\])<([A-Za-z][A-Za-z0-9_.-]*)>(?!>)")
MUSTACHE_RE = re.compile(
    r"\{\{\s*([A-Za-z_][\w.-]*)\s*(?:\|\s*default\(\s*['\"]?(.*?)['\"]?\s*\))?\s*\}\}"
)
DOLLAR_BRACE_RE = re.compile(r"(?<!\\)\$\{([A-Za-z_][A-Za-z0-9_]*)(?::?[-=]([^}]*))?\}")
DOLLAR_RE = re.compile(r"(?<![\\$])\$([A-Za-z_][A-Za-z0-9_]*)(?![\w({])")
BRACKET_RE = re.compile(r"\[((?:your|YOUR)[-_ ][A-Za-z0-9 _-]+)\]")
PATH_BRACE_RE = re.compile(r"\{([A-Za-z_][\w-]*)\}")
PATH_COLON_RE = re.compile(r"(?<=/):([A-Za-z_][\w-]*)")


@dataclass(frozen=True)
class Placeholder:
    raw: str
    name: str
    style: str
    default: str | None
    start: int
    end: int


def canonical_name(raw: str) -> str:
    """Normalise a placeholder name to ``lower_snake_case``."""
    name = raw.strip().strip("<>{}[]$ ").strip()
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name) if not name.isupper() else name
    name = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").lower()
    if name.startswith("your_") and len(name) > 5:
        name = name[5:]
    if not name:
        name = "value"
    if name[0].isdigit():
        name = "p_" + name
    return name


def find_placeholders(text: str, styles: Iterable[str] = ("angle", "mustache", "dollar_brace", "dollar", "bracket"),
                      ignore: Callable[[str], bool] | None = None) -> list[Placeholder]:
    """Find placeholders in ``text``; overlapping matches are resolved by position."""
    found: list[Placeholder] = []
    styles = tuple(styles)
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e in taken)

    def add(p: Placeholder) -> None:
        if ignore and ignore(p.name):
            return
        if free(p.start, p.end):
            found.append(p)
            taken.append((p.start, p.end))

    if "mustache" in styles:
        for m in MUSTACHE_RE.finditer(text):
            add(Placeholder(m.group(0), canonical_name(m.group(1)), "mustache", m.group(2), m.start(), m.end()))
    if "dollar_brace" in styles:
        for m in DOLLAR_BRACE_RE.finditer(text):
            if m.group(1) in WELL_KNOWN_ENV:
                continue
            add(Placeholder(m.group(0), canonical_name(m.group(1)), "dollar_brace", m.group(2), m.start(), m.end()))
    if "angle" in styles:
        for m in ANGLE_RE.finditer(text):
            inner = m.group(1)
            if (inner.lower() in HTML_TAGS and inner == inner.lower()) or inner.startswith(("http", "mailto")):
                continue
            add(Placeholder(m.group(0), canonical_name(inner), "angle", None, m.start(), m.end()))
    if "bracket" in styles:
        for m in BRACKET_RE.finditer(text):
            add(Placeholder(m.group(0), canonical_name(m.group(1)), "bracket", None, m.start(), m.end()))
    if "dollar" in styles:
        for m in DOLLAR_RE.finditer(text):
            if m.group(1) in WELL_KNOWN_ENV:
                continue
            add(Placeholder(m.group(0), canonical_name(m.group(1)), "dollar", None, m.start(), m.end()))
    if "path" in styles:
        for m in PATH_BRACE_RE.finditer(text):
            add(Placeholder(m.group(0), canonical_name(m.group(1)), "path", None, m.start(), m.end()))
        for m in PATH_COLON_RE.finditer(text):
            add(Placeholder(m.group(0), canonical_name(m.group(1)), "path", None, m.start(), m.end()))
    found.sort(key=lambda p: p.start)
    return found


def substitute(text: str, values: dict[str, Any], styles: Iterable[str] = ("angle", "mustache", "dollar_brace", "dollar", "bracket"),
               quote: Callable[[str], str] | None = None, only: set[str] | None = None) -> tuple[str, list[str]]:
    """Replace placeholders with values. Returns (rendered, unbound names).

    ``$VAR`` placeholders without a value are left untouched and are *not* reported as
    unbound unless their name is in ``only`` (declared parameters).
    """
    out: list[str] = []
    unbound: list[str] = []
    pos = 0
    for p in find_placeholders(text, styles):
        if only is not None and p.name not in only:
            continue
        out.append(text[pos:p.start])
        if p.name in values and values[p.name] is not None:
            v = format_value(values[p.name])
            out.append(quote(v) if quote else v)
        elif p.default is not None:
            out.append(quote(p.default) if quote else p.default)
        else:
            out.append(p.raw)
            if p.style != "dollar" or (only is not None and p.name in only):
                if p.name not in unbound:
                    unbound.append(p.name)
        pos = p.end
    out.append(text[pos:])
    return "".join(out), unbound


def format_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


# ---------------------------------------------------------------------------------------
# Type inference
# ---------------------------------------------------------------------------------------

_BOOL_PREFIX = ("is_", "has_", "use_", "enable", "disable", "allow_", "skip_", "no_", "with_", "should_")
_BOOL_WORDS = {"verbose", "debug", "force", "dry_run", "dryrun", "quiet", "insecure", "recursive", "flag",
               "enabled", "disabled", "confirm", "yes", "overwrite", "sync", "async", "wait", "follow", "all"}
_INT_WORDS = {"port", "count", "num", "number", "timeout", "retries", "retry", "size", "limit", "workers",
              "threads", "replicas", "n", "seconds", "secs", "ms", "millis", "days", "hours", "minutes",
              "depth", "pid", "uid", "gid", "offset", "page", "per_page", "attempts", "concurrency",
              "batch", "max", "min", "length", "width", "height", "year", "age", "jobs", "interval", "ttl"}
_NUM_WORDS = {"ratio", "rate", "fraction", "percent", "percentage", "threshold", "factor", "weight",
              "temperature", "score", "probability", "price", "amount", "latitude", "longitude"}
_PATH_WORDS = {"path", "file", "dir", "directory", "folder", "filename", "cwd", "dest", "destination",
               "dirname", "filepath", "workdir", "output", "out", "logfile", "config", "cert", "keyfile"}
_URL_WORDS = {"url", "uri", "endpoint", "href", "link", "webhook", "callback"}
_EMAIL_WORDS = {"email", "mail"}
_HOST_WORDS = {"host", "hostname", "server", "domain", "fqdn"}
_SECRET_WORDS = {"token", "password", "passwd", "pwd_secret", "secret", "apikey", "api_key", "credential",
                 "credentials", "private_key", "passphrase", "auth"}

TYPE_ALIASES = {
    "int": "integer", "integer": "integer", "long": "integer", "number": "number", "float": "number",
    "double": "number", "decimal": "number", "bool": "boolean", "boolean": "boolean", "flag": "boolean",
    "string": "string", "str": "string", "text": "string", "path": "path", "file": "path",
    "directory": "path", "dir": "path", "url": "url", "uri": "url", "email": "email",
    "array": "array", "list": "array", "object": "object", "json": "object", "dict": "object",
    "enum": "string", "choice": "string", "date": "string", "datetime": "string", "uuid": "string",
    "host": "string", "hostname": "string", "secret": "string",
}


def infer_type(name: str, default: Any = None, declared: str | None = None) -> tuple[str, str | None]:
    """Return (json_schema_type, format) for a parameter."""
    if declared:
        d = declared.strip().strip("`").lower()
        d = re.sub(r"[\[\]()<>]", " ", d).split()[0] if d.strip() else ""
        alias = TYPE_ALIASES.get(d)
        if alias == "path":
            return "string", "path"
        if alias == "url":
            return "string", "uri"
        if alias == "email":
            return "string", "email"
        if alias == "string" and d in ("date", "datetime", "uuid", "host", "hostname"):
            return "string", {"date": "date", "datetime": "date-time", "uuid": "uuid"}.get(d, "hostname")
        if alias:
            return alias, None
    if default is not None and default != "":
        sd = str(default).strip()
        if isinstance(default, bool) or sd.lower() in ("true", "false", "yes", "no", "on", "off"):
            return "boolean", None
        if re.fullmatch(r"-?\d+", sd):
            return "integer", None
        if re.fullmatch(r"-?\d+\.\d*|-?\.\d+", sd):
            return "number", None
        if re.match(r"^https?://", sd):
            return "string", "uri"
        if re.fullmatch(r"[^@\s]+@[^@\s]+\.\w+", sd):
            return "string", "email"
    n = name.lower()
    toks = [t for t in n.split("_") if t]
    last = toks[-1] if toks else n
    if n in _BOOL_WORDS or n.startswith(_BOOL_PREFIX):
        return "boolean", None
    if last in _URL_WORDS or n in _URL_WORDS or n.endswith("url"):
        return "string", "uri"
    if last in _EMAIL_WORDS or n.endswith("email"):
        return "string", "email"
    if last in _NUM_WORDS:
        return "number", None
    if last in _INT_WORDS or (toks and toks[0] in ("max", "min", "num") and len(toks) > 1) or n.endswith("_count"):
        return "integer", None
    if last in _PATH_WORDS or n.endswith(("_path", "_dir", "_file")):
        return "string", "path"
    if last in _HOST_WORDS:
        return "string", "hostname"
    return "string", None


def is_secret(name: str) -> bool:
    n = name.lower()
    toks = set(n.split("_"))
    if toks & {"token", "password", "passwd", "secret", "apikey", "credential", "credentials", "passphrase"}:
        return True
    return "api_key" in n or n.endswith("_key") and "public" not in n or n == "key"


class BindingError(ValueError):
    pass


def coerce(value: Any, type_: str, name: str = "value", enum: list[Any] | None = None) -> Any:
    """Coerce a (string) value to a JSON-schema type, raising :class:`BindingError`."""
    if value is None:
        return None
    try:
        if type_ == "integer":
            if isinstance(value, bool):
                raise ValueError
            if isinstance(value, int):
                out: Any = value
            else:
                out = int(str(value).strip(), 0) if str(value).strip().lower().startswith("0x") else int(str(value).strip())
        elif type_ == "number":
            if isinstance(value, bool):
                raise ValueError
            out = value if isinstance(value, (int, float)) else float(str(value).strip())
            if not math.isfinite(out):
                raise ValueError
        elif type_ == "boolean":
            if isinstance(value, bool):
                out = value
            else:
                s = str(value).strip().lower()
                if s in ("1", "true", "yes", "y", "on"):
                    out = True
                elif s in ("0", "false", "no", "n", "off"):
                    out = False
                else:
                    raise ValueError
        elif type_ == "array":
            if isinstance(value, (list, tuple)):
                out = list(value)
            else:
                out = [v.strip() for v in str(value).split(",") if v.strip()]
        elif type_ == "object":
            if isinstance(value, dict):
                out = dict(value)
            else:
                parsed = json.loads(str(value))
                if not isinstance(parsed, dict):
                    raise ValueError
                out = parsed
        else:
            out = value if isinstance(value, str) else format_value(value)
    except (ValueError, TypeError):
        raise BindingError(f"parameter {name!r}: cannot convert {value!r} to {type_}") from None
    if enum and out not in enum and str(out) not in [str(e) for e in enum]:
        raise BindingError(f"parameter {name!r}: {out!r} is not one of {enum}")
    return out


def parse_assignments(items: Iterable[str]) -> dict[str, str]:
    """Parse ``key=value`` strings (CLI ``--param``)."""
    out: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise BindingError(f"expected key=value, got {item!r}")
        k, v = item.split("=", 1)
        out[canonical_name(k)] = v
    return out
