"""Health checks: port responds, HTTP ok, file fresh, process alive, service running, command ok.

A check is a dict with a ``type`` and type-specific fields::

    {"type": "port", "port": 8080, "host": "127.0.0.1", "timeout": 2}
    {"type": "http", "url": "http://127.0.0.1:8080/health", "status": 200, "contains": "ok"}
    {"type": "file", "path": "logs/app.log", "max_age": 60, "min_size": 1, "contains": "ready"}
    {"type": "process", "name": "^python", "min_count": 1}     # or {"pid": 1234}
    {"type": "service", "name": "sshd"}
    {"type": "command", "argv": ["git", "--version"], "exit_code": 0, "contains": "git"}
"""

from __future__ import annotations

import http.client
import json
import math
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .query import Inspector, QueryError
from .runner import run_command

CHECK_TYPES = ("port", "http", "file", "process", "service", "command")


class HealthCheckError(ValueError):
    pass


def check_port(port: int, host: str = "127.0.0.1", timeout: float = 2.0) -> tuple[bool, str]:
    try:
        if isinstance(port, bool):
            return False, f"invalid port: {port!r}"
        p = int(port)
    except (TypeError, ValueError):
        return False, f"invalid port: {port!r}"
    if not 0 <= p <= 65535:
        return False, f"invalid port {p}: must be 0..65535"
    try:
        with socket.create_connection((host, p), timeout=timeout):
            return True, f"{host}:{p} accepts connections"
    except OSError as exc:
        return False, f"{host}:{p} refused: {exc.__class__.__name__}: {exc}"


