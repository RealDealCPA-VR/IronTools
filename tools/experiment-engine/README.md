# Parallel Experiment Engine

> Run competing implementations against identical benchmarks, in parallel and in isolation, and pick the objectively superior one — or honestly report a statistical tie.

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

When an agent (or a team) produces three versions of a function, "which one is better?" is
usually answered with one timing run and a gut feeling. The experiment engine answers it
properly:

- **Identical inputs** — every case input is hashed; each trial gets a fresh deep copy and the
  worker re-hashes what the candidate actually received.
- **Isolation** — Python callables run in a spawned process pool, each unit in its own temp
  directory; external commands run as subprocesses (never via a shell). Crashes
  (`os._exit`, segfaults) and hangs are captured per trial without killing the run.
- **Measurement** — correctness, wall time, CPU time, peak memory (tracemalloc for
  callables, in a separate untimed pass; per-child OS counters for commands: `wait4` on
  POSIX, Win32 `GetProcessTimes`/`GetProcessMemoryInfo` on Windows), output size, and your
  own metric functions.
- **Statistics** (stdlib only) — median/IQR, bootstrap CIs, Mann-Whitney U, Cliff's delta,
  Tukey/MAD outliers, all on per-case-normalised samples so small and large cases mix fairly.
- **Selection** — correctness gate first, then lexicographic or weighted objectives; a
  winner is declared only when it is *significantly* better, otherwise the result is a
  "statistical tie". Pareto front and a plain-English justification are included.
- **Tournaments** — successive halving drops the worst candidates after cheap early rounds.
- **Reproducibility & CI gates** — environment fingerprint, seed, input hashes and every
  trial in one results JSON; `gate` enforces correctness/winner policies in CI, `compare`
  detects real regressions across re-runs, and `run`, `compare`, `gate`, and `report` emit
  `text`, `json`, `md`, `sarif` (2.1.0), `junit`, and `github-summary` (plus self-contained
  `html` on `report`).

## Architecture

```mermaid
flowchart LR
    SPEC[experiment.json / .toml] --> V[spec + validate]
    V --> ENG[engine<br/>units = candidate x case<br/>tournament rounds]
    ENG --> EX[executor<br/>process pool · threads · serial<br/>deadlines · crash isolation]
    EX --> W[worker<br/>fresh input copy · seeded RNG<br/>wall/CPU · tracemalloc · procstats]
    W --> CHK[checking<br/>compare modes · checker fn<br/>custom metrics]
    ENG --> SEL[selection<br/>gate · lexicographic/weighted<br/>Mann-Whitney · Cliff's δ · Pareto]
    SEL --> RES[(results.json<br/>fingerprint · hashes · trials)]
    RES --> REP[report / gate<br/>text · md · HTML · JSON<br/>SARIF · JUnit · GH Summary]
    RES --> CMP[compare<br/>re-run regressions]
```

## Quickstart

```bash
cd tools/experiment-engine/src

# Is the definition sane? (imports candidates and builds the cases)
python -m experiment_engine validate ../examples/invoice_parser/experiment.json

# Three invoice-line parsers, one buggy: the gate removes it before speed is considered
python -m experiment_engine run ../examples/invoice_parser/experiment.json \
    --out ../runs/invoice.json --report ../runs/invoice.html

# Five sorting algorithms, as a successive-halving tournament
python -m experiment_engine run ../examples/sorting/experiment.json --tournament \
    --out ../runs/sorting.json --report ../runs/sorting.md

# In-process functions vs external commands (stdin and file input) — works on Windows too
python -m experiment_engine run ../examples/external_command/experiment.json --out ../runs/wordfreq.json

# Leaderboard, reports, CI gates, and a re-run comparison
python -m experiment_engine leaderboard ../runs/sorting.json
python -m experiment_engine report ../runs/invoice.json --format html --out ../runs/invoice2.html
python -m experiment_engine report ../runs/invoice.json --format sarif --out ../runs/invoice.sarif
python -m experiment_engine gate ../runs/sorting.json --require-winner --format github-summary
python -m experiment_engine run ../examples/sorting/experiment.json --out ../runs/sorting2.json -q
python -m experiment_engine compare ../runs/sorting.json ../runs/sorting2.json --format junit --out ../runs/compare.xml
```

