"""Execute one *unit* — a (candidate, case) pair: warmup, timed trials and a memory pass.

``run_unit`` takes and returns plain dicts so it can run in a spawned process-pool worker.
Python candidates are imported and called in the worker process; external commands are
launched as subprocesses (never through a shell) and measured with :mod:`procstats`.
"""
from __future__ import annotations

import copy
import gc
import json
import os
import random
import sys
import time
import tracemalloc
import traceback
from pathlib import Path
from typing import Any, Callable

from .checking import Checker, custom_metric, output_size
from .procstats import run_measured
from .spec import hash_value, load_callable


def _record(payload: dict[str, Any], trial: int, **kw: Any) -> dict[str, Any]:
    base = {"candidate": payload["candidate"]["name"], "case_id": payload["case"]["id"], "trial": trial,
            "round": payload.get("round", 0), "ok": False, "correct": False, "error": None, "error_kind": None,
            "detail": "", "metrics": {}, "input_hash": payload["case"]["input_hash"], "output_hash": None}
    base.update(kw)
    return base


def _short_tb(exc: BaseException) -> str:
    tb = traceback.format_exception(type(exc), exc, exc.__traceback__)
    tail = "".join(tb[-3:]).strip()
    return tail[-600:]


def _finish(payload: dict[str, Any], rec: dict[str, Any], output: Any, checker: Checker) -> None:
    case = payload["case"]
    ok, why = checker.check(case["input"], output, case.get("expected"), case.get("has_expected", False))
    rec["correct"] = ok
    if not ok:
        rec["detail"] = why
    rec["metrics"]["output_size"] = output_size(output)
    try:
        rec["output_hash"] = hash_value(output)
    except Exception:  # noqa: BLE001
        rec["output_hash"] = None
    for m in payload.get("custom_metrics", []):
        try:
            rec["metrics"][m["name"]] = custom_metric(m["function"], m.get("paths", []), case["input"], output,
                                                      case.get("expected"))
        except Exception as exc:  # noqa: BLE001
            rec["detail"] = (rec["detail"] + f"; metric {m['name']} failed: {exc}").strip("; ")


def _invoke(fn: Callable[..., Any], call: str, value: Any) -> Any:
    if call == "args":
        return fn(*value)
    if call == "kwargs":
        return fn(**value)
    return fn(value)


def run_python_unit(payload: dict[str, Any]) -> list[dict[str, Any]]:
    cand = payload["candidate"]
    case = payload["case"]
    trials, warmup, timeout = payload["trials"], payload["warmup"], payload["timeout"]
    checker = Checker(payload.get("compare", {"mode": "exact"}), payload.get("checker"), payload.get("checker_paths"))
    clock = time.thread_time if payload.get("cpu_clock") == "thread" else time.process_time
    try:
        fn = load_callable(cand["target"], cand.get("paths", []))
    except BaseException as exc:  # noqa: BLE001
        msg = f"cannot import {cand['target']}: {type(exc).__name__}: {exc}"
        return [_record(payload, t, error=msg, error_kind="import") for t in range(trials)]
    for _ in range(warmup):
        try:
            _invoke(fn, cand.get("call", "single"), copy.deepcopy(case["input"]))
        except BaseException:  # noqa: BLE001 - surfaced by the timed trials
            pass
    records: list[dict[str, Any]] = []
    outputs: list[Any] = []
    for t in range(trials):
        value = copy.deepcopy(case["input"])
        seen = hash_value(value)
        random.seed(f"{payload.get('seed', 0)}:{case['id']}:{t}")
        gc.collect()
        gc_was = gc.isenabled()
        gc.disable()
        c0, t0 = clock(), time.perf_counter()
        error: BaseException | None = None
        out: Any = None
        try:
            out = _invoke(fn, cand.get("call", "single"), value)
        except BaseException as exc:  # noqa: BLE001 - includes SystemExit from candidates
            error = exc
        wall, cpu = time.perf_counter() - t0, clock() - c0
        if gc_was:
            gc.enable()
        rec = _record(payload, t, metrics={"wall_time": wall, "cpu_time": cpu})
        if seen != case["input_hash"]:
            rec.update(error="input hash mismatch: candidate did not receive the declared input", error_kind="input")
        elif error is not None:
            rec.update(error=_short_tb(error), error_kind="exception")
        elif wall > timeout:
            rec.update(error=f"trial took {wall:.3f}s > timeout {timeout}s", error_kind="timeout")
        else:
            rec["ok"] = True
            _finish(payload, rec, out, checker)
            outputs.append(out)
        if t == 0:
            rec["output_preview"] = repr(out)[:200] if error is None else None
        records.append(rec)
        if rec["error_kind"] == "timeout":
            for t2 in range(t + 1, trials):
                records.append(_record(payload, t2, error="skipped after timeout", error_kind="timeout"))
            break
    if payload.get("measure_memory") and outputs:
        was_tracing = tracemalloc.is_tracing()
        try:
            gc.collect()
            random.seed(f"{payload.get('seed', 0)}:{case['id']}:mem")
            if was_tracing:
                tracemalloc.reset_peak()
            else:
                tracemalloc.start()
            _invoke(fn, cand.get("call", "single"), copy.deepcopy(case["input"]))
            peak = tracemalloc.get_traced_memory()[1]
        except BaseException:  # noqa: BLE001
            peak = None
        finally:
            if not was_tracing:
                tracemalloc.stop()
        if peak is not None:
            for rec in records:
                if rec["ok"]:
                    rec["metrics"]["peak_memory"] = peak
    return records