def check_http(url: str, status: int | None = 200, contains: str | None = None, timeout: float = 5.0, method: str = "GET") -> tuple[bool, str]:
    if not url.lower().startswith(("http://", "https://")):
        return False, f"unsupported URL scheme: {url}"
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "irontools-state-inspector"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - scheme checked above
            code = resp.status
            body = resp.read(1_000_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            body = exc.read(1_000_000).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            body = ""
        finally:
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        return False, f"request failed: {exc}"
    if status is not None and code != int(status):
        return False, f"HTTP {code} (expected {status})"
    if contains is not None and contains not in body:
        return False, f"HTTP {code} but body lacks {contains!r}"
    return True, f"HTTP {code}"


def _finite_nonneg(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise HealthCheckError(f"invalid {name} {value!r}")
    v = float(value)
    if not math.isfinite(v) or v < 0:
        raise HealthCheckError(f"{name} must be a non-negative finite number, got {value!r}")
    return v


def _finite_pos(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise HealthCheckError(f"invalid {name} {value!r}")
    v = float(value)
    if not math.isfinite(v) or v <= 0:
        raise HealthCheckError(f"{name} must be a positive finite number, got {value!r}")
    return v


def check_file(path: str, max_age: float | None = None, min_size: int | None = None, contains: str | None = None, now: float | None = None) -> tuple[bool, str]:
    p = Path(path)
    if not p.exists():
        return False, f"{path} does not exist"
    if p.is_dir():
        return False, f"{path} is a directory"
    try:
        st = p.stat()
    except OSError as exc:
        return False, f"cannot stat {path}: {exc}"
    age = (now if now is not None else time.time()) - st.st_mtime
    if max_age is not None:
        max_age_f = _finite_nonneg(max_age, "max_age")
        if age > max_age_f:
            return False, f"{path} is stale: modified {age:.0f}s ago (max {max_age_f}s)"
    if min_size is not None and st.st_size < int(min_size):
        return False, f"{path} is {st.st_size} bytes (min {min_size})"
    if contains is not None:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return False, f"cannot read {path}: {exc}"
        if contains not in text:
            return False, f"{path} does not contain {contains!r}"
    return True, f"{path} ok (age {age:.0f}s, {st.st_size} bytes)"


def run_check(spec: dict[str, Any], inspector: Inspector | None = None) -> dict[str, Any]:
    """Run a single health check spec and return a result dict (never raises for check failures)."""
    if not isinstance(spec, dict) or spec.get("type") not in CHECK_TYPES:
        raise HealthCheckError(f"invalid check {spec!r}; type must be one of {CHECK_TYPES}")
    t = spec["type"]
    name = spec.get("name_label") or spec.get("label") or _default_label(spec)
    start = time.perf_counter()
    try:
        if t == "port":
            raw_port = spec["port"]
            if isinstance(raw_port, bool):
                raise HealthCheckError(f"port check has invalid port {raw_port!r}")
            port = int(raw_port)
            if not 0 <= port <= 65535:
                raise HealthCheckError(f"port check port {port} out of range (0..65535)")
            ok, detail = check_port(port, spec.get("host", "127.0.0.1"), _finite_pos(spec.get("timeout", 2.0), "timeout"))
        elif t == "http":
            ok, detail = check_http(spec["url"], spec.get("status", 200), spec.get("contains"), _finite_pos(spec.get("timeout", 5.0), "timeout"), spec.get("method", "GET"))
        elif t == "file":
            ok, detail = check_file(spec["path"], spec.get("max_age"), spec.get("min_size"), spec.get("contains"))
        elif t == "process":
            insp = inspector or Inspector()
            if spec.get("pid") is not None:
                res = insp.process_alive(pid=int(spec["pid"]))
            else:
                res = insp.process_alive(name=spec["name"])
            count = res.get("count", int(res["alive"]))
            min_count = int(spec.get("min_count", 1))
            ok = count >= min_count
            detail = f"{count} matching process(es) (min {min_count})"
        elif t == "service":
            insp = inspector or Inspector()
            res = insp.service_status(spec["name"])
            ok = res["running"]
            detail = "running" if ok else ("found but not running" if res["found"] else "not found")
        else:  # command
            argv = spec["argv"]
            if not isinstance(argv, list) or not argv:
                raise HealthCheckError("command check needs a non-empty 'argv' list")
            r = run_command(argv, timeout=_finite_pos(spec.get("timeout", 10), "timeout"), cwd=spec.get("cwd"))
            expected = int(spec.get("exit_code", 0))
            ok = r.error is None and r.returncode == expected
            detail = f"exit {r.returncode}" if r.error is None else r.error
            if ok and spec.get("contains") is not None and spec["contains"] not in (r.stdout + r.stderr):
                ok, detail = False, f"output lacks {spec['contains']!r}"
    except KeyError as exc:
        raise HealthCheckError(f"{t} check missing field {exc}") from exc
    except (QueryError, TypeError, ValueError) as exc:
        if isinstance(exc, HealthCheckError):
            raise
        raise HealthCheckError(f"{t} check invalid field: {exc}") from exc
    return {"name": name, "type": t, "ok": bool(ok), "detail": detail, "duration_ms": round((time.perf_counter() - start) * 1000, 2)}


def _default_label(spec: dict[str, Any]) -> str:
    t = spec["type"]
    if t == "port":
        return f"port {spec.get('host', '127.0.0.1')}:{spec.get('port')}"
    if t == "http":
        return f"http {spec.get('url')}"
    if t == "file":
        return f"file {spec.get('path')}"
    if t == "process":
        return f"process {spec.get('name') or spec.get('pid')}"
    if t == "service":
        return f"service {spec.get('name')}"
    return "command " + " ".join(map(str, spec.get("argv") or []))


def run_checks(specs: list[dict[str, Any]], inspector: Inspector | None = None) -> dict[str, Any]:
    insp = inspector
    if insp is None and any(isinstance(s, dict) and s.get("type") in ("process", "service") for s in specs):
        insp = Inspector()
    results = [run_check(s, insp) for s in specs]
    passed = sum(1 for r in results if r["ok"])
    return {"ok": passed == len(results), "passed": passed, "failed": len(results) - passed, "checks": results}


def load_checks(path: str | Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise HealthCheckError(f"cannot read checks file {path}: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("checks", [])
    if not isinstance(data, list):
        raise HealthCheckError("checks file must contain a list or {\"checks\": [...]}")
    return data