Typical output (sorting):

```
 #  candidate       status                 correct      wall Σ  relative    peak mem
 1  builtin_sorted  WINNER                  100.0%    206.2 µs     0.05x    24.0 KiB
 2  heap_sort       eligible                100.0%     1.24 ms     0.34x    24.7 KiB
 ...
On wall_time (min), builtin_sorted leads with 206.2 µs total of per-case medians.
  builtin_sorted is significantly better than heap_sort (4.39x lower median, Mann-Whitney p=4.45e-19, Cliff's δ=-0.80 large).
```

## Experiment definition

```json
{
  "name": "invoice-line-parser-shootout",
  "seed": 7, "trials": 15, "warmup": 2, "timeout": 5,
  "candidates": [
    {"name": "regex", "callable": "parsers:parse_regex"},
    {"name": "cli", "command": ["{python}", "{candidate_dir}/parse.py", "--file", "{input_file}"],
     "input": "file", "parse": "json"}
  ],
  "benchmark": {"cases_file": "cases.jsonl", "compare": {"mode": "float", "tolerance": 0.005}},
  "metrics": ["correctness", "wall_time", "cpu_time", "peak_memory", "output_size",
              {"name": "description_chars", "function": "metrics:description_chars", "goal": "max"}],
  "execution": {"mode": "process", "workers": 4},
  "selection": {"correctness_threshold": 1.0, "mode": "lexicographic",
                "objectives": [{"metric": "wall_time", "goal": "min"}, {"metric": "peak_memory"}],
                "alpha": 0.05, "min_effect": 0.147},
  "tournament": {"enabled": false, "rounds": 3, "keep": 0.5}
}
```

