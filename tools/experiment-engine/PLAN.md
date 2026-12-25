# Parallel Experiment Engine — Build-out Plan

## Goal

Run competing implementations of the same thing (functions or external programs) against an
identical benchmark, measure them fairly, and pick the *objectively* superior one — declaring
a winner only when the evidence is statistically significant, and saying "statistical tie"
otherwise.

## Users

- Engineers and agents choosing between alternative implementations (an agent that wrote
  three versions of a parser; a team deciding whether a rewrite is actually faster).
- CI pipelines that re-run an experiment and need to know whether a change is a real
  regression or noise.
- Other IronTools (Skill Compiler, Environment Cloner) that want a reproducible shoot-out.

## Scope

In scope: experiment definitions in JSON/TOML; Python-callable and external-command
candidates; benchmarks with expected outputs or checker functions and seeded generators;
correctness, wall time, CPU time, peak memory, output size and custom metrics; process-pool
execution with per-candidate temp dirs, timeouts and crash capture; stdlib statistics;
correctness gate + lexicographic / weighted selection with significance-aware tie-breaking;
Pareto front; successive-halving tournaments; reproducibility fingerprint; reports; CLI.

Out of scope: distributed execution across machines, GPU metrics, sandboxing beyond
subprocess + temp directory + timeout (no containers).

## Architecture

```mermaid
flowchart LR
    SPEC[spec.py<br/>JSON/TOML → Experiment<br/>validation] --> ENG[engine.py<br/>plan units, tournament,<br/>fingerprint, results JSON]
    ENG --> POOL[executor.py<br/>process pool / threads / serial<br/>timeouts · crash capture · restart]
    POOL --> W[worker.py<br/>python callables: wall, CPU,<br/>tracemalloc peak · commands:<br/>subprocess + OS process stats]
    W --> CHK[checking.py<br/>compare modes · checker fns<br/>custom metrics]
    ENG --> ST[stats.py<br/>median · IQR · bootstrap CI<br/>Mann-Whitney U · Cliff's δ · outliers]
    ENG --> SEL[selection.py<br/>correctness gate · lexicographic /<br/>weighted · Pareto · significance]
    SEL --> REP[report.py<br/>Markdown · HTML + SVG box plots<br/>leaderboard · justification]
    ENG --> CMP[compare.py<br/>re-run comparison]
    CLI[cli.py: run · report · compare · leaderboard · validate] --> ENG & REP & CMP
```

Data flow: the spec is loaded and validated → cases are materialised (inline, JSONL file or
seeded generator) and each input is hashed → the engine creates one *unit* per (candidate,
case) → units run in parallel (process pool for Python callables, threads driving
subprocesses for commands), each unit doing warmup + N timed trials + one untimed memory
pass in its own temp dir → outputs are checked → per-trial records are aggregated per
candidate → selection → results JSON → reports.

### Modules

| Module | Responsibility |
|---|---|
| `spec.py` | `Experiment`, `CandidateSpec`, `BenchmarkSpec`, `MetricSpec`, `SelectionSpec`, `TournamentSpec`; JSON/TOML loading; path resolution; `validate()` |
| `worker.py` | Run one unit: import + call Python callables (fresh deep copy of input per trial, seeded RNG), or run commands (argv templates, stdin/arg/file input, stdout/file output), measure metrics |
| `procstats.py` | Per-child CPU time and peak memory: `os.wait4` on POSIX, Win32 `GetProcessTimes`/`GetProcessMemoryInfo` via ctypes on Windows, optional psutil |
| `executor.py` | Parallel execution with process pool, timeouts that kill and restart the pool, thread and serial modes |
| `checking.py` | Output comparison modes (exact, text, json, float tolerance, unordered), checker callables, custom metric callables |
| `stats.py` | descriptive stats, bootstrap CI, Mann-Whitney U (normal approx., tie correction), Cliff's delta, Tukey/MAD outliers |
| `selection.py` | correctness gate, normalised samples, lexicographic and weighted selection with significance, Pareto front, ranking |
| `engine.py` | orchestration, tournament (successive halving), fingerprint, input hashes, results JSON |
| `compare.py` | compare two results files (re-run comparison) |
| `report.py` | Markdown and HTML reports with inline SVG box plots / bars and the winner justification |
| `cli.py` | `run`, `report`, `compare`, `leaderboard`, `validate` |

## Data formats

**Experiment (JSON or TOML)**

