"""Scenario runner: feed scenarios to a target, judge outcomes with an oracle, minimize failing inputs.

Targets
  * ``CallableTarget("pkg.module:function")`` or ``("path/to/file.py:function")`` — called in-process with the
    scenario input (or the whole scenario with ``pass_scenario``). Timeouts use a worker thread: a timed-out call
    is reported and abandoned (Python cannot kill threads); prefer a command target for hard isolation.
  * ``CommandTarget(["python", "validator.py"])`` — the input is written as JSON to stdin; stdout is parsed as JSON
    when possible. Never uses a shell; every invocation has a timeout.

Outcomes: ``accepted`` | ``rejected`` | ``crashed`` | ``timeout`` | ``harness_error``. A target *rejects* by raising
one of ``reject_exceptions`` (default ``ValueError``), by returning ``False`` / ``{"valid": false}`` (also
``ok``/``accepted``), or — for commands — exiting with one of ``reject_codes`` (default ``1``) without a Python
traceback on stderr. Any other exception / exit code is a crash.

Oracles map an outcome + expectation to a status: ``ok`` | ``fail`` | ``mismatch`` | ``timeout`` | ``error``.
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .synth import Scenario

ORACLES = ("auto", "crash", "validity", "anomaly", "output", "prompt")
STATUSES = ("ok", "fail", "mismatch", "timeout", "error")


@dataclass
class Invocation:
    outcome: str
    output: Any = None
    error_type: str | None = None
    error_message: str | None = None
    traceback: str | None = None
    exit_code: int | None = None
    duration_ms: float = 0.0

    def signature(self) -> tuple[str, str | None]:
        return self.outcome, self.error_type


# --------------------------------------------------------------------------------------
# targets
# --------------------------------------------------------------------------------------
def _resolve_exceptions(names: Iterable[str | type]) -> tuple[type, ...]:
    import builtins
    out: list[type] = []
    for n in names:
        if isinstance(n, type):
            out.append(n)
            continue
        if "." in n:
            mod, _, attr = n.rpartition(".")
            out.append(getattr(importlib.import_module(mod), attr))
        else:
            exc = getattr(builtins, n, None)
            if not (isinstance(exc, type) and issubclass(exc, BaseException)):
                raise ValueError(f"unknown exception type {n!r}")
            out.append(exc)
    return tuple(out)


def _rejects(output: Any) -> bool:
    if output is False:
        return True
    if isinstance(output, dict):
        for k in ("valid", "ok", "accepted"):
            if output.get(k) is False:
                return True
    return False


class CallableTarget:
    def __init__(self, spec: str | Callable[[Any], Any], sys_path: Sequence[str | Path] = (), timeout: float = 5.0,
                 pass_scenario: bool = False, reject_exceptions: Iterable[str | type] = ("ValueError",)) -> None:
        self.spec = spec if isinstance(spec, str) else getattr(spec, "__qualname__", repr(spec))
        self.timeout = timeout
        self.pass_scenario = pass_scenario
        self.reject = _resolve_exceptions(reject_exceptions)
        self.fn = spec if callable(spec) else self._load(spec, [str(p) for p in sys_path])

    @property
    def name(self) -> str:
        return str(self.spec)

    @staticmethod
    def _load(spec: str, sys_path: list[str]) -> Callable[[Any], Any]:
        mod_name, sep, attr = spec.rpartition(":")
        if not sep or not mod_name or not attr:
            raise ValueError(f"target must look like 'module:function' or 'file.py:function', got {spec!r}")
        for p in reversed(sys_path):
            if p not in sys.path:
                sys.path.insert(0, p)
        if mod_name.endswith(".py") or "/" in mod_name or "\\" in mod_name:
            path = Path(mod_name).resolve()
            if not path.exists():
                raise FileNotFoundError(f"target file not found: {path}")
            name = f"_sg_target_{hashlib.sha256(str(path).encode('utf-8')).hexdigest()[:16]}"
            s = importlib.util.spec_from_file_location(name, path)
            if s is None or s.loader is None:
                raise ImportError(f"cannot import {path}")
            module = importlib.util.module_from_spec(s)
            sys.modules[name] = module
            if str(path.parent) not in sys.path:
                sys.path.insert(0, str(path.parent))
            s.loader.exec_module(module)
        else:
            module = importlib.import_module(mod_name)
        fn = module
        for part in attr.split("."):
            fn = getattr(fn, part)
        if not callable(fn):
            raise TypeError(f"{spec} is not callable")
        return fn  # type: ignore[return-value]

    def invoke(self, payload: Any) -> Invocation:
        box: dict[str, Any] = {}

        def work() -> None:
            try:
                box["out"] = self.fn(copy.deepcopy(payload))
            except BaseException as exc:  # noqa: BLE001 - we report everything
                box["exc"] = exc
                box["tb"] = traceback.format_exc(limit=8)

        t0 = time.perf_counter()
        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(self.timeout)
        ms = (time.perf_counter() - t0) * 1000
        if th.is_alive():
            return Invocation("timeout", error_type="Timeout", error_message=f"no result after {self.timeout}s", duration_ms=ms)
        if "exc" in box:
            exc = box["exc"]
            outcome = "rejected" if isinstance(exc, self.reject) else "crashed"
            return Invocation(outcome, error_type=type(exc).__name__, error_message=str(exc)[:500], traceback=box["tb"],
                              duration_ms=ms)
        out = box.get("out")
        return Invocation("rejected" if _rejects(out) else "accepted", output=_jsonable(out), duration_ms=ms)


_PY_EXC = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning)|KeyError|StopIteration)(?::\s*(.*))?$")


def split_command(command: str) -> list[str]:
    """Split a command string into argv without a shell, preserving Windows backslashes while stripping quotes."""
    if os.name == "nt":
        out: list[str] = []
        for tok in shlex.split(command, posix=False):
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ("'", '"'):
                inner = tok[1:-1]
                if tok[0] == '"':
                    inner = inner.replace('\\"', '"')
                out.append(inner)
            else:
                out.append(tok)
        return out
    return shlex.split(command, posix=True)


class CommandTarget:
    def __init__(self, argv: Sequence[str] | str, timeout: float = 10.0, cwd: str | Path | None = None,
                 env: dict[str, str] | None = None, pass_scenario: bool = False,
                 reject_codes: Iterable[int] = (1,)) -> None:
        raw = split_command(argv) if isinstance(argv, str) else list(argv)
        self.argv = [sys.executable if a in ("{python}", "${python}") else a for a in raw]
        if not self.argv:
            raise ValueError("empty command")
        self.timeout = timeout
        self.cwd = str(cwd) if cwd else None
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", **(env or {})}
        self.pass_scenario = pass_scenario
        self.reject_codes = set(reject_codes)

    @property
    def name(self) -> str:
        return " ".join(self.argv)

    def invoke(self, payload: Any) -> Invocation:
        t0 = time.perf_counter()
        exe = shutil.which(self.argv[0]) if not os.path.isabs(self.argv[0]) else None
        full = [exe or self.argv[0], *self.argv[1:]]
        try:
            proc = subprocess.run(full, input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=self.timeout, cwd=self.cwd, env=self.env,
                                  shell=False)
        except subprocess.TimeoutExpired:
            return Invocation("timeout", error_type="Timeout", error_message=f"no exit after {self.timeout}s",
                              duration_ms=(time.perf_counter() - t0) * 1000)
        except (FileNotFoundError, PermissionError, OSError) as exc:
            return Invocation("harness_error", error_type=type(exc).__name__, error_message=str(exc),
                              duration_ms=(time.perf_counter() - t0) * 1000)
        ms = (time.perf_counter() - t0) * 1000
        out_text = proc.stdout.strip()
        try:
            output: Any = json.loads(out_text) if out_text else None
        except json.JSONDecodeError:
            output = out_text[:2000]
        err = proc.stderr.strip()
        if proc.returncode == 0:
            return Invocation("rejected" if _rejects(output) else "accepted", output=output, exit_code=0, duration_ms=ms)
        etype, emsg = None, err.splitlines()[-1][:500] if err else f"exit code {proc.returncode}"
        if "Traceback (most recent call last)" in err:
            for line in reversed(err.splitlines()):
                m = _PY_EXC.match(line.strip())
                if m:
                    etype, emsg = m.group(1).rsplit(".", 1)[-1], (m.group(2) or "")[:500]
                    break
            return Invocation("crashed", output=output, error_type=etype or "Exception", error_message=emsg,
                              traceback=err[-2000:], exit_code=proc.returncode, duration_ms=ms)
        outcome = "rejected" if proc.returncode in self.reject_codes else "crashed"
        return Invocation(outcome, output=output, error_type=None if outcome == "rejected" else f"exit {proc.returncode}",
                          error_message=emsg, exit_code=proc.returncode, duration_ms=ms)


def _jsonable(v: Any) -> Any:
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        return repr(v)[:2000]


# --------------------------------------------------------------------------------------
# oracles
# --------------------------------------------------------------------------------------
def pick_oracle(sc: Scenario) -> str:
    e = sc.expected or {}
    if "valid" in e:
        return "validity"
    if "anomaly" in e:
        return "anomaly"
    if "output" in e:
        return "output"
    if "behaviors" in e:
        return "prompt"
    return "crash"


def judge(sc: Scenario, inv: Invocation, oracle: str = "auto") -> tuple[str, str]:
    """(status, reason) for one invocation."""
    if inv.outcome == "timeout":
        return "timeout", inv.error_message or "timed out"
    if inv.outcome == "harness_error":
        return "error", f"{inv.error_type}: {inv.error_message}"
    if inv.outcome == "crashed":
        return "fail", f"crash: {inv.error_type}: {inv.error_message}"
    name = pick_oracle(sc) if oracle == "auto" else oracle
    e = sc.expected or {}
    if name == "crash":
        return "ok", inv.outcome
    if name == "validity":
        if "valid" not in e:
            return "ok", f"{inv.outcome} (no validity label)"
        want = "accepted" if e["valid"] else "rejected"
        if inv.outcome != want:
            what = "accepted invalid input" if e["valid"] is False else "rejected valid input"
            detail = f" ({'; '.join(e.get('errors', [])[:1])})" if e.get("errors") else ""
            return "mismatch", f"{what}{detail}"
        return "ok", inv.outcome
    if name == "anomaly":
        if "anomaly" not in e:
            return "ok", "no anomaly label"
        predicted = _predicted_labels(inv.output)
        if predicted is None:
            return "mismatch", f"output has no anomaly labels: {str(inv.output)[:120]}"
        want = e["anomaly"]
        if want == "none":
            return ("ok", "clean") if not predicted else ("mismatch", f"false positive: {sorted(predicted)}")
        return ("ok", f"detected {want}") if want in predicted else ("mismatch", f"missed {want}; got {sorted(predicted) or 'none'}")
    if name == "output":
        if "output" not in e:
            return "ok", "no expected output"
        return ("ok", "output matches") if inv.output == e["output"] else ("mismatch", f"output {str(inv.output)[:120]} != expected")
    if name == "prompt":
        from .prompts import check_response
        text = inv.output.get("response") if isinstance(inv.output, dict) else inv.output
        res = check_response(sc, str(text or ""))
        return ("ok", "behaviors satisfied") if res["passed"] else ("mismatch", "; ".join(res["violations"]))
    raise ValueError(f"unknown oracle {name!r}; expected one of {ORACLES}")


def _predicted_labels(output: Any) -> set[str] | None:
    if isinstance(output, str):
        return set() if output in ("", "none") else {output}
    if isinstance(output, list):
        return {str(x) for x in output}
    if isinstance(output, dict):
        for k in ("anomalies", "labels", "flags"):
            if isinstance(output.get(k), list):
                return {str(x) for x in output[k] if x != "none"}
            if isinstance(output.get(k), dict):
                return set(output[k])
        if "anomaly" in output:
            a = output["anomaly"]
            return set() if a in (None, "", "none") else {str(a)}
    return None


# --------------------------------------------------------------------------------------
# minimization (hierarchical delta debugging)
# --------------------------------------------------------------------------------------
class _Budget:
    def __init__(self, n: int) -> None:
        self.left = n
        self.used = 0


def ddmin(items: list[Any], test: Callable[[list[Any]], bool]) -> list[Any]:
    """Zeller's ddmin: a 1-minimal sublist of ``items`` for which ``test`` still holds."""
    if test([]):
        return []
    n = 2
    while len(items) >= 2:
        chunk = math.ceil(len(items) / n)
        subsets = [items[i:i + chunk] for i in range(0, len(items), chunk)]
        reduced = False
        for s in subsets:
            if test(s):
                items, n, reduced = s, 2, True
                break
        if not reduced:
            for i in range(len(subsets)):
                comp = [x for j, s in enumerate(subsets) if j != i for x in s]
                if test(comp):
                    items, n, reduced = comp, max(n - 1, 2), True
                    break
        if not reduced:
            if n >= len(items):
                break
            n = min(len(items), n * 2)
    return items