def _serialize_input(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def expand_argv(command: list[str], mapping: dict[str, str]) -> list[str]:
    out = []
    for arg in command:
        for key, val in mapping.items():
            arg = arg.replace("{" + key + "}", val)
        out.append(arg)
    return out


def run_command_unit(payload: dict[str, Any]) -> list[dict[str, Any]]:
    cand = payload["candidate"]
    case = payload["case"]
    trials, warmup, timeout = payload["trials"], payload["warmup"], payload["timeout"]
    checker = Checker(payload.get("compare", {"mode": "exact"}), payload.get("checker"), payload.get("checker_paths"))
    workdir = Path(payload["workdir"])
    workdir.mkdir(parents=True, exist_ok=True)
    text = _serialize_input(case["input"])
    in_file = workdir / "input.txt"
    out_file = workdir / "output.txt"
    mapping = {"python": sys.executable, "input": text, "input_file": str(in_file), "output_file": str(out_file),
               "workdir": str(workdir), "case_id": str(case["id"]),
               "candidate_dir": cand.get("paths", [str(workdir)])[0]}
    argv = expand_argv(cand["command"], mapping)
    mode = cand.get("input", "stdin")
    if mode == "arg" and not any("{input}" in a for a in cand["command"]):
        argv.append(text)
    if mode == "file" and not any("{input_file}" in a for a in cand["command"]):
        argv.append(str(in_file))
    env = {**os.environ, **cand.get("env", {}), "XE_SEED": str(payload.get("seed", 0)), "XE_CASE": str(case["id"]),
           "PYTHONIOENCODING": "utf-8"}
    if cand.get("paths"):
        env["XE_CANDIDATE_DIR"] = cand["paths"][0]
    stdin = text.encode("utf-8") if mode == "stdin" else None

    def once() -> Any:
        if mode == "file":
            in_file.write_text(text, encoding="utf-8")
        if out_file.exists():
            out_file.unlink()
        return run_measured(argv, stdin=stdin, cwd=str(workdir), env=env, timeout=timeout)

    try:
        for _ in range(warmup):
            once()
    except OSError as exc:
        return [_record(payload, t, error=f"cannot start {argv[0]}: {exc}", error_kind="launch") for t in range(trials)]
    records = []
    for t in range(trials):
        try:
            res = once()
        except OSError as exc:
            for t2 in range(t, trials):
                records.append(_record(payload, t2, error=f"cannot start {argv[0]}: {exc}", error_kind="launch"))
            break
        rec = _record(payload, t, metrics={"wall_time": res.wall_time})
        if res.cpu_time is not None:
            rec["metrics"]["cpu_time"] = res.cpu_time
        if res.peak_memory is not None:
            rec["metrics"]["peak_memory"] = res.peak_memory
        if res.timed_out:
            rec.update(error=f"killed after timeout {timeout}s", error_kind="timeout")
        elif res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip().splitlines()
            rec.update(error=f"exit code {res.returncode}: {(err[-1] if err else '')[:300]}", error_kind="exit")
        elif cand.get("output") == "file" and not out_file.exists():
            rec.update(error=f"candidate did not create output file {out_file.name}", error_kind="output")
        else:
            raw = (out_file.read_text(encoding="utf-8", errors="replace") if cand.get("output") == "file"
                   else res.stdout.decode("utf-8", errors="replace"))
            parse = cand.get("parse", "text")
            try:
                if parse == "json":
                    output: Any = json.loads(raw)
                elif parse == "lines":
                    output = [ln for ln in raw.splitlines() if ln.strip()]
                else:
                    output = raw.rstrip("\r\n")
                rec["ok"] = True
                _finish(payload, rec, output, checker)
                if t == 0:
                    rec["output_preview"] = repr(output)[:200]
            except json.JSONDecodeError as exc:
                rec.update(error=f"output is not JSON: {exc}; stdout={raw[:120]!r}", error_kind="parse")
        records.append(rec)
        if res.timed_out:
            for t2 in range(t + 1, trials):
                records.append(_record(payload, t2, error="skipped after timeout", error_kind="timeout"))
            break
    return records


def run_unit(payload: dict[str, Any]) -> dict[str, Any]:
    """Entry point used by every executor mode."""
    old_cwd = os.getcwd()
    did_chdir = False
    workdir = Path(payload["workdir"])
    workdir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    try:
        if payload["candidate"]["kind"] == "command":
            records = run_command_unit(payload)
        else:
            if payload.get("chdir", True):
                os.chdir(workdir)
                did_chdir = True
            records = run_python_unit(payload)
    finally:
        if did_chdir:
            os.chdir(old_cwd)
    return {"candidate": payload["candidate"]["name"], "case_id": payload["case"]["id"], "records": records,
            "started": started, "pid": os.getpid()}


def failed_unit(payload: dict[str, Any], kind: str, message: str) -> dict[str, Any]:
    """Records for a unit that never returned (killed on timeout, crashed worker)."""
    return {"candidate": payload["candidate"]["name"], "case_id": payload["case"]["id"],
            "records": [_record(payload, t, error=message, error_kind=kind) for t in range(payload["trials"])],
            "started": time.time(), "pid": None}
