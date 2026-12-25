# Model Capability Profiler

> Find out which local model is actually best at each kind of task — with confidence intervals, significance tests and a routing table your agent can import.

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Agents built on local models usually pick one model for everything. In practice a small fast
model is perfect for classification and tool-call formatting, while a bigger model is only
worth its latency on multi-step reasoning and code. The profiler measures that empirically:

- runs **eight built-in benchmark suites** (math, structured extraction, classification,
  execution-checked code, summarization, instruction following, reasoning, tool-call
  formatting — 15–20 items each) plus your own JSONL suites,
- against built-in stdlib HTTP live providers — **OpenAI** (`openai://`), **Anthropic**
  (`anthropic://`), **Gemini** (`gemini://`), **Ollama** (`ollama://` / `ollama:`), and any
  **OpenAI-compatible** local server (llama.cpp, LM Studio, vLLM) — as well as deterministic
  **mock** models,
- scores every answer with a programmatic scorer (exact, normalized, regex, numeric
  tolerance, JSON schema + fields, contains-all/any, format constraints, code execution,
  custom),
- reports accuracy with **bootstrap CIs**, latency p50/p95, tokens/s, failure rate and cost,
- tells you whether model A is **significantly** better than model B (paired bootstrap +
  exact sign test),
- and emits a **routing table** (best model per category, Pareto front on quality vs latency,
  configurable weights) as JSON and as a dependency-free Python `route(category)` module.

Everything is standard-library Python; results are persisted per item (JSONL + SQLite) so an
interrupted run resumes exactly where it stopped.

## Architecture

```mermaid
flowchart LR
    S[suites<br/>built-in + JSONL] --> R[runner<br/>concurrency · retries · timeouts<br/>warmup · resume]
    P[providers<br/>Ollama · OpenAI · Anthropic<br/>Gemini · Mock] --> R
    R --> SC[scorers<br/>+ sandboxed code exec]
    SC --> ST[(results.jsonl<br/>results.db)]
    ST --> M[metrics + stats<br/>accuracy CI · p50/p95 · tok/s · cost]
    M --> RT[routing<br/>Pareto · weights → routes.json / route.py]
    M --> REP[reports<br/>Markdown · HTML+SVG]
    M --> CMP[compare<br/>paired bootstrap · sign test]
```

## Quickstart

From the repository root (no install needed; or `pip install -e tools/model-profiler`):

```bash
cd tools/model-profiler/src

# 1. What would run? (3 mock models x all 8 suites)
python -m model_profiler run -m mock:swift-3b -m mock:atlas-8b -m mock:sage-14b --dry-run

# 2. Run it (deterministic, ~10 s; code items are executed in a sandboxed subprocess)
python -m model_profiler run -m mock:swift-3b -m mock:atlas-8b -m mock:sage-14b --out ../runs/demo

# 3. Is the big model really better?
python -m model_profiler compare ../runs/demo mock:sage-14b mock:swift-3b

# 4. Best model per category, latency-aware, exported for your agent
python -m model_profiler route ../runs/demo --weights quality=1,latency=0.2 \
    --out ../runs/demo/routes.json --python ../runs/demo/route_table.py

# 5. Reports
python -m model_profiler report ../runs/demo --format html --out ../runs/demo/report.html \
    --cost ../examples/costs.json
```

Against real local or cloud models (stdlib HTTP only, zero SDK dependencies):

```bash
# Local Ollama (uses $OLLAMA_HOST or http://localhost:11434)
python -m model_profiler models --provider ollama
python -m model_profiler run -m ollama://llama3.1:8b -m ollama://qwen2.5:7b --suite math,code,tool_call \
    --concurrency 2 --timeout 120 --out ../runs/local

# Local OpenAI-compatible server (LM Studio, llama.cpp, vLLM)
python -m model_profiler run -m "openai:qwen2.5-7b-instruct@http://localhost:1234" --out ../runs/lmstudio

# Live cloud APIs (reads OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY)
python -m model_profiler run \
    -m openai://gpt-4o-mini \
    -m anthropic://claude-3-5-sonnet-20241022 \
    -m gemini://gemini-2.0-flash \
    --suite math,reasoning --out ../runs/cloud
```

Custom suites and mock profiles:

```bash
python -m model_profiler run -m mock:careful-2b -m mock:flaky-7b \
    --mock-profiles ../examples/mock_profiles.json --custom ../examples/custom_suite.jsonl --out ../runs/support
```

`python examples/demo.py [out-dir]` shows the same flow through the Python API.

## CLI reference

| Command | Purpose | Key options |
|---|---|---|
| `models` | List models on a provider | `--provider ollama\|openai\|anthropic\|gemini\|mock`, `--base-url`, `--api-key`, `--timeout`, `--mock-profiles`, `--json` |
| `suites` | List / show / export suites | `--suite`, `--show NAME`, `--export FILE`, `--custom FILE`, `--seed`, `--json` |
| `run` | Benchmark models | `-m SPEC` (repeatable, comma-separated ok), `--suite`, `--custom`, `--limit`, `--concurrency`, `--retries`, `--backoff`, `--timeout`, `--warmup`, `--seed`, `--max-tokens`, `--no-exec`, `--exec-timeout`, `--out`, `--resume`, `--max-calls`, `--mock-profiles`, `--ollama-url`, `--openai-url`, `--anthropic-url`, `--gemini-url`, `--api-key`, `--dry-run`, `--json` |
| `report` | Markdown / HTML / JSON report | `--format md\|html\|json`, `--out`, `--cost FILE`, `--weights`, `--min-accuracy` |
| `route` | Routing table | `--weights quality=1,latency=0.2,cost=0`, `--min-accuracy`, `--cost`, `--out routes.json`, `--python route.py`, `--category C`, `--json` |
| `compare` | Paired significance test | `RUN_DIR MODEL_A MODEL_B`, `--category`, `--metric passed\|score`, `--json` |