def minimize(value: Any, still_fails: Callable[[Any], bool], max_tests: int = 400) -> tuple[Any, int]:
    """Shrink a JSON value while ``still_fails`` holds: drop keys/items/characters, recurse into children,
    then try simpler scalars. Returns (minimal value, number of target executions)."""
    budget = _Budget(max_tests)
    cache: dict[str, bool] = {}

    def test(candidate: Any) -> bool:
        key = json.dumps(candidate, sort_keys=True, default=str)
        if key in cache:
            return cache[key]
        if budget.left <= 0:
            return False
        budget.left -= 1
        budget.used += 1
        cache[key] = bool(still_fails(candidate))
        return cache[key]

    def shrink(root: Any, path: tuple) -> Any:
        cur = _get(root, path)

        def with_(v: Any) -> Any:
            return _set(root, path, v)

        if isinstance(cur, dict):
            keys = ddmin(list(cur), lambda ks: test(with_({k: cur[k] for k in ks})))
            root = with_({k: cur[k] for k in keys})
            for k in keys:
                root = shrink(root, (*path, k))
        elif isinstance(cur, list):
            idx = ddmin(list(range(len(cur))), lambda ix: test(with_([cur[i] for i in ix])))
            root = with_([cur[i] for i in idx])
            for i in range(len(idx)):
                root = shrink(root, (*path, i))
        elif isinstance(cur, str) and len(cur) > 1:
            chars = ddmin(list(cur), lambda cs: test(with_("".join(cs))))
            root = with_("".join(chars))
        cur = _get(root, path)
        if not isinstance(cur, (dict, list)):
            for simpler in _simpler(cur):
                if test(with_(simpler)):
                    root = with_(simpler)
                    break
        return root

    if not test(value):
        return value, budget.used
    result = value
    for _ in range(3):  # iterate to a fixpoint (bounded)
        before = json.dumps(result, sort_keys=True, default=str)
        result = shrink(result, ())
        if json.dumps(result, sort_keys=True, default=str) == before or budget.left <= 0:
            break
    return result, budget.used


