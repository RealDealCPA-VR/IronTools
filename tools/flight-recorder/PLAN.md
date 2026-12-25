# Agent Flight Recorder — Build-out Plan

## Goal

Give every agent a "black box": record decisions, tool calls, LLM calls, state changes
and outcomes as an [IronTrace](../../docs/IRONTRACE.md) file while the agent runs, then
let engineers **inspect**, **diff**, **replay deterministically** and **debug** those runs
after the fact. The Flight Recorder is the reference *producer* of IronTrace, so its
output must be exemplary: schema-valid, crash-safe, redacted, deterministic when asked.

## Users

- **Agent developers** who want to see what their agent actually did, step by step.
- **Reliability engineers** who need to reproduce a failure offline (replay cassette) and
  find the first point where a new build diverges from a known-good run.
- **Downstream IronTools** (Skill Compiler, Workflow Distiller, Exception Engine, Objective
  Verifier, Context Optimizer) which consume IronTrace files.

## Scope

In scope: a recording SDK, secret redaction, run storage with a SQLite index, deterministic
replay with divergence detection, run diff, statistics, terminal and HTML timelines, a
validator, a CLI and sample runs. Out of scope: hosted collection servers, OpenTelemetry
export, live streaming dashboards (see Future work).

## Architecture

```mermaid
flowchart LR
    A[Agent code] -->|"@rec.tool / rec.wrap_llm / rec.decision / rec.state"| R[Recorder]
    R --> X[Redactor]
    X --> W[JSONL writer<br/>flush per event]
    W --> F[(run.jsonl)]
    F --> S[RunStore<br/>SQLite index]
    F --> L[trace loader]
    L --> V[Validator]
    L --> D[Diff]
    L --> ST[Stats]
    L --> T[Timeline text]
    L --> H[HTML viewer]
    L --> P[Replayer / cassette]
    P -->|serves recorded results| A
    S --> CLI
    V & D & ST & T & H & P --> CLI[CLI]
```

### Modules (`src/flight_recorder/`)

| Module | Responsibility |
|---|---|
| `trace.py` | IronTrace constants, `Event`/`Run` model, JSON-safe conversion, load/dump helpers, tolerant loading of truncated files |
| `redact.py` | `Redactor`: regex rules for API keys, bearer tokens, passwords, private keys, JWTs, emails (configurable); key-name based redaction for dict payloads |
| `recorder.py` | `Recorder` context manager: incremental crash-safe writer, spans (`span_id`/`parent_id`), `tool` decorator, `wrap_llm`, `decision`, `state`, `observe`, `error`, run_end inference |
| `storage.py` | `RunStore`: directory of runs + SQLite index (run_id, goal, agent, status, duration, counts, tokens) with query/filter and reindex |
| `replay.py` | `Replayer` (a Recorder whose tools/LLMs are served from a recording), strict + lenient modes, `Divergence`, `ReplayReport` |
| `diff.py` | aligned event diff (SequenceMatcher on event signatures), field-level changes, outcome/status diff |
| `stats.py` | token totals by model, latency by tool (mean/p50/p95/max), error rate, per-type counts; multi-run aggregation |
| `timeline.py` | span tree builder + indented terminal rendering with durations and offsets |
| `html.py` | self-contained HTML timeline (inline CSS/JS, collapsible spans, filters, search, waterfall bars) |
| `validate.py` | schema + ordering validator returning errors/warnings |
| `demo.py` | deterministic demo "invoice agent", fake filesystem, fake LLM, fake clock; produces sample runs |
| `cli.py` | argparse CLI |

### Data flow

1. Agent code calls the SDK. Each SDK call builds an event, the redactor scrubs it, and the
   writer appends one JSON line and flushes (optionally `fsync`s) immediately, so a crash
   leaves a valid prefix of the run.
2. On context exit, `run_end` is written with a status inferred from the exception (none →
   `success`, `KeyboardInterrupt`/`SystemExit` → `aborted`, anything else → `failure`), and
   the run is indexed in the `RunStore` if one is attached.
3. Readers load the JSONL into a `Run` (tolerating a truncated final line) and feed the
   analysis engines.

## Data formats

