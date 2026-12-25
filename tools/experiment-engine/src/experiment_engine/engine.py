"""Orchestration: plan units, run them (optionally as a tournament), select, record."""
from __future__ import annotations

import hashlib
import json
import math
import platform
import random
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__, stats
from .executor import Executor
from .selection import Decision, normalized_samples, per_case_medians, select
from .spec import Case, Experiment, SpecError, load_experiment, materialize_cases, validate

ProgressFn = Callable[[dict[str, Any], int, int], None]


def fingerprint() -> dict[str, Any]:
    """Environment facts that affect measurements (no usernames or paths)."""
    import os
    node = platform.node() or "unknown"
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "system": platform.system(),
        "machine": platform.machine(),
        "processor": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "host_id": hashlib.sha256(node.encode()).hexdigest()[:12],
        "engine_version": __version__,
    }


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in text)[:60] or "x"


class Engine:
    def __init__(self, experiment: Experiment, *, progress: ProgressFn | None = None) -> None:
        self.exp = experiment
        self.progress = progress
        self._done = 0
        self._total = 0

    # ------------------------------------------------------------------ planning
    def cases(self) -> list[Case]:
        return materialize_cases(self.exp)

    def plan(self) -> dict[str, Any]:
        cases = self.cases()
        exp = self.exp
        rounds = self._round_trials() if self._tournament_active() else [exp.trials]
        return {
            "experiment": exp.name, "candidates": [c.name for c in exp.candidates], "cases": len(cases),
            "trials": exp.trials, "warmup": exp.warmup, "units": len(cases) * len(exp.candidates),
            "max_trials": len(cases) * len(exp.candidates) * exp.trials,
            "tournament_rounds": rounds if self._tournament_active() else None,
            "execution": exp.execution.mode, "input_hashes": {c.id: c.input_hash for c in cases},
        }

    def _tournament_active(self) -> bool:
        t = self.exp.tournament
        return t.enabled and len(self.exp.candidates) > t.min_survivors

    def _round_trials(self) -> list[int]:
        """New trials per round, so that a candidate surviving to the end has exactly ``trials``.

        Cumulative targets double each round (…, trials/4, trials/2, trials); each round runs the
        increment. Early rounds are cheap, and only survivors pay for the precise final rounds.
        """
        r = self.exp.tournament.rounds
        cumulative = [max(1, math.ceil(self.exp.trials / 2 ** (r - 1 - i))) for i in range(r)]
        out, prev = [], 0
        for c in cumulative:
            if c > prev:
                out.append(c - prev)
                prev = c
        return out

    def _tournament_units(self, n_cases: int) -> int:
        n, total = len(self.exp.candidates), 0
        rounds = self._round_trials()
        for i in range(len(rounds)):
            total += n * n_cases
            if i < len(rounds) - 1 and n > self.exp.tournament.min_survivors:
                n = max(self.exp.tournament.min_survivors, math.ceil(n * self.exp.tournament.keep))
        return total

    def _payloads(self, names: list[str], cases: list[Case], trials: int, rnd: int, workroot: Path) -> list[dict[str, Any]]:
        exp = self.exp
        cands = {c.name: c for c in exp.candidates}
        custom = [{"name": m.name, "function": m.function, "paths": m.paths} for m in exp.metrics if m.function]
        payloads = []
        for name in names:
            for case in cases:
                payloads.append({
                    "candidate": cands[name].to_dict(),
                    "case": {"id": case.id, "input": case.input, "expected": case.expected,
                             "has_expected": case.has_expected, "input_hash": case.input_hash},
                    "trials": trials, "warmup": exp.warmup, "timeout": exp.timeout, "seed": exp.seed,
                    "round": rnd, "workdir": str(workroot / _slug(name) / f"r{rnd}-{_slug(case.id)}"),
                    "measure_memory": exp.execution.measure_memory and bool(exp.metric("peak_memory")),
                    "compare": exp.benchmark.compare, "checker": exp.benchmark.checker,
                    "checker_paths": exp.benchmark.paths, "custom_metrics": custom,
                })
        # interleave candidates so none systematically runs in a noisier phase
        random.Random(f"{exp.seed}:{rnd}").shuffle(payloads)
        return payloads

    def _execute(self, executor: Executor, payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []

        def on_result(unit: dict[str, Any]) -> None:
            self._done += 1
            if self.progress:
                self.progress(unit, self._done, self._total)

        for unit in executor.run(payloads, on_result=on_result):
            records.extend(unit["records"])
        return records

    # ------------------------------------------------------------------ run
    def run(self) -> dict[str, Any]:
        exp = self.exp
        problems = validate(exp)
        if problems:
            raise SpecError("invalid experiment:\n  " + "\n  ".join(problems))
        cases = self.cases()
        if not cases:
            raise SpecError("benchmark produced no cases")
        started = time.time()
        t0 = time.perf_counter()
        executor = Executor(exp.execution.mode, exp.execution.workers, exp.execution.grace)
        workroot = Path(tempfile.mkdtemp(prefix=f"xe-{_slug(exp.name)}-"))
        names = [c.name for c in exp.candidates]
        records: list[dict[str, Any]] = []
        tournament_log: list[dict[str, Any]] | None = None
        eliminated: list[str] = []
        goals = {m.name: m.goal for m in exp.metrics}
        try:
            if self._tournament_active():
                tournament_log = []
                survivors = list(names)
                plan = self._round_trials()
                self._total = self._tournament_units(len(cases))
                for rnd, trials in enumerate(plan):
                    recs = self._execute(executor, self._payloads(survivors, cases, trials, rnd, workroot))
                    records.extend(recs)
                    entry: dict[str, Any] = {"round": rnd, "trials": trials, "candidates": list(survivors),
                                             "eliminated": []}
                    if rnd < len(plan) - 1 and len(survivors) > exp.tournament.min_survivors:
                        dec = select([r for r in records if r["candidate"] in survivors], survivors, exp.selection, goals)
                        keep_n = max(exp.tournament.min_survivors, math.ceil(len(survivors) * exp.tournament.keep))
                        dropped = dec.ranking[keep_n:]
                        survivors = dec.ranking[:keep_n]
                        eliminated = dropped + eliminated
                        entry["eliminated"] = dropped
                        entry["ranking"] = dec.ranking
                    tournament_log.append(entry)
                final_pool = survivors
            else:
                self._total = len(cases) * len(names)
                records = self._execute(executor, self._payloads(names, cases, exp.trials, 0, workroot))
                final_pool = names
        finally:
            if not exp.execution.keep_workdirs:
                shutil.rmtree(workroot, ignore_errors=True)
        decision = select([r for r in records if r["candidate"] in final_pool], final_pool, exp.selection, goals)
        for name in eliminated:
            decision.ranking.append(name)
        if tournament_log is not None:
            full = len(names) * len(cases) * exp.trials
            used = len(records)
            tournament_log.append({"summary": True, "trials_run": used, "trials_full_grid": full,
                                   "saved_fraction": round(1 - used / full, 4) if full else 0.0})
        integrity = all(r["error_kind"] != "input" for r in records)
        return {
            "version": 1,
            "tool": "irontools-experiment-engine",
            "experiment": exp.to_dict(),
            "fingerprint": fingerprint(),
            "seed": exp.seed,
            "cases": [{"id": c.id, "input_hash": c.input_hash, "has_expected": c.has_expected} for c in cases],
            "input_hashes": {c.id: c.input_hash for c in cases},
            "input_integrity": integrity,
            "records": records,
            "summaries": summarize(records, names, exp.seed),
            "decision": decision.to_dict(),
            "tournament": tournament_log,
            "eliminated": eliminated,
            "executor": {"mode": executor.mode, "workers": executor.workers, "restarts": executor.restarts,
                         "crashes": executor.crashes},
            "started": started,
            "elapsed_s": round(time.perf_counter() - t0, 3),
        }


def summarize(records: list[dict[str, Any]], names: list[str], seed: int = 0) -> dict[str, Any]:
    """Per candidate: counts, error kinds, and per metric raw totals + normalised description."""
    out: dict[str, Any] = {}
    metrics = sorted({m for r in records for m in r["metrics"]})
    norm = {m: normalized_samples(records, m, names) for m in metrics}
    pcm = {m: per_case_medians(records, m) for m in metrics}
    for name in names:
        rs = [r for r in records if r["candidate"] == name]
        kinds: dict[str, int] = {}
        for r in rs:
            if r["error_kind"]:
                kinds[r["error_kind"]] = kinds.get(r["error_kind"], 0) + 1
        entry: dict[str, Any] = {
            "trials": len(rs), "ok": sum(r["ok"] for r in rs), "correct": sum(r["ok"] and r["correct"] for r in rs),
            "errors": kinds, "nondeterministic_cases": _nondeterministic(rs), "metrics": {},
        }
        for m in metrics:
            per_case = pcm[m].get(name, {})
            samples = norm[m].get(name, [])
            raw = [float(r["metrics"][m]) for r in rs if r["ok"] and r["metrics"].get(m) is not None]
            entry["metrics"][m] = {
                "total": sum(per_case.values()) if per_case else None,
                "per_case_median": per_case,
                "raw": stats.describe(raw, seed=seed).to_dict(),
                "normalized": stats.describe(samples, seed=seed).to_dict(),
                "normalized_samples": [round(x, 6) for x in samples],
            }
        out[name] = entry
    return out


def _nondeterministic(rs: list[dict[str, Any]]) -> list[str]:
    hashes: dict[str, set[str]] = {}
    for r in rs:
        if r["ok"] and r.get("output_hash"):
            hashes.setdefault(r["case_id"], set()).add(r["output_hash"])
    return sorted(c for c, h in hashes.items() if len(h) > 1)


def run_experiment(path_or_exp: str | Path | Experiment, *, progress: ProgressFn | None = None,
                   **overrides: Any) -> dict[str, Any]:
    """Load (if needed), apply overrides (trials, warmup, timeout, seed, workers, mode, tournament) and run."""
    exp = path_or_exp if isinstance(path_or_exp, Experiment) else load_experiment(path_or_exp)
    if overrides.get("trials") is not None:
        exp.trials = int(overrides["trials"])
    if overrides.get("seed") is not None:
        exp.seed = int(overrides["seed"])
    if overrides.get("workers") is not None:
        exp.execution.workers = int(overrides["workers"])
    if overrides.get("mode") is not None:
        exp.execution.mode = str(overrides["mode"])
    if overrides.get("warmup") is not None:
        exp.warmup = int(overrides["warmup"])
    if overrides.get("timeout") is not None:
        exp.timeout = float(overrides["timeout"])
    if overrides.get("tournament") is not None:
        exp.tournament.enabled = bool(overrides["tournament"])
    return Engine(exp, progress=progress).run()


def clean_json(obj: Any) -> Any:
    """Make results strict JSON: NaN/inf -> None, tuples/sets -> lists."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean_json(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return [clean_json(v) for v in sorted(obj, key=repr)]
    return obj


def save_results(results: dict[str, Any], path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(clean_json(results), indent=1, default=repr, allow_nan=False), encoding="utf-8")


def load_results(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"results file not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("records"), list)
        or not isinstance(data.get("decision"), dict)
    ):
        raise ValueError(f"{p} is not an experiment-engine results file")
    return data


def decision_of(results: dict[str, Any]) -> dict[str, Any]:
    return results["decision"]


__all__ = ["Engine", "run_experiment", "save_results", "load_results", "summarize", "fingerprint", "Decision"]