**Built-in stdlib HTTP live providers & model specs.** Specs accept either `provider://model[@base_url]`
or `provider:model[@base_url]`:

| Spec | Provider class | Default endpoint | Environment variables |
|---|---|---|---|
| `openai://<model>` | `OpenAIProvider` | `https://api.openai.com/v1` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| `openai:<model>[@url]` (aliases `lmstudio:`, `llamacpp:`, `llama.cpp:`, `vllm:`, `openai-compat:`) | `OpenAICompatProvider` | `http://localhost:8080` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| `anthropic://<model>` | `AnthropicProvider` | `https://api.anthropic.com` | `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` |
| `gemini://<model>` | `GeminiProvider` | `https://generativelanguage.googleapis.com` | `GEMINI_API_KEY`, `GEMINI_BASE_URL` |
| `ollama://<model>` / `ollama:<model>` | `OllamaProvider` | `http://localhost:11434` | `OLLAMA_HOST` |
| `mock:<model>` | `MockProvider` | deterministic offline simulator | — |

CLI overrides (`--api-key`, `--ollama-url`, `--openai-url`, `--anthropic-url`, `--gemini-url`,
or `$IRONTOOLS_API_KEY`) take precedence when provided. API keys are never written to
`run.json`, Gemini sends its key via the `x-goog-api-key` header (never in the URL query
string), HTTP 3xx redirects are blocked, localhost requests bypass proxies, and secrets are
scrubbed from error messages.

**Run directory**: `run.json` (config, environment, status), `results.jsonl` (one record per
model × item, flushed as it arrives), `results.db` (SQLite `results` table for ad-hoc SQL).

**Custom suite JSONL** — one item per line:

```json
{"id": "faq-1", "category": "support", "prompt": "...", "reference": "shipping",
 "scorer": {"type": "normalized_exact", "choices": ["billing", "shipping", "technical"]}}
```

Scorer types: `exact`, `normalized_exact` (`choices` to pick a label out of chatty text),
`regex` (`pattern`, `flags`, `match_reference`), `numeric` (`tolerance`, `rel_tolerance`),
`json` (`schema` JSON-Schema subset, `fields`, `strict`), `contains_all` (`keywords` with
`a|b` alternatives, `threshold`, `max_words`), `contains_any`, `constraints` (word counts,
bullets, lines, sentences, upper/lower case, JSON-only with keys, starts/ends with,
includes/excludes, no commas, regex), `code_exec` (`entry`, `tests`, `timeout`) and `custom`
(`function: "module:func"`, optional `path`).

## Python API

```python
from model_profiler import run_benchmark, aggregate, compare_models, build_routing_table, Weights

summary = run_benchmark(["mock:swift-3b", "mock:sage-14b"], suites=["reasoning", "tool_call"],
                        out="runs/api", concurrency=8)
metrics = aggregate(summary.results)                       # {(model, category): CategoryMetrics}
print(metrics[("mock:sage-14b", "reasoning")].accuracy)

cmp = compare_models(summary.results, "mock:sage-14b", "mock:swift-3b")
print(cmp["reasoning"].verdict("sage", "swift"))           # "sage is significantly better"

table = build_routing_table(metrics, weights=Weights(quality=1, latency=0.3), results=summary.results)
table.route("tool_call")                                    # -> "mock:swift-3b"
table.save_python("route_table.py")                         # standalone route(category) helper
```

Build a live stdlib HTTP provider directly with `make_provider("openai://gpt-4o-mini")`
(or instantiate `OpenAIProvider`, `AnthropicProvider`, `GeminiProvider`, `OllamaProvider`,
or `OpenAICompatProvider`), plug in any custom backend by implementing the `Provider`
protocol (`generate(prompt, *, system, timeout, max_tokens, temperature, context) ->
GenerationResult`), or wrap a function with `FunctionProvider`. Register extra scorers with
`@register_scorer("name")`.

## Interoperability with other IronTools

- **Context Optimizer / Skill Compiler / agents**: import the generated `route_table.py`
  (or read `routes.json`) to send each step to the model that is best for its category.
- **Agent Flight Recorder**: IronTrace `llm_call` events carry `model`, `latency_ms`,
  `tokens_in/out`; their prompts can be exported into a custom JSONL suite to profile models
  on your own production traffic.
- **Parallel Experiment Engine**: the profiler answers "which model?"; the experiment engine
  answers "which implementation?" — both use the same paired, significance-first philosophy.

## Design notes

- **Self-checking suites.** Every built-in item ships a reference answer that its scorer must
  accept and a corrupted answer it must reject; the test suite enforces both for all 143 items.
- **Deterministic mocks.** A mock model answers correctly when `sha256(seed, model, item) <
  skill[category]`, and simulates latency from tokens — no sleeping, so demos and tests are
  fast and reproducible.
- **One model at a time.** Models run sequentially (items of one model concurrently) so a
  model being loaded into VRAM never inflates another model's latency.
- **Resume is exact.** Results are flushed per item; `--resume` skips (model, item) pairs that
  completed and retries those that errored. A truncated final JSONL line is ignored.
- **Untrusted code.** Generated code runs with `python -I` in a fresh temp directory with a
  minimal environment and a timeout; `--no-exec` disables execution entirely.
- **Statistics, not anecdotes.** Accuracy CIs are percentile bootstraps; model comparisons
  are paired on shared items (paired bootstrap of the mean difference plus an exact two-sided
  sign test); the routing table flags winners whose lead is not significant.
