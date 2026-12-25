# Model Capability Profiler — Build-out Plan

## Goal

Empirically determine which locally hosted model is best for each *kind* of task an agent
performs (math, extraction, classification, code, summarization, instruction following,
reasoning, tool-call formatting), and turn that evidence into a routing table an agent can
use at runtime: `route("code") -> "ollama:qwen2.5-coder:7b"`.

The profiler answers three questions with statistics rather than vibes:

1. *How good* is each model per category (accuracy with bootstrap confidence intervals)?
2. *How fast / costly* is it (latency p50/p95, tokens/sec, failure rate, cost)?
3. *Is model A really better than model B* on this category (paired bootstrap + sign test)?

## Users

- Agent builders choosing which local model to wire into each step of an agent.
- Platform engineers running a fleet of Ollama / llama.cpp / LM Studio / vLLM endpoints who
  want a reproducible benchmark when a new model is released.
- Other IronTools: the Context Optimizer and Skill Compiler can consume the routing table.

## Scope

In scope: providers (Ollama, OpenAI-compatible, deterministic mocks), built-in suites with
programmatic scorers, custom JSONL suites, concurrent runner with retries/timeouts/warmup,
persistent per-item results (JSONL + SQLite), resume, statistics, routing, reports, CLI.

Out of scope: LLM-as-judge scoring (needs a trusted judge model; see Future work), GPU
telemetry, hosted cloud APIs that need authentication beyond a bearer token.

## Architecture

```mermaid
flowchart LR
    subgraph Inputs
        S[suites.py<br/>built-in generators + JSONL loader]
        P[providers.py<br/>Ollama / OpenAI-compat / Mock]
    end
    S --> R[runner.py<br/>concurrency, retries,<br/>timeouts, warmup, resume]
    P --> R
    R --> SC[scorers.py + codeexec.py<br/>exact, regex, numeric, json,<br/>contains, constraints, code-exec]
    SC --> ST[(store.py<br/>results.jsonl + results.db)]
    ST --> M[metrics.py<br/>accuracy, CI, latency, tok/s, cost]
    M --> STATS[stats.py<br/>bootstrap, paired bootstrap, sign test]
    M --> RT[routing.py<br/>Pareto front, weighted choice,<br/>routes.json + route.py]
    M --> REP[report.py<br/>Markdown + HTML/SVG]
    CLI[cli.py] --> R & M & RT & REP
```

Data flow: `suites` yield `Item`s → the `Runner` sends each (model, item) pair to a
`Provider` → the response is scored by the item's scorer → an `ItemResult` is appended to
the `ResultStore` (JSONL + SQLite) immediately, so an interrupted run can be resumed →
`metrics` aggregates results per (model, category) → `routing`, `compare` and `report`
consume the aggregate.

### Modules

| Module | Responsibility |
|---|---|
| `providers.py` | `Provider` protocol, `GenerationResult`, `OllamaProvider`, `OpenAICompatProvider`, `MockProvider`, `parse_model_spec`, `make_provider`, `list_models` |
| `suites.py` | `Item`, `Suite`, eight deterministic built-in suite generators, JSONL load/save, `corrupt()` for mock wrong answers |
| `scorers.py` | scorer registry and implementations, JSON extraction helpers, schema-lite validation |
| `codeexec.py` | extract code from a response and run it against unit tests in a sandboxed subprocess with timeout |
| `runner.py` | `RunConfig`, `Runner` (thread pool, retries with backoff, timeouts, warmup, resume) |
| `store.py` | `ResultStore`: run metadata, JSONL + SQLite persistence, loading |
| `stats.py` | percentiles, bootstrap CI, paired bootstrap, exact sign test |
| `metrics.py` | `CategoryMetrics`, `aggregate`, `CostModel`, `compare_models` |
| `routing.py` | Pareto front, weighted scoring, `RoutingTable`, JSON and Python-helper export |
| `report.py` | Markdown and self-contained HTML (inline SVG bar charts) |
| `cli.py` | `models`, `suites`, `run`, `report`, `route`, `compare` |

## Data formats

**Model spec**: `provider:model[@base_url]`, e.g. `ollama:llama3.1:8b`,
`openai:qwen2.5-7b-instruct@http://localhost:1234`, `mock:atlas-8b`. The provider prefix is
split on the first colon so Ollama tags keep their colons.

**Custom suite JSONL** (one item per line):
```json
{"id": "faq-1", "category": "classification", "prompt": "...", "reference": "billing",
 "scorer": {"type": "normalized_exact", "choices": ["billing", "bug", "other"]}}
```

**Run directory**: `run.json` (config, models, suites, environment, timestamps),
`results.jsonl` (one `ItemResult` per line), `results.db` (SQLite table `results`).