def _simpler(v: Any) -> list[Any]:
    if isinstance(v, bool):
        return [] if v is False else [False]
    if isinstance(v, (int, float)):
        return [x for x in (0, 1) if abs(x) < abs(v)]
    if isinstance(v, str):
        return [""] if v else []
    return []


def _get(v: Any, path: tuple) -> Any:
    for p in path:
        v = v[p]
    return v


def _set(root: Any, path: tuple, new: Any) -> Any:
    if not path:
        return copy.deepcopy(new)
    out = copy.deepcopy(root)
    node = out
    for p in path[:-1]:
        node = node[p]
    node[path[-1]] = copy.deepcopy(new)
    return out


# --------------------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------------------
@dataclass
class RunResult:
    id: str
    category: str
    status: str
    reason: str
    outcome: str
    duration_ms: float
    expected: dict[str, Any] = field(default_factory=dict)
    output: Any = None
    error: dict[str, Any] | None = None
    minimized: Any = None
    minimize_tests: int = 0
    input_preview: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = {"id": self.id, "category": self.category, "status": self.status, "reason": self.reason,
             "outcome": self.outcome, "duration_ms": round(self.duration_ms, 2), "expected": self.expected,
             "output": self.output, "error": self.error, "input_preview": self.input_preview}
        if self.minimized is not None:
            d["minimized"] = self.minimized
            d["minimize_tests"] = self.minimize_tests
        return d


