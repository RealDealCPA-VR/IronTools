# Agent Flight Recorder

**A black box for AI agents: record every decision, tool call, LLM call and state change as IronTrace, then inspect, diff and replay it deterministically.**

![python](https://img.shields.io/badge/python-3.10%2B-blue) ![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen) ![tests](https://img.shields.io/badge/tests-113%20passing-brightgreen) ![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

When an agent misbehaves, the question is always "what did it actually do?". Logs are not
enough: you need the exact tool arguments, the exact prompts and responses, the order of
decisions and the state at each step, and you need to **re-run** that exact sequence after
you change the code.

The Flight Recorder gives you:

- **A recording SDK & 2-line duck-typed wrappers.** `Recorder` is a context manager.
  Decorate tools with `@rec.tool` or `@trace_tool(rec)`, wrap generic LLM callables with
  `rec.wrap_llm`, wrap live OpenAI/Anthropic/Gemini SDK clients with zero extra
  dependencies via `wrap_openai`, `wrap_anthropic`, and `wrap_gemini`, and log `decision` /
  `state` / `observe` events. Each event is written to disk and flushed straight away, so a
  crash still leaves a readable trace. `run_end` gets its status from how the block exits.
- **Zero-code trace importers (`import`).** Convert existing OpenTelemetry GenAI (`otel`),
  OpenAI Chat/Responses (`openai`), Anthropic Messages (`anthropic`), Gemini
  `generateContent` (`gemini`), Claude Code / Codex JSONL (`claude-code`), and LangGraph /
  LangSmith (`langgraph`) logs into validated, redacted IronTrace v1 — with automatic format
  detection (`--format auto`).
- **Secret redaction before write.** API keys (Anthropic, OpenAI, GitHub, AWS, Slack, Google,
  Stripe), bearer tokens, JWTs, private keys, `password=` assignments, credentials in URLs,
  and values under sensitive dict keys. Email redaction is off by default and can be
  turned on.
- **Storage & streaming.** A directory of runs plus a WAL-mode SQLite index (`goal`,
  `status`, `duration`, counts, tokens) supporting filtered queries with `--limit` and
  `--offset` pagination, plus O(1)-memory streaming readers (`iter_events` /
  `iter_run_events`).
- **Deterministic replay ("cassette").** Run the agent again with tools and LLMs served
  from the recording. Any divergence (different tool, args, prompt, extra or missing call)
  is reported with the first diverging `seq`. There is a strict mode and a lenient mode.
- **Analysis.** Aligned run diffs, token/latency/error stats, an indented terminal
  timeline, and a single-file HTML viewer with collapsible spans and no external assets.
- **A validator** for any IronTrace file. It checks the schema, `seq` order,
  `run_start`/`run_end` placement, call pairing and span references.

The Flight Recorder is the reference **producer** of the [IronTrace format](../../docs/IRONTRACE.md).

## Architecture

```mermaid
flowchart LR
    A[Agent code] -->|"@rec.tool / wrap_llm / decision / state"| R[Recorder]
    R --> X[Redactor] --> W[JSONL writer<br/>flush per event] --> F[(run.jsonl)]
    F --> S[RunStore + SQLite index]
    F --> L[loader]
    L --> V[validate]
    L --> D[diff]
    L --> ST[stats]
    L --> T[timeline]
    L --> H[HTML viewer]
    L --> P[Replayer]
    P -->|recorded results| A
```

| Module | Role |
|---|---|
| `trace.py` | IronTrace `Event`/`Run` model, JSON-safe conversion, streaming `iter_events`/`iter_run_events`, tolerant loader |
| `redact.py` | pattern and key-name secret redaction |
| `recorder.py` | `Recorder`, `FakeClock`, `IdFactory`, spans |
| `wrappers.py` | zero-dependency duck-typed SDK wrappers (`wrap_openai`, `wrap_anthropic`, `wrap_gemini`, `trace_tool`) |
| `importers.py` | external trace importers (`auto`, `otel`, `openai`, `anthropic`, `gemini`, `claude-code`, `langgraph`) |
| `storage.py` | `RunStore` (files + SQLite WAL index with `offset` pagination) |
| `replay.py` | `Replayer`, `replay()`, `ReplayReport`, divergence detection |
| `diff.py`, `stats.py`, `timeline.py`, `html.py`, `validate.py` | analysis engines |
| `demo.py` | deterministic invoice agent used by examples and tests |

## Quickstart

Run these from `tools/flight-recorder`. You can `pip install -e .` and use
`irontools-flight-recorder`, or set `PYTHONPATH=src` and use `python -m flight_recorder`:

```bash
export PYTHONPATH=src            # PowerShell: $env:PYTHONPATH="src"

# record the three demo scenarios into a store
python -m flight_recorder record-demo --scenario all --store .flight-recorder
python -m flight_recorder list --store .flight-recorder --limit 10 --offset 0

# import external logs (auto-detects otel, openai, anthropic, gemini, claude-code, langgraph)
python -m flight_recorder import examples/imports/openai_sample.json -o imported-openai.jsonl
python -m flight_recorder import examples/imports/otel_sample.json --format otel --store .flight-recorder

# inspect the bundled sample runs
python -m flight_recorder timeline examples/runs/demo-invoice-failure.jsonl
python -m flight_recorder stats examples/runs/*.jsonl
python -m flight_recorder diff examples/runs/demo-invoice-success.jsonl examples/runs/demo-invoice-variant.jsonl
python -m flight_recorder html examples/runs/demo-invoice-success.jsonl -o timeline.html
python -m flight_recorder validate examples/runs

# deterministic replay: the same agent matches, the "regressed" agent diverges at seq 7
python -m flight_recorder replay-check examples/runs/demo-invoice-success.jsonl --agent flight_recorder.demo:invoice_agent
python -m flight_recorder replay-check examples/runs/demo-invoice-success.jsonl --agent flight_recorder.demo:invoice_agent_reversed

# your own instrumented agent
python examples/demo_agent.py --out runs/weather.jsonl
python -m flight_recorder replay-check runs/weather.jsonl --agent examples/demo_agent.py:agent
```

Sample timeline (`--ascii`):

```text
run demo-invoice-failure  'Total the invoices in a directory and write a report'  agent=invoice-demo  [failure]  452.0ms
|- +   1.0ms  observe  config: 'loaded model config: api_key=[REDACTED:passwor...
|- +   2.0ms  decide   List the invoice directory before reading anything -> list_files
|- +   3.0ms  tool     list_files({"path":"./bad"})  ok  (4.0ms)  -> ["a.json","c.json"]
|- +  10.0ms  state    pending_files: null -> ["a.json","c.json"]
|- +  11.0ms  span     extract_amounts files=2  ERR  (438.0ms)
|  |- +  13.0ms  tool     read_file({"path":"./bad/a.json"})  ok  (3.0ms)  -> '{"amount": "10.00", "currency": "USD", "invoice": "A-100...
|  |- +  20.0ms  llm      demo-llm 'Extract the invoice amount as a plai...  ok  (421.0ms)  -> '10.00' [35/1 tok]
|  |- + 442.0ms  state    amounts: null -> [10.0]
|  `- + 443.0ms  tool     read_file({"path":"./bad/c.json"})  ERR  (3.0ms)  -> ValueError: corrupt invoice file c.json
|     `- + 449.0ms  ERROR    ValueError: corrupt invoice file c.json
`- + 452.0ms  end      run_end failure  ERR  (ValueError: corrupt invoice file c.json)
```

## CLI reference

| Command | Description | Key options |
|---|---|---|
| `record-demo` | Record the deterministic demo agent | `--scenario success\|failure\|variant\|all`, `--out`, `--store` |
| `list` | List indexed runs | `--status`, `--agent`, `--goal`, `--min-duration`, `--errors`, `--order`, `--desc`, `--limit`, `--offset`, `--reindex` |
| `show RUN` | Summary and event listing | `--limit N`, `--all` |
| `timeline RUN` | Indented span tree with offsets and durations | `--ascii`, `--no-outputs`, `--depth N`, `--color` |
| `html RUN` | Self-contained HTML viewer | `-o FILE` |
| `diff A B` | Aligned step diff and run-level changes | `--all`, `--color`, `--exit-code` |
| `stats [RUN...]` | Tokens, latency by tool and model, error rates (default: whole store) | |
| `validate PATH...` | Validate files or directories (exit 1 on errors) | `--strict-types`, `-v` |
| `replay-check RUN` | Replay against an agent function and report divergence (exit 1 if diverged) | `--agent mod:fn\|file.py:fn`, `--lenient`, `--live-fallback`, `--out` |
| `import INPUT` | Convert external agent logs to validated IronTrace v1 (writes stdout unless `-o` or `--store`) | `--format auto\|otel\|openai\|anthropic\|gemini\|claude-code\|langgraph`, `-o/--output FILE`, `--run-id`, `--agent`, `--goal`, `--no-redact`, `--store` |

`RUN` can be a `.jsonl` path, a run id, or a unique run-id prefix in the store. The store is
`--store`, then `$FLIGHT_RECORDER_STORE`, then `./.flight-recorder`. Every data command
accepts `--json`.

## Python API

```python
from flight_recorder import Recorder, RunStore, Redactor, replay, diff_runs, load_run

store = RunStore(".flight-recorder")

def agent(rec, inputs):
    search = rec.tool(my_search, name="search")      # or @rec.tool on a def
    llm = rec.wrap_llm(my_model, model="claude-sonnet-5-6")
    rec.decision("search first", options=["search", "answer"], chosen="search")
    with rec.span("research", query=inputs["q"]):
        hits = search(inputs["q"])
        rec.state("hits", len(hits))
    return llm(f"Answer {inputs['q']} using {hits}")

with Recorder(goal="Answer a question", agent="qa", inputs={"q": "..."}, store=store,
              redactor=Redactor(redact_emails=True)) as rec:
    rec.set_outcome(agent(rec, rec.inputs))

# later: replay without touching the network or the model
report = replay(store.resolve(rec.run_id), agent, mode="strict")
print(report.render())                    # OK, or the first diverging seq
print(diff_runs(load_run(store.resolve(rec.run_id)), report.replay_run).render())
```

Agent functions follow the `agent_fn(recorder, inputs) -> outcome` protocol. The same
function runs under a `Recorder` (live) or a `Replayer` (cassette).

### Duck-typed SDK wrappers (zero third-party dependencies)

Wrap existing SDK clients transparently — original return objects and exceptions pass
through untouched without importing any vendor SDK package:

```python
from flight_recorder import Recorder, wrap_openai, wrap_anthropic, wrap_gemini, trace_tool

with Recorder(goal="Answer billing question", agent="support", path="run.jsonl") as rec:
    openai_client = wrap_openai(my_openai_client, rec)          # chat.completions.create & responses.create
    anthropic_client = wrap_anthropic(my_anthropic_client, rec) # messages.create (incl. thinking & tool_use)
    gemini_client = wrap_gemini(my_gemini_client, rec)          # models.generate_content & generate_content

    @trace_tool(rec, name="lookup_price")
    def lookup_price(sku: str) -> float:
        return 19.99

    price = lookup_price("PRO-1")
```

### Importing external traces & streaming large files

```python
from pathlib import Path

from flight_recorder import (
    RunStore,
    detect_format,
    import_file,
    import_text,
    import_data,
    import_otel,
    import_openai,
    import_anthropic,
    import_gemini,
    import_claude_code,
    import_langgraph,
    iter_events,
    iter_run_events,
)

# Convert external logs (auto-detects otel, openai, anthropic, gemini, claude-code, langgraph)
fmt = detect_format(Path("examples/imports/openai_sample.json"))   # Path reads from disk; str parses JSON/JSONL text
run, resolved_fmt, written = import_file(
    "examples/imports/openai_sample.json", fmt="auto", output="imported.jsonl"
)

# Stream events in O(1) memory (iter_run_events is an alias for iter_events)
for event in iter_events("imported.jsonl", tolerant=True):
    if event.type == "error":
        print(event.seq, event.data)

# Paginate indexed runs in SQLite WAL mode
store = RunStore(".flight-recorder")
page_2 = store.list_runs(status="success", order_by="started", descending=True, limit=25, offset=25)
```

### Replay semantics

| Situation | strict | lenient |
|---|---|---|
| next call matches the recording | served | served |
| same call recorded later / earlier (re-ordered) | `DivergenceError` | served, `out_of_order` |
| same tool, different args / same model, different prompt | `DivergenceError` | recorded result served, `different_args` / `different_prompt` |
| different tool / kind, nothing matches | `DivergenceError` | `--live-fallback` runs the real function, otherwise error |
| call beyond the end of the recording | `DivergenceError` (`extra_call`) | live fallback or error |
| recorded calls never made | `missing_call` | `missing_call` |

Recorded tool failures are raised again during replay, using the original builtin
exception type where possible, so failure paths replay as well. Live arguments go through
the same redactor before comparison, so redacted secrets do not cause false divergences.

## IronTrace output

The recorder writes standard IronTrace v1. Tool calls and LLM calls get a `span_id`.
Events emitted inside a tool, an LLM call or a `rec.span()` block get that span as
`parent_id`. User spans use two extension events: `span_start {name, attrs}` and
`span_end {name, ok, duration_ms}`. The spec says consumers ignore unknown types.
`run_start.data.env` records the Python version, platform and recorder version unless you
pass `capture_env=False`.

## Interoperability

- **Skill Compiler** turns successful recorded runs into reusable skills.
- **Workflow Distiller** reads the `llm_call` events and replaces the deterministic ones
  with code.
- **Exception Engine / Objective Verifier / Context Optimizer** read the same files.
- `examples/runs/*.jsonl` (success, failure and variant of the same task) are the shared
  sample traces other tools copy for their own fixtures.

## Design notes

- **Crash safety.** Each event is a single `write()` of one complete line, followed by a
  flush (and `fsync` if `fsync=True`). The loader drops a partial final line and marks
  the run `truncated`. The test suite kills a recording process with `os._exit` and checks
  the result.
- **Determinism.** `FakeClock` plus `deterministic=True` (sequential ids, hash-based run id)
  produce identical bytes on every run. The tests regenerate the sample runs and compare
  them with the committed files.
- **No double-reporting.** An exception that escapes a tool is recorded once, as a failed
  `tool_result` plus one `error` event. It is not recorded again at run level.
- **Streaming & SQLite WAL mode.** `iter_events()` / `iter_run_events()` stream JSONL
  events line-by-line in O(1) memory (handling UTF-8 BOMs and crash-truncated trailing
  lines). `RunStore` uses `PRAGMA journal_mode=WAL` and `PRAGMA synchronous=NORMAL` with
  composite indexes (`(status, started)`, `(agent, started)`) and `offset`/`limit`
  pagination, and `reindex()` / `index_path()` / `import_run()` scan traces in a single
  streaming pass.
- **Standard library only.** That includes the SQLite index (`sqlite3`) and the HTML
  viewer, which is vanilla JS with JSON embedded safely (`<`, `>`, `&` escaped).