```json
{
  "name": "invoice-parser-shootout", "seed": 7, "trials": 5, "warmup": 1, "timeout": 10,
  "candidates": [
    {"name": "regex", "callable": "parsers:parse_regex", "path": "."},
    {"name": "cli", "command": ["{python}", "parse_cli.py"], "input": "stdin", "output": "json", "path": "."}
  ],
  "benchmark": {"cases_file": "cases.jsonl", "compare": {"mode": "float", "tolerance": 1e-6}},
  "metrics": ["correctness", "wall_time", "peak_memory", {"name": "loc", "function": "m:f", "goal": "min"}],
  "execution": {"mode": "process", "workers": 4},
  "selection": {"correctness_threshold": 1.0, "mode": "lexicographic",
                "objectives": [{"metric": "wall_time", "goal": "min"}], "alpha": 0.05},
  "tournament": {"enabled": false, "rounds": 3, "keep": 0.5}
}
```

**Results JSON**: experiment (resolved spec), fingerprint (python, implementation, platform,
machine, cpu count, hostname hash), seed, input hashes per case, every trial record
(candidate, case, trial, ok, correct, error, metrics, input hash, output hash), per-candidate
summaries (per metric: n, mean, median, stdev, IQR, CI, outliers), selection decision with
justification, tournament log.

## CLI surface

```
irontools-experiment-engine validate EXPERIMENT
irontools-experiment-engine run EXPERIMENT [--out results.json] [--trials N] [--workers N]
                                [--mode process|thread|serial] [--seed N] [--tournament]
                                [--report report.html] [--dry-run] [--json]
irontools-experiment-engine report RESULTS [--format md|html] [--out FILE]
irontools-experiment-engine leaderboard RESULTS [--json]
irontools-experiment-engine compare OLD_RESULTS NEW_RESULTS [--alpha A] [--json]
```

## Phases

### Phase 1 — core model
- [x] spec dataclasses, JSON + TOML (tomllib when available) loading, relative path resolution
- [x] validation with precise error messages (`validate` command)
- [x] benchmark cases: inline, JSONL file, seeded generator `module:function`
- [x] canonical input hashing

### Phase 2 — engines
- [x] worker for Python callables: call conventions (single/args/kwargs), fresh input copy per trial, seeded RNG, wall + CPU time, tracemalloc peak in a separate untimed pass
- [x] worker for external commands: argv templates (`{python}`, `{input}`, `{input_file}`, `{output_file}`, `{workdir}`), stdin/arg/file input, stdout/file output, text/json/lines parsing, no shell
- [x] per-child CPU and peak memory for subprocesses (POSIX wait4, Windows ctypes, optional psutil)
- [x] executor: process pool (spawn), timeouts that kill and restart workers, crash capture, thread and serial modes
- [x] per-candidate/per-case temp working directories
- [x] checking: compare modes, checker callables, custom metrics, output size
- [x] stats: descriptive, bootstrap CI, Mann-Whitney U, Cliff's delta, outliers
- [x] selection: correctness gate, lexicographic + weighted with significance tie-breaking, Pareto front, "statistical tie"
- [x] tournament mode (successive halving)
- [x] reproducibility: fingerprint, input hashes, seed, results JSON, re-run comparison

### Phase 3 — CLI and outputs
- [x] `run`, `report`, `compare`, `leaderboard`, `validate`, `--json`, `--dry-run`
- [x] Markdown report with leaderboard and winner justification
- [x] HTML report with inline SVG box plots and bars

### Phase 4 — tests, examples, docs
- [x] unit tests: spec/validation, stats (against hand-computed values), checking, selection, worker, executor (timeouts, crashes), tournament, compare, reports
- [x] end-to-end CLI tests via `python -m experiment_engine`
- [x] examples: sorting shoot-out, invoice-line parser shoot-out (one buggy), external-command example that works on Windows
- [x] README

## Test strategy

- Statistics checked against hand-computed U statistics, Cliff's delta and quantiles.
- Executor tested with deliberately hanging, crashing (`os._exit`, exceptions) and
  memory-hungry candidates; the run must complete and record each failure.
- Selection tested on synthetic samples where the right answer is known (clear winner,
  tie, correctness-gated loser, lexicographic fall-through to a second objective).
- All three examples run end-to-end in the tests (with reduced trials) and their winners are
  asserted (e.g. the buggy parser is gated out).

## Risks

| Risk | Mitigation |
|---|---|
| Timing noise on shared machines | multiple trials, medians, normalised per-case samples, significance before declaring a winner |
| Hung candidates | parent-side deadlines; pool workers are terminated and the pool restarted |
| Candidates mutating their input | each trial receives a fresh deep copy; input hash recorded per trial |
| tracemalloc slows code | memory is measured in a separate untimed pass |
| Windows lacks `resource` | ctypes Win32 calls, psutil when installed, `None` otherwise |
| Untrusted commands | argv lists only, never `shell=True`, temp cwd, timeout, `--dry-run` |

## Future work

- Remote/distributed workers.
- Adaptive trial counts (stop sampling once the CI separates candidates).
- Hardware performance counters (perf/ETW) — platform-specific, beyond stdlib.