@dataclass
class RunReport:
    target: str
    oracle: str
    results: list[RunResult]
    started: float
    finished: float

    @property
    def counts(self) -> dict[str, int]:
        c = {s: 0 for s in STATUSES}
        for r in self.results:
            c[r.status] = c.get(r.status, 0) + 1
        return c

    @property
    def failures(self) -> list[RunResult]:
        """Non-ok results, most severe first (crash, timeout, error, mismatch), stable within a status."""
        rank = {"fail": 0, "timeout": 1, "error": 2, "mismatch": 3}
        return sorted((r for r in self.results if r.status != "ok"), key=lambda r: rank.get(r.status, 9))

    @property
    def passed(self) -> bool:
        return not self.failures

    def summary(self) -> dict[str, Any]:
        by_cat: dict[str, dict[str, int]] = {}
        for r in self.results:
            d = by_cat.setdefault(r.category, {"total": 0})
            d["total"] += 1
            d[r.status] = d.get(r.status, 0) + 1
        return {"target": self.target, "oracle": self.oracle, "total": len(self.results), "counts": self.counts,
                "passed": self.passed, "seconds": round(self.finished - self.started, 3), "by_category": by_cat,
                "signatures": failure_signatures(self.results)}


def failure_signatures(results: Iterable[RunResult]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for r in results:
        if r.status == "ok":
            continue
        if r.error and r.status in ("fail", "timeout", "error"):
            msg = re.sub(r"\d+(\.\d+)?", "<N>", r.error.get("message") or "")
            msg = re.sub(r"'[^']{0,80}'|\"[^\"]{0,80}\"", "<S>", msg)
            key = f"{r.status}: {r.error.get('type')}: {msg[:100]}"
        else:
            reason = re.sub(r"\s*\(.*\)$", "", r.reason)
            key = f"{r.status}: {reason[:100]}"
        g = groups.setdefault(key, {"signature": key, "count": 0, "examples": [], "categories": set()})
        g["count"] += 1
        g["categories"].add(r.category)
        if len(g["examples"]) < 3:
            g["examples"].append(r.id)
    out = sorted(groups.values(), key=lambda g: (-g["count"], g["signature"]))
    for g in out:
        g["categories"] = sorted(g["categories"])
    return out


def run_scenarios(scenarios: Sequence[Scenario], target: CallableTarget | CommandTarget, oracle: str = "auto",
                  minimize_failures: bool = True, max_minimize_tests: int = 300, fail_fast: bool = False,
                  on_result: Callable[[RunResult], None] | None = None) -> RunReport:
    if oracle not in ORACLES:
        raise ValueError(f"unknown oracle {oracle!r}; expected one of {ORACLES}")
    started = time.time()
    results: list[RunResult] = []
    for sc in scenarios:
        payload = sc.to_dict() if target.pass_scenario else sc.input
        inv = target.invoke(payload)
        status, reason = judge(sc, inv, oracle)
        err = None
        if inv.error_type or inv.outcome in ("crashed", "timeout", "harness_error"):
            err = {"type": inv.error_type, "message": inv.error_message,
                   "traceback_tail": (inv.traceback or "").strip().splitlines()[-3:] if inv.traceback else None,
                   "exit_code": inv.exit_code}
        res = RunResult(id=sc.id, category=sc.category, status=status, reason=reason, outcome=inv.outcome,
                        duration_ms=inv.duration_ms, expected=sc.expected, output=_truncate(inv.output), error=err,
                        input_preview=_preview(sc.input))
        if minimize_failures and status == "fail" and inv.outcome == "crashed":
            sig = inv.signature()

            def still_fails(candidate: Any, _sc: Scenario = sc, _sig: Any = sig) -> bool:
                p = {**_sc.to_dict(), "input": candidate} if target.pass_scenario else candidate
                return target.invoke(p).signature() == _sig

            res.minimized, res.minimize_tests = minimize(sc.input, still_fails, max_minimize_tests)
        results.append(res)
        if on_result:
            on_result(res)
        if fail_fast and status != "ok":
            break
    return RunReport(target=target.name, oracle=oracle, results=results, started=started, finished=time.time())


def _preview(v: Any, n: int = 240) -> str:
    s = json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[: n - 1] + "…"


def _truncate(v: Any, n: int = 2000) -> Any:
    s = json.dumps(v, ensure_ascii=False, default=str)
    return v if len(s) <= n else s[: n - 1] + "…"


# --------------------------------------------------------------------------------------
# outputs
# --------------------------------------------------------------------------------------
def results_jsonl(report: RunReport) -> str:
    return "".join(json.dumps(r.to_dict(), ensure_ascii=False, default=str) + "\n" for r in report.results)


def _md(s: Any) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def render_markdown(report: RunReport, scenarios_path: str | None = None, max_details: int = 30) -> str:
    s = report.summary()
    c = s["counts"]
    icon = "✅" if report.passed else "❌"
    lines = [f"# Scenario run report {icon}", "",
             f"- Target: `{report.target}`", f"- Oracle: `{report.oracle}`",
             f"- Scenarios: **{s['total']}** in {s['seconds']} s",
             f"- Results: ok {c['ok']} · fail {c['fail']} · mismatch {c['mismatch']} · timeout {c['timeout']} · error {c['error']}",
             ""]
    lines += ["## By category", "", "| category | total | ok | fail | mismatch | timeout | error |", "|---|---:|---:|---:|---:|---:|---:|"]
    for cat, d in sorted(s["by_category"].items(), key=lambda kv: (-(kv[1]["total"] - kv[1].get("ok", 0)), kv[0])):
        lines.append(f"| {_md(cat)} | {d['total']} | {d.get('ok', 0)} | {d.get('fail', 0)} | {d.get('mismatch', 0)} | "
                     f"{d.get('timeout', 0)} | {d.get('error', 0)} |")
    lines.append("")
    if s["signatures"]:
        lines += ["## Failure signatures", "", "| count | signature | categories | examples |", "|---:|---|---|---|"]
        for g in s["signatures"][:20]:
            lines.append(f"| {g['count']} | {_md(g['signature'])} | {_md(', '.join(g['categories'][:5]))} | "
                         f"{_md(', '.join(g['examples']))} |")
        lines.append("")
    fails = report.failures
    if fails:
        lines += ["## Failure details", ""]
        for r in fails[:max_details]:
            lines += [f"### `{r.id}` — {r.status}", "", f"- Category: {r.category}", f"- Reason: {_md(r.reason)}",
                      f"- Input: `{_md(r.input_preview)}`"]
            if r.error and r.error.get("traceback_tail"):
                lines.append(f"- Traceback tail: `{_md(' / '.join(r.error['traceback_tail']))}`")
            if r.minimized is not None:
                lines.append(f"- Minimized input ({r.minimize_tests} runs): `{_md(_preview(r.minimized, 400))}`")
            if scenarios_path:
                lines.append(f"- Reproduce: `python -m scenario_generator run {scenarios_path} --only {r.id} ...`")
            lines.append("")
        if len(fails) > max_details:
            lines.append(f"_…and {len(fails) - max_details} more in the JSONL results._")
    else:
        lines.append("All scenarios behaved as expected.")
    return "\n".join(lines).rstrip() + "\n"


def irontrace(report: RunReport, goal: str = "run generated scenarios") -> str:
    """Export the run as IronTrace JSONL (one tool_call/tool_result per scenario) for other IronTools."""
    run_id = f"sg-{uuid.uuid5(uuid.NAMESPACE_URL, report.target + str(report.started)).hex[:12]}"
    events: list[dict[str, Any]] = []
    t = report.started

    def ev(kind: str, data: dict[str, Any], span: str | None = None) -> None:
        e: dict[str, Any] = {"v": 1, "run_id": run_id, "seq": len(events), "ts": round(t, 6), "type": kind, "data": data}
        if span:
            e["span_id"] = span
        events.append(e)

    ev("run_start", {"goal": goal, "agent": "scenario-generator", "inputs": {"target": report.target, "oracle": report.oracle,
                                                                              "scenarios": len(report.results)}})
    for i, r in enumerate(report.results):
        span, call = f"s{i + 1}", f"c{i + 1}"
        ev("tool_call", {"tool": report.target, "args": {"scenario_id": r.id, "category": r.category}, "call_id": call}, span)
        t += r.duration_ms / 1000
        data: dict[str, Any] = {"call_id": call, "ok": r.status == "ok", "output": r.output, "latency_ms": round(r.duration_ms, 2)}
        if r.status != "ok":
            data["error"] = (f"{r.error['type']}: {r.error['message']}" if r.error and r.error.get("type") else r.reason)
        ev("tool_result", data, span)
        if r.status == "fail" and r.error:
            ev("error", {"kind": "exception", "message": f"{r.error.get('type')}: {r.error.get('message')}",
                         "traceback": "\n".join(r.error.get("traceback_tail") or []),
                         "context": {"scenario_id": r.id, "category": r.category}}, span)
    c = report.counts
    ev("run_end", {"status": "success" if report.passed else "failure", "outcome": c,
                   "summary": f"{c['ok']}/{len(report.results)} scenarios ok"})
    return "".join(json.dumps(e, ensure_ascii=False, default=str) + "\n" for e in events)
