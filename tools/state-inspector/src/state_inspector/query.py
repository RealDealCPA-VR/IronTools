"""Query engine: high-level questions over a snapshot (or live state) and a tiny path language.

Path language
-------------
``processes[name~"^python"].pid`` — segments separated by ``.``; each segment is a field name
or a bracket expression:

* ``[3]`` index, ``[-1]`` from the end, ``[*]`` all elements / values
* ``[field=value]`` ``[field!=value]`` ``[field~regex]`` ``[field>n]`` ``[field>=n]``
  ``[field<n]`` ``[field<=n]`` filters (field may be dotted: ``[last_commit.author=bob]``)
* ``[field]`` keeps elements where *field* is truthy
* values: ``"quoted"``, ``'quoted'``, numbers, ``true``/``false``/``null`` or bare words

Applying a field name to a list maps over its elements (results are flattened). A leading
collector name is shorthand for ``collectors.<name>.data``. A trailing ``#count`` returns the
number of matches, ``#first`` the first match, ``#unique`` de-duplicated matches.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .collectors import COLLECTORS, CollectContext, collect, inspect_sqlite
from .parsers.manifests import normalize_name
from .parsers.versions import satisfies
from .snapshot import collector_data


class QueryError(ValueError):
    pass


# --------------------------------------------------------------------------- path language

_IDENT = re.compile(r"[A-Za-z_][\w\-]*")
_FILTER = re.compile(r"^\s*(?P<field>[A-Za-z_][\w\-.]*)\s*(?P<op>==|!=|>=|<=|=|~|>|<)\s*(?P<value>.+?)\s*$")


def _tokenize(expr: str) -> tuple[list[tuple[str, str]], str | None]:
    expr = expr.strip()
    if not expr:
        raise QueryError("empty query expression")
    modifier = None
    m = re.search(r"#(count|first|unique)\s*$", expr)
    if m:
        modifier = m.group(1)
        expr = expr[: m.start()].rstrip()
    if not expr:
        raise QueryError("empty query expression")
    tokens: list[tuple[str, str]] = []
    i = 0
    while i < len(expr):
        c = expr[i]
        if c == ".":
            i += 1
            continue
        if c == "[":
            depth_quote: str | None = None
            j = i + 1
            while j < len(expr):
                ch = expr[j]
                if depth_quote:
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == depth_quote:
                        depth_quote = None
                elif ch in "\"'":
                    depth_quote = ch
                elif ch == "]":
                    break
                j += 1
            if j >= len(expr):
                raise QueryError(f"unclosed '[' in {expr!r}")
            tokens.append(("bracket", expr[i + 1 : j]))
            i = j + 1
            continue
        m2 = _IDENT.match(expr, i)
        if not m2:
            raise QueryError(f"unexpected {c!r} at position {i} in {expr!r}")
        tokens.append(("field", m2.group(0)))
        i = m2.end()
    return tokens, modifier


def _parse_value(text: str) -> Any:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1].replace("\\" + text[0], text[0])
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none"):
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _get_dotted(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _match(item: Any, field: str, op: str, value: Any, compiled_rx: re.Pattern[str] | None = None) -> bool:
    actual = _get_dotted(item, field)
    if op == "~":
        if actual is None:
            return False
        if compiled_rx is None:
            try:
                compiled_rx = re.compile(str(value), re.IGNORECASE)
            except re.error as exc:
                raise QueryError(f"invalid regex {value!r}: {exc}") from exc
        return compiled_rx.search(str(actual)) is not None
    if op in ("=", "==", "!="):
        if isinstance(actual, bool) or isinstance(value, bool):
            eq = isinstance(actual, bool) and isinstance(value, bool) and actual == value
        elif isinstance(actual, str) and not isinstance(value, str):
            eq = actual == str(value)
        elif isinstance(actual, (int, float)) and isinstance(value, str):
            eq = str(actual) == value
        else:
            eq = actual == value
        if isinstance(actual, str) and isinstance(value, str) and not eq:
            eq = actual.lower() == value.lower()
        return eq if op in ("=", "==") else not eq
    if isinstance(actual, bool) or isinstance(value, bool):
        return False
    try:
        a = float(actual)  # type: ignore[arg-type]
        v = float(value)
    except (TypeError, ValueError):
        return False
    return {">": a > v, ">=": a >= v, "<": a < v, "<=": a <= v}[op]


def query_path(doc: Any, expr: str) -> Any:
    """Evaluate a path expression against a snapshot (or any JSON value)."""
    tokens, modifier = _tokenize(expr)
    if (
        tokens
        and tokens[0][0] == "field"
        and isinstance(doc, dict)
        and "collectors" in doc
        and tokens[0][1] in COLLECTORS
    ):
        tokens = [("field", "collectors"), tokens[0], ("field", "data"), *tokens[1:]]
    nodes: list[Any] = [doc]
    collection = False  # True when `nodes` itself is the logical list (after a filter or [*])
    for kind, text in tokens:
        nxt: list[Any] = []
        was_collection = collection
        collection = kind == "bracket" and not re.fullmatch(r"-?\d+", text.strip())
        if kind == "field":
            for n in nodes:
                if isinstance(n, dict):
                    if text in n:
                        nxt.append(n[text])
                elif isinstance(n, list):
                    for el in n:
                        if isinstance(el, dict) and text in el:
                            nxt.append(el[text])
        else:
            body = text.strip()
            if body == "*":
                for n in nodes:
                    if isinstance(n, list):
                        nxt.extend(n)
                    elif isinstance(n, dict):
                        nxt.extend(n.values())
            elif re.fullmatch(r"-?\d+", body):
                idx = int(body)
                if was_collection:
                    # index into the current selection (result of a filter / wildcard)
                    if -len(nodes) <= idx < len(nodes):
                        nxt.append(nodes[idx])
                else:
                    for n in nodes:
                        if isinstance(n, list) and -len(n) <= idx < len(n):
                            nxt.append(n[idx])
            else:
                fm = _FILTER.match(body)
                if fm:
                    f_field = fm.group("field")
                    f_op = fm.group("op")
                    f_val = _parse_value(fm.group("value"))
                    compiled_rx = None
                    if f_op == "~":
                        try:
                            compiled_rx = re.compile(str(f_val), re.IGNORECASE)
                        except re.error as exc:
                            raise QueryError(f"invalid regex {f_val!r}: {exc}") from exc
                    for n in nodes:
                        items = n if isinstance(n, list) else [n]
                        for el in items:
                            if _match(el, f_field, f_op, f_val, compiled_rx):
                                nxt.append(el)
                elif re.fullmatch(r"[A-Za-z_][\w\-.]*", body):
                    for n in nodes:
                        items = n if isinstance(n, list) else [n]
                        for el in items:
                            if _get_dotted(el, body):
                                nxt.append(el)
                else:
                    raise QueryError(f"bad bracket expression [{body}]")
        nodes = nxt
    # flatten a single list result produced by a plain path ("processes" -> the list itself)
    result: Any = nodes
    if len(nodes) == 1 and isinstance(nodes[0], list) and tokens and tokens[-1][0] == "field":
        result = nodes[0]
    if modifier == "count":
        return len(result) if isinstance(result, list) else int(result is not None)
    if modifier == "first":
        return result[0] if isinstance(result, list) and result else (None if isinstance(result, list) else result)
    if modifier == "unique":
        out: list[Any] = []
        for r in result if isinstance(result, list) else [result]:
            if r not in out:
                out.append(r)
        return out
    return result


# --------------------------------------------------------------------------- Inspector


class Inspector:
    """Answer high-level questions from a snapshot, collecting live data when needed."""

    def __init__(
        self,
        snapshot: dict[str, Any] | None = None,
        root: str | Path = ".",
        ctx: CollectContext | None = None,
        live: bool = True,
        **options: Any,
    ) -> None:
        self.snapshot = snapshot
        self.ctx = ctx or CollectContext(root=Path(root).resolve(), options=dict(options))
        if ctx is not None and options:
            self.ctx.options.update(options)
        self.live = live
        self._cache: dict[str, Any] = {}
        self.errors: dict[str, str] = {}

    def data(self, name: str) -> Any:
        if name in self._cache:
            return self._cache[name]
        val = None
        if self.snapshot is not None:
            val = collector_data(self.snapshot, name)
            if val is None and name in (self.snapshot.get("collectors") or {}):
                err = self.snapshot["collectors"][name].get("error")
                if err:
                    self.errors[name] = err
        if val is None and self.live:
            res = collect(name, self.ctx)
            if res.ok:
                val = res.data
            else:
                self.errors[name] = res.error or "failed"
        self._cache[name] = val
        return val

    # ------------------------------------------------------------------ network
    def listening_ports(self, protocol: str | None = None) -> list[dict[str, Any]]:
        items = self.data("network") or []
        if protocol:
            items = [i for i in items if i.get("protocol", "").startswith(protocol.lower())]
        return items

    def port_owner(self, port: int, protocol: str | None = None) -> dict[str, Any]:
        """Which process owns *port*? Returns listeners enriched with process details."""
        port = int(port)
        listeners = [x for x in self.listening_ports(protocol) if x.get("port") == port]
        procs = {p["pid"]: p for p in (self.data("processes") or [])} if listeners else {}
        owners = []
        for lst in listeners:
            entry = dict(lst)
            p = procs.get(lst.get("pid"))
            if p:
                entry["process"] = entry.get("process") or p.get("name")
                entry["cmdline"] = p.get("cmdline")
                entry["user"] = p.get("user")
            owners.append(entry)
        return {"port": port, "in_use": bool(owners), "owners": owners}

    # ------------------------------------------------------------------ processes
    def find_processes(self, pattern: str, field: str = "any") -> list[dict[str, Any]]:
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise QueryError(f"invalid regex {pattern!r}: {exc}") from exc
        out = []
        for p in self.data("processes") or []:
            name, cmd = p.get("name") or "", p.get("cmdline") or ""
            if field == "name" and rx.search(name):
                out.append(p)
            elif field == "cmdline" and rx.search(cmd):
                out.append(p)
            elif field == "any" and (rx.search(name) or rx.search(cmd)):
                out.append(p)
        return out

    def process_alive(self, pid: int | None = None, name: str | None = None) -> dict[str, Any]:
        if pid is None and not name:
            raise QueryError("process_alive needs pid or name")
        if pid is not None:
            if self.snapshot is None and "processes" not in self._cache:
                alive = pid_exists(int(pid), use_psutil=self.ctx.use_psutil)
                return {"pid": int(pid), "name": None, "alive": alive, "count": int(alive), "matches": []}
            matches = [p for p in self.data("processes") or [] if p.get("pid") == int(pid)]
        else:
            matches = self.find_processes(name or "", field="name")
        return {"pid": pid, "name": name, "alive": bool(matches), "count": len(matches), "matches": matches[:20]}

    # ------------------------------------------------------------------ services
    def service_status(self, name: str) -> dict[str, Any]:
        services = self.data("services") or []
        low = name.lower()
        exact = [s for s in services if s.get("name", "").lower() == low or (s.get("display_name") or "").lower() == low]
        matches = exact
        if not matches:
            try:
                rx = re.compile(name, re.IGNORECASE)
                matches = [s for s in services if rx.search(s.get("name", "")) or rx.search(s.get("display_name") or "")]
            except re.error:
                matches = [s for s in services if low in s.get("name", "").lower()]
        running = any(s.get("status") == "running" for s in matches)
        return {"query": name, "found": bool(matches), "running": running, "exact": bool(exact), "matches": matches[:20]}

    def is_service_running(self, name: str) -> bool:
        return self.service_status(name)["running"]

    # ------------------------------------------------------------------ packages
    def package_info(self, name: str, ecosystem: str | None = None) -> dict[str, Any]:
        deps = self.data("dependencies") or {}
        key = normalize_name(name)
        installed = [
            p for p in deps.get("installed", [])
            if normalize_name(p.get("name", "")) == key and (ecosystem is None or p.get("ecosystem") == ecosystem)
        ]
        declared = [
            d for d in deps.get("declared", [])
            if normalize_name(d.get("name", "")) == key and (ecosystem is None or d.get("ecosystem") == ecosystem)
        ]
        if not installed and (ecosystem in (None, "python")) and self.live and self.snapshot is None:
            installed = _live_python_lookup(name)
        issues = [
            i for i in deps.get("issues", [])
            if normalize_name(i.get("name", "")) == key and (ecosystem is None or i.get("ecosystem") == ecosystem)
        ]
        version = installed[0]["version"] if installed else None
        satisfied = None
        if version and declared:
            results = [satisfies(version, d.get("spec") or "", d.get("ecosystem", "python")) for d in declared
                       if not (d.get("spec") or "").startswith("@")]
            satisfied = all(r is not False for r in results)
        return {
            "name": name,
            "installed": bool(installed),
            "version": version,
            "locations": [p.get("location") for p in installed],
            "declared": declared,
            "satisfied": satisfied,
            "issues": issues,
        }

    def dependency_issues(self, severity: str | None = None) -> list[dict[str, Any]]:
        deps = self.data("dependencies") or {}
        issues = deps.get("issues", [])
        if severity:
            issues = [i for i in issues if i.get("severity") == severity]
        return issues

    # ------------------------------------------------------------------ misc
    def runtime_version(self, name: str) -> dict[str, Any]:
        for r in self.data("runtimes") or []:
            if r.get("name", "").lower() == name.lower():
                return r
        return {"name": name, "found": False}

    def env_var(self, name: str) -> dict[str, Any]:
        env = self.data("environment") or {}
        plat = str(self.snapshot.get("platform") or "") if self.snapshot is not None else self.ctx.platform
        ci = plat.startswith("win")
        for v in env.get("variables", []):
            if v.get("name") == name or (ci and v.get("name", "").upper() == name.upper()):
                return {"name": v["name"], "set": True, "value": v.get("value"), "masked": v.get("masked", False)}
        return {"name": name, "set": False, "value": None, "masked": False}

    def git_status(self) -> dict[str, Any]:
        return self.data("git") or {"is_repo": False}

    def sqlite_schema(self, path: str) -> dict[str, Any]:
        from .models import to_jsonable

        if self.snapshot is not None:
            dbs = (collector_data(self.snapshot, "databases") or {}).get("sqlite", [])
            for d in dbs:
                if d.get("path") == path:
                    return d
                try:
                    if Path(d["path"]).resolve() == Path(path).resolve():
                        return d
                except OSError:
                    continue
        return to_jsonable(inspect_sqlite(path))

    def query(self, expr: str) -> Any:
        doc = self.snapshot if self.snapshot is not None else self._live_doc_for(expr)
        return query_path(doc, expr)

    def _live_doc_for(self, expr: str) -> dict[str, Any]:
        tokens, _ = _tokenize(expr)
        names = []
        if tokens and tokens[0][0] == "field":
            first = tokens[0][1]
            if first in COLLECTORS:
                names = [first]
            elif first == "collectors" and len(tokens) > 1 and tokens[1][1] in COLLECTORS:
                names = [tokens[1][1]]
        if not names:
            names = list(COLLECTORS)
        cols = {}
        for n in names:
            d = self.data(n)
            cols[n] = {"ok": d is not None, "data": d, "error": self.errors.get(n)}
        return {"collectors": cols}


def _live_python_lookup(name: str) -> list[dict[str, Any]]:
    import importlib.metadata as md

    try:
        dist = md.distribution(name)
    except md.PackageNotFoundError:
        return []
    return [{"name": dist.metadata.get("Name") or name, "version": dist.version, "ecosystem": "python",
             "location": str(getattr(dist, "_path", "") or "") or None}]


def pid_exists(pid: int, use_psutil: bool = True) -> bool:
    """Cross-platform check whether a PID is alive."""
    if isinstance(pid, bool) or pid <= 0:
        return False
    if use_psutil:
        try:
            import psutil  # type: ignore[import-not-found]

            return bool(psutil.pid_exists(pid))
        except ImportError:
            pass
        except OverflowError:
            return False
    if os.name == "nt":
        if pid > 0xFFFFFFFF:
            return False
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED -> process exists
        code = ctypes.c_ulong()
        try:
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        finally:
            kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    return True