- **IronTrace v1** exactly as specified in `docs/IRONTRACE.md`.
- Extension event types (allowed by the spec: consumers ignore unknown types):
  `span_start` `{name, attrs}` and `span_end` `{name, ok, duration_ms}` for user-defined
  nested spans. Their `span_id` is the parent of everything emitted inside the span.
- `run_start.data.env` records `python`, `platform`, `recorder` version.
- Store index: `index.sqlite` table `runs(run_id PK, path, goal, agent, status, started,
  ended, duration_ms, n_events, n_tool_calls, n_llm_calls, n_errors, tokens_in, tokens_out)`.

## CLI surface (`irontools-flight-recorder` / `python -m flight_recorder`)

| Command | Purpose |
|---|---|
| `record-demo` | run the demo agent (`--scenario success|failure|variant`) into a file or store |
| `list` | list runs in a store (filters: status, agent, goal substring, min duration) |
| `show` | run summary + event listing |
| `timeline` | indented span tree with durations |
| `html` | write the self-contained HTML viewer |
| `diff` | aligned diff of two runs |
| `stats` | token/latency/error statistics for one or many runs |
| `validate` | validate IronTrace files (exit 1 on errors) |
| `replay-check` | replay a recorded run against an agent function, report divergence |

All data-producing commands accept `--json`.

## Phases

### Phase 1 — core model
- [x] `trace.py`: event model, JSON-safe conversion, loader (tolerant of truncated tail), writer
- [x] `redact.py`: pattern + key-name redaction, configurable rules, email toggle
- [x] `recorder.py`: Recorder context manager, crash-safe incremental writes
- [x] `@rec.tool` decorator (bare and with name), latency, exceptions → `tool_result(ok=false)` + `error`
- [x] `rec.wrap_llm` (str or dict returns, token estimation), `decision`, `state` (before/after tracking), `observe`, `error`
- [x] nested spans via `rec.span()` and tool-inside-tool parenting
- [x] run_end status inference from exceptions; explicit `set_outcome` / `fail`

### Phase 2 — engines
- [x] `storage.py`: RunStore with SQLite index, query/filter, reindex, import
- [x] `replay.py`: Replayer cassette, strict + lenient modes, first divergence seq, recorded-error replay
- [x] `diff.py`: aligned event diff, field-level changes, outcome diff
- [x] `stats.py`: per-run and aggregate stats
- [x] `validate.py`: schema, seq ordering, run_start/run_end, call_id pairing, parent references

### Phase 3 — CLI and outputs
- [x] `timeline.py`: tree + text rendering
- [x] `html.py`: self-contained viewer (no external assets)
- [x] `cli.py`: all nine commands with `--json`
- [x] `demo.py`: deterministic demo agent + scenarios

### Phase 4 — tests, examples, docs
- [x] unit tests per engine, end-to-end CLI tests via subprocess
- [x] `examples/`: demo agent script, three sample runs (success, failure, variant), regeneration script
- [x] README with quickstart, CLI reference, API example, interop notes

## Test strategy

- Deterministic clock + id factory make recorded files byte-for-byte reproducible; a test
  regenerates the sample runs and compares them with the committed examples.
- Unit tests for each engine use in-memory recorders or `tmp_path`.
- Crash safety: a subprocess that records then `os._exit(1)`s mid-run; the file must load
  as a valid prefix.
- Replay: identical agent → zero divergences; modified agent → first divergence at the
  expected seq in strict (raises) and lenient (continues) modes.
- CLI tests run `python -m flight_recorder` via `subprocess` with `sys.executable`.

## Risks

| Risk | Mitigation |
|---|---|
| Non-JSON tool args/outputs | `to_jsonable` converts paths, sets, bytes, dataclasses, objects (`repr`) |
| Redaction changes args so replay comparison fails | replay redacts live args with the same redactor before comparing |
| Secrets in keys we don't know about | key-name rules (`password`, `token`, `secret`, `api_key`, ...) plus value patterns |
| Large outputs bloat traces | `max_field_chars` truncation option |
| Concurrent writers | one file per run; SQLite index writes are short transactions |

## Future work

- OpenTelemetry/OTLP exporter and importer.
- Async (`async def`) tool and LLM wrappers.
- Live tail (`follow`) mode for in-progress runs.
- Compression (`.jsonl.gz`) for archived runs.