| Field | Meaning |
|---|---|
| `candidates[].callable` | `module:function` importable from `path`/`paths` (default: the experiment's folder); `call`: `single` (`f(input)`), `args` (`f(*input)`), `kwargs` (`f(**input)`) |
| `candidates[].command` | argv list (or a string split with shlex). Placeholders: `{python}` (current interpreter), `{input}`, `{input_file}`, `{output_file}`, `{workdir}`, `{case_id}`, `{candidate_dir}`. `input`: `stdin`/`arg`/`file`/`none`; `output`: `stdout`/`file`; `parse`: `text`/`json`/`lines`; `env` extra variables (`XE_SEED`, `XE_CASE` are always set) |
| `benchmark` | `cases` (inline `{id, input, expected}`), `cases_file` (JSONL or JSON list), `generator` (`module:function(seed, **generator_args)`); `compare` mode `exact`/`text`/`json`/`float`(+`tolerance`)/`unordered`/`none`; optional `checker` `module:function(input, output, expected) -> bool | (bool, msg) | score` |
| `metrics` | built-ins `correctness`, `wall_time`, `cpu_time`, `peak_memory`, `output_size`; custom `{name, function: module:function(input, output, expected) -> float, goal}` |
| `selection` | `correctness_threshold` (fraction of trials), `mode` `lexicographic`/`weighted`, `objectives` (`metric`, `goal`, `weight`), `alpha`, `min_effect` (minimum \|Cliff's δ\|) |
| `execution` | `mode` `process`/`thread`/`serial`, `workers`, `measure_memory`, `keep_workdirs`, `grace` |
| `tournament` | successive halving: `rounds`, `keep` fraction per round, `min_survivors` |

TOML works too (Python 3.11+): the same keys, `[[candidates]]` tables.

## CLI reference

| Command | Purpose | Key options |
|---|---|---|
| `validate EXP` | check a definition (imports candidates, builds cases) | `--shallow`, `--json` |
| `run EXP` | run, save results, print leaderboard + justification | `--out`, `--report x.html\|x.md\|x.sarif\|x.xml`, `--format text\|json\|md\|sarif\|junit\|github-summary`, `--trials`, `--warmup`, `--seed`, `--workers`, `--timeout`, `--mode`, `--tournament`, `--keep-workdirs`, `--dry-run`, `--quiet`, `--json` |
| `report RESULTS` | render Markdown, HTML (SVG box plots), or CI-native report | `--format text\|json\|md\|html\|sarif\|junit\|github-summary`, `--json`, `--out` |
| `gate RESULTS` | CI gate on correctness, input integrity, and winner status (exit `0` pass, `1` fail, `2` load error) | `--require-winner`, `--fail-on-gated`, `--candidate NAME`, `--format text\|json\|md\|sarif\|junit\|github-summary`, `--json`, `--out` |
| `leaderboard RESULTS` | ranked table | `--json` |
| `compare OLD NEW` | re-run comparison: regressions/improvements, env changes, input mismatches | `--alpha`, `--min-effect`, `--min-change`, `--fail-on-regression` (exit 3), `--format text\|json\|md\|sarif\|junit\|github-summary`, `--out`, `--json` |

## Python API

```python
from experiment_engine import (
    load_experiment, Engine, render, render_html, render_gate, render_compare, compare_results,
)

exp = load_experiment("examples/sorting/experiment.json")
exp.trials = 9
exp.tournament.enabled = True
results = Engine(exp, progress=lambda unit, done, total: None).run()

decision = results["decision"]
print(decision["status"], decision["winner"], decision["tied"])
print(decision["justification"])
open("sorting.html", "w", encoding="utf-8").write(render_html(results))
sarif = render(results, "sarif")                   # text|json|md|html|sarif|junit|github-summary
gate_md = render_gate(results, "github-summary", passed=(decision["status"] == "winner"), reasons=[])
```

Lower-level pieces are importable on their own: `stats.mann_whitney_u`,
`stats.cliffs_delta`, `selection.select(records, candidates, SelectionSpec(...))`,
`Executor("process", workers=4).run(payloads)`.

## How selection works

1. **Gate** — a candidate must be correct on at least `correctness_threshold` of all trials
   (crashes and timeouts count as incorrect).
2. **Normalise** — each trial value is divided by the median of its case across the gated
   candidates (1.0 = typical; 0.5 = twice as fast on that case).
3. **Choose** — *lexicographic*: for each objective keep the best plus everything not
   significantly worse (Mann-Whitney p ≥ α or |δ| < `min_effect`); *weighted*: per-trial
   composite cost `Σ wᵢ·costᵢ / Σ wᵢ`. One survivor → **winner**; several → **statistical tie**.
4. **Explain** — the justification lists the gate exclusions (with the first failing case),
   each comparison's ratio, p-value and effect size, and the Pareto front.

## Interoperability with other IronTools

- **Skill Compiler / agents**: an agent that generates several candidate implementations
  can write an experiment JSON and let the engine choose; `--json` output is machine-readable.
- **Model Capability Profiler**: the same "significance before verdict" philosophy for
  models instead of implementations; both produce JSON consumable by dashboards.
- **Environment Cloner**: run the same experiment in two cloned environments and use
  `compare` (it reports fingerprint differences) to see whether the environment matters.

## Design notes and caveats

- Units are interleaved in a seeded random order so no candidate systematically runs during
  a noisier phase; use `--workers 1` for the most precise timings.
- A unit's deadline is `timeout × (warmup + trials + 1) + grace`; on expiry the pool's
  workers are killed and restarted and the other in-flight units are resubmitted. Python
  callables in `thread`/`serial` mode cannot be pre-empted (timeouts are flagged afterwards).
- On Windows `process_time` ticks every 15.6 ms, so CPU times of microsecond-scale functions
  read as 0; prefer `wall_time` objectives there.
- If `{python}` is a virtualenv launcher on Windows, command memory/CPU are measured for the
  launcher process; use the base interpreter path for exact numbers.
- Only run experiments whose candidates you trust: isolation is a subprocess + temp dir +
  timeout, not a security sandbox. `validate --shallow` executes nothing; `run --dry-run`
  runs no candidate (it only imports a case generator, if one is configured).
