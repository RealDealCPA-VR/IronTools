"""Parallel execution of units with isolation, deadlines and crash capture.

Modes
-----
``process`` (default)
    Python-callable units run in a spawned :class:`~concurrent.futures.ProcessPoolExecutor`;
    command units run on a thread pool (each command is already its own process). At most
    ``workers`` units are in flight. A unit that exceeds its deadline
    (``timeout x (warmup + trials + 1) + grace``) gets its pool's workers terminated; the
    pool is restarted and the other in-flight units are resubmitted. If a worker process dies
    (``os._exit``, segfault, OOM kill) every affected unit is re-run alone so the crash is
    attributed to the unit that caused it.
``thread``
    Everything on a thread pool. No preemption of Python callables (timeouts are detected
    after the fact) and CPU time uses per-thread clocks.
``serial``
    Everything in the calling thread, in order. Handy for debugging.
"""
from __future__ import annotations

import concurrent.futures
import multiprocessing
import os
import time
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, ThreadPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Callable

from .worker import failed_unit, run_unit

ResultFn = Callable[[dict[str, Any]], None]


def default_workers() -> int:
    return max(1, min(4, (os.cpu_count() or 2) - 1))


def _kill_pool(pool: ProcessPoolExecutor) -> None:
    procs = list((getattr(pool, "_processes", None) or {}).values())
    for p in procs:
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
    pool.shutdown(wait=False, cancel_futures=True)
    for p in procs:
        try:
            p.join(timeout=5)
        except Exception:  # noqa: BLE001
            pass


class Executor:
    def __init__(self, mode: str = "process", workers: int = 0, grace: float = 10.0) -> None:
        if mode not in ("process", "thread", "serial"):
            raise ValueError(f"unknown execution mode {mode!r}")
        if workers < 0:
            raise ValueError("workers must be >= 0")
        if grace < 0:
            raise ValueError("grace must be >= 0")
        self.mode = mode
        self.workers = workers or default_workers()
        self.grace = grace
        self.restarts = 0
        self.crashes = 0

    @staticmethod
    def budget(payload: dict[str, Any], grace: float) -> float:
        return payload["timeout"] * (payload["warmup"] + payload["trials"] + 1) + grace

    def run(self, payloads: list[dict[str, Any]], on_result: ResultFn | None = None) -> list[dict[str, Any]]:
        for p in payloads:
            p["cpu_clock"] = "thread" if self.mode == "thread" else "process"
            p["chdir"] = self.mode != "thread"
        if self.mode == "serial":
            results = []
            for p in payloads:
                r = run_unit(p)
                results.append(r)
                if on_result:
                    on_result(r)
            return results
        if self.mode == "thread":
            results = []
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futs = [pool.submit(run_unit, p) for p in payloads]
                for f in futs:
                    r = f.result()
                    results.append(r)
                    if on_result:
                        on_result(r)
            return results
        return self._run_process(payloads, on_result)

    # ------------------------------------------------------------------ process mode
    def _new_pool(self) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(max_workers=self.workers, mp_context=multiprocessing.get_context("spawn"))

    def _run_isolated(self, payload: dict[str, Any]) -> dict[str, Any]:
        pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
        fut = pool.submit(run_unit, payload)
        try:
            return fut.result(timeout=self.budget(payload, self.grace))
        except BrokenProcessPool:
            self.crashes += 1
            return failed_unit(payload, "crash", "worker process died (crash, os._exit or killed) while running this unit")
        except (TimeoutError, concurrent.futures.TimeoutError):  # distinct classes before 3.11
            return failed_unit(payload, "timeout", f"unit exceeded its {self.budget(payload, self.grace):.1f}s budget and was killed")
        finally:
            _kill_pool(pool)

    def _run_process(self, payloads: list[dict[str, Any]], on_result: ResultFn | None) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        queue = list(payloads)
        pool = self._new_pool()
        threads = ThreadPoolExecutor(max_workers=self.workers)
        inflight: dict[Future[dict[str, Any]], tuple[dict[str, Any], float | None]] = {}

        def emit(r: dict[str, Any]) -> None:
            results.append(r)
            if on_result:
                on_result(r)

        def _drain_python_inflight() -> list[dict[str, Any]]:
            affected: list[dict[str, Any]] = []
            for fut in [f for f, (_, d) in inflight.items() if d is not None]:
                p, _ = inflight.pop(fut)
                if fut.done():
                    try:
                        emit(fut.result())
                    except BrokenProcessPool:
                        affected.append(p)
                    except Exception as exc:  # noqa: BLE001
                        emit(failed_unit(p, "internal", f"{type(exc).__name__}: {exc}"))
                else:
                    affected.append(p)
            return affected

        try:
            while queue or inflight:
                pool_broken = False
                while queue and len(inflight) < self.workers:
                    p = queue.pop(0)
                    if p["candidate"]["kind"] == "command":
                        inflight[threads.submit(run_unit, p)] = (p, None)
                    else:
                        try:
                            # the first spawn of a pool imports the package: give it extra time
                            inflight[pool.submit(run_unit, p)] = (p, time.monotonic() + self.budget(p, self.grace))
                        except BrokenProcessPool:
                            # Pool broke between completions before we submitted p; put p back for later
                            queue.insert(0, p)
                            pool_broken = True
                            break
                if pool_broken:
                    broken = _drain_python_inflight()
                    _kill_pool(pool)
                    pool = self._new_pool()
                    self.restarts += 1
                    for p in broken:
                        emit(self._run_isolated(p))
                    continue
                deadlines = [d for _, d in inflight.values() if d is not None]
                wait_for = max(0.05, min(deadlines) - time.monotonic()) if deadlines else None
                done, _ = wait(list(inflight), timeout=wait_for, return_when=FIRST_COMPLETED)
                broken = []
                for fut in done:
                    p, _ = inflight.pop(fut)
                    try:
                        emit(fut.result())
                    except BrokenProcessPool:
                        broken.append(p)
                    except Exception as exc:  # noqa: BLE001 - e.g. unpicklable output
                        emit(failed_unit(p, "internal", f"{type(exc).__name__}: {exc}"))
                if broken:
                    # every python unit still in flight shares the dead pool
                    broken.extend(_drain_python_inflight())
                    _kill_pool(pool)
                    pool = self._new_pool()
                    self.restarts += 1
                    for p in broken:
                        emit(self._run_isolated(p))
                    continue
                now = time.monotonic()
                expired = [f for f, (p, d) in inflight.items() if d is not None and now > d and not f.done()]
                if expired:
                    for f in expired:
                        p, _ = inflight.pop(f)
                        emit(failed_unit(p, "timeout", f"unit exceeded its {self.budget(p, self.grace):.1f}s budget "
                                                       f"(timeout {p['timeout']}s per trial) and was killed"))
                    survivors = _drain_python_inflight()
                    _kill_pool(pool)
                    pool = self._new_pool()
                    self.restarts += 1
                    queue = survivors + queue  # resubmit units that shared the killed pool
        finally:
            _kill_pool(pool)
            threads.shutdown(wait=True)
        return results