**Routing table JSON**: `{"weights": {...}, "routes": {"math": {"model": ..., "accuracy":
..., "latency_p50_ms": ..., "pareto": [...]}}, "default": ...}`.

## CLI surface

```
irontools-model-profiler models   [--provider ollama|openai|mock] [--base-url URL] [--json]
irontools-model-profiler suites   [--show CATEGORY] [--export FILE] [--json]
irontools-model-profiler run      --model SPEC... [--suite NAME...] [--custom FILE] [--limit N]
                                  [--concurrency N] [--retries N] [--timeout S] [--warmup N]
                                  [--out DIR] [--resume] [--seed N] [--no-exec] [--dry-run] [--json]
irontools-model-profiler report   RUN_DIR [--format md|html|json] [--out FILE]
irontools-model-profiler route    RUN_DIR [--weights quality=1,latency=0.3,cost=0]
                                  [--min-accuracy X] [--out routes.json] [--python route.py] [--json]
irontools-model-profiler compare  RUN_DIR MODEL_A MODEL_B [--category C] [--json]
```

## Phases

### Phase 1 — core model
- [x] `Item` / `Suite` dataclasses, JSONL load/save
- [x] `GenerationResult`, `Provider` protocol, `ProviderError`
- [x] model-spec parsing and provider factory
- [x] scorer registry with exact, normalized exact, regex, numeric tolerance, JSON schema-lite + field match, contains-all/any, constraints, code-exec, custom (`module:function`)

### Phase 2 — engines
- [x] Ollama provider (`/api/tags`, `/api/chat`, `/api/generate`, streaming off) via urllib with timeouts
- [x] OpenAI-compatible provider (`/v1/models`, `/v1/chat/completions`) with optional bearer token
- [x] deterministic mock provider with per-category skill profiles, simulated latency and failure injection
- [x] eight built-in suites (≥ 15 items each, seeded generators where possible) with references that pass and corruptions that fail
- [x] sandboxed code execution (subprocess, `-I`, temp dir, timeout)
- [x] runner: thread-pool concurrency, retries with backoff, per-call timeout, warmup, item limit
- [x] result store: JSONL + SQLite, resume of interrupted runs
- [x] stats: percentile, bootstrap CI, paired bootstrap, exact sign test
- [x] metrics: accuracy + CI, mean score, latency p50/p95, tokens/sec, failure rate, cost model
- [x] routing: Pareto front (quality vs latency), weighted scalarisation, min-accuracy gate, default model

### Phase 3 — CLI and outputs
- [x] `models`, `suites`, `run`, `report`, `route`, `compare` subcommands with `--json`
- [x] Markdown report
- [x] self-contained HTML report with inline SVG bar charts
- [x] routing export: JSON and standalone Python `route(category)` helper module

### Phase 4 — tests, examples, docs
- [x] unit tests for scorers, suites (reference passes / corruption fails), stats, metrics, routing, store, runner
- [x] HTTP client tests against a localhost fake Ollama/OpenAI server
- [x] end-to-end CLI tests via `python -m model_profiler`
- [x] examples: custom suite JSONL, mock profiles, cost model, demo script
- [x] README with quickstart, CLI reference, Python API, architecture

## Test strategy

- Every built-in item is self-checked: its `reference` must score 1.0 and its `corrupt()`
  answer must fail. This guarantees the suites and scorers agree.
- Stats are tested against hand-computed values (sign-test p-values, percentiles) and
  invariants (CI contains the mean; identical samples give p = 1).
- Providers are tested against a `http.server` fake running on `127.0.0.1:0` inside the
  test, exercising the real urllib code paths, error handling and timeouts.
- The runner is tested with mock providers including failure injection (retries) and with a
  simulated interruption followed by `--resume`.
- CLI tests run the real module in a subprocess on a temp directory.

## Risks

| Risk | Mitigation |
|---|---|
| Model-generated code is untrusted | subprocess with `-I`, temp cwd, timeout, `--no-exec` switch |
| Scorers too strict for chatty models | answers are extracted (last number, first JSON object, fenced code, label search) before comparison |
| Small suites give noisy rankings | bootstrap CIs everywhere, routing reports when the winner is not significantly better |
| SQLite from many threads | all persistence happens on the coordinating thread |
| Ollama / OpenAI API drift | tolerant parsing, unknown fields ignored, both `/api/chat` and `/api/generate` supported |

## Future work

- LLM-as-judge scorer for open-ended generation (needs a trusted judge model and calibration).
- Streaming support to measure time-to-first-token.
- GPU/VRAM telemetry per run (platform-specific; would break stdlib-only).
- Adaptive sampling: stop evaluating a model on a category once its CI excludes the leader.
