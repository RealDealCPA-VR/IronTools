# Context Optimizer

**Give a model the smallest context that is still enough: the right chunks, at the right level of detail, with provenance and an explanation for every choice.**

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Agents either stuff the whole repository into the prompt (slow, expensive, and the important part
drowns) or retrieve a few "similar" snippets (and miss the callee, the config section or the log
line that actually explains the bug). The context optimizer takes a **task**, a **pool of
candidates** — source files and directories, docs, chat history, tool outputs, logs and IronTrace
runs — and a **token budget**, and returns a packed context that covers the task:

- **Code-aware chunking.** Python is split with `ast` into a module header, functions and classes
  (large classes into a class header plus one chunk per method, the header being a *required
  companion*), each carrying the import lines it needs. Other languages use a brace/blank-line
  chunker that ignores braces in strings, comments and template literals. Markdown and
  reStructuredText split by heading sections (with heading paths), chat history by turns, logs into
  windows that keep an incident and its traceback together, tool outputs per call, IronTrace runs
  per span.
- **Multi-signal relevance** with a breakdown for every chunk: BM25 over identifier-aware terms
  (`formatCurrency` → `format currency`, stemming, abbreviations, synonyms), identifier overlap with
  what a chunk *defines*, explicit mentions of files and symbols in the task, recency, type priors,
  error evidence when the task reports a problem, and **dependency closure** — what a relevant
  chunk calls or imports inherits part of its score.
- **Redundancy elimination**: word-shingle MinHash with LSH banding drops near-duplicates
  (copied modules, vendored files, repeated log blocks) and says which chunk was kept.
- **Budgeted submodular selection**: lazy greedy (CELF) maximises query-term coverage with
  diminishing returns plus relevance, under the token budget, choosing a **compression level per
  chunk** — `full` → `stripped` (comments/docstrings removed) → `signatures` (bodies elided with
  `...`) → `summary` (one line) — and spending leftover budget on upgrades.
- **Minimum-sufficient mode** stops as soon as the marginal gain falls below a threshold, instead
  of filling the budget.
- **Outputs**: packed markdown with `path:Lstart-end` provenance headings grouped per source, a
  manifest JSON (included chunks, level, tokens, score breakdown, reasons) and a readable
  explanation of every exclusion.
- **Evaluation harness**: datasets of tasks with gold-required chunks → recall, precision, tokens,
  savings; compares `optimizer`, `bm25`, `random` (seeded) and `full`; an **oracle mode** runs delta
  debugging (ddmin) with any sufficiency judge to find a 1-minimal sufficient subset.

```mermaid
flowchart LR
  T[task] --> SC
  P[candidate pool<br/>files, dirs, docs, chat,<br/>tool outputs, logs, IronTrace] --> L[loaders]
  L --> CH[chunkers<br/>python ast · braces · headings<br/>turns · log windows · spans]
  CH --> SC[scoring<br/>BM25 · identifiers · mentions<br/>recency · priors · evidence]
  SC --> DEP[dependency closure<br/>+ companions]
  DEP --> RD[MinHash near-dup<br/>elimination]
  RD --> SEL[CELF lazy greedy<br/>budget × compression levels]
  SEL --> PK[packed markdown<br/>with provenance]
  SEL --> MF[manifest JSON<br/>+ explanations]
  SEL --> EV[eval harness<br/>+ ddmin oracle]
```

## Quickstart

No dependencies beyond Python 3.10+ (`tiktoken` is used for exact counts only if you ask for it).
From `tools/context-optimizer/`:

```bash
pip install -e .                      # optional: installs the irontools-context-optimizer command
export PYTHONPATH=src                 # or use the installed command instead of python -m

# what would an agent need to fix this bug? (pool: code, docs, chat, logs, tool output, a trace)
python -m context_optimizer select "Fix the bug where the coupon discount is applied after tax in Invoice.total" \
    examples/project --base examples/project --budget 900

# write the packed context and its manifest
python -m context_optimizer pack "Why are overdue payment reminders not being sent? The log shows SMTP timeouts." \
    examples/project --base examples/project -b 900 -o context.md --manifest manifest.json

# stop at diminishing returns instead of filling the budget
python -m context_optimizer pack "How do I configure the default tax region?" examples/project -b 2000 --mode minimal

# why was each chunk included or left out?
python -m context_optimizer explain "How do I configure the default tax region?" examples/project -b 500

# compare strategies on the labelled example tasks (+ the ddmin oracle lower bound)
python -m context_optimizer eval examples/tasks.json --per-task --oracle

# inspect chunking and compression levels, count tokens
python -m context_optimizer chunk examples/project/billing/notify.py --show signatures
python -m context_optimizer tokens examples/project
```

Evaluation on `examples/tasks.json` (6 tasks, pool of ~10k tokens, budgets 500–900):

```text
| strategy  | recall | precision | avg tokens | savings | perfect |
|-----------|--------|-----------|------------|---------|---------|
| optimizer | 0.92   | 0.55      | 712        | 93%     | 4/6     |
| bm25      | 0.64   | 0.40      | 702        | 93%     | 1/6     |
| random    | 0.06   | 0.02      | 714        | 93%     | 0/6     |
| full      | 1.00   | 0.04      | 10251      | 0%      | 6/6     |
```

With `--mode minimal` the optimizer keeps recall 0.92 at 668 tokens on average. Recall gives full
credit for a gold chunk packed at `full`/`stripped` level and half credit at `signatures`.

## CLI reference

`select`, `pack` and `explain` take `TASK SOURCE...` (or `--task-file FILE SOURCE...`) and share:

| Option | Meaning |
|---|---|
| `-b/--budget N` | token budget (default 4000) |
| `--mode budget\|minimal` | fill the budget while it helps, or stop at diminishing returns |
| `--threshold X` | minimal mode: stop when marginal gain < X × the first pick's gain (default 0.1) |
| `--strategy optimizer\|bm25\|random\|full` | selection strategy (baselines for comparison) |
| `--levels full,stripped,signatures,summary` | allowed compression levels |
| `--weights k=v,...` | scoring weights: `bm25`, `identifiers`, `mentions`, `recency`, `prior`, `evidence`, `dependency`, `dependency_hops`, `prior.<kind>` |
| `--min-relevance X` | ignore chunks below X × the best score (default 0.08) |
| `--no-dedup`, `--dedup-threshold X` | near-duplicate handling (default Jaccard 0.7) |
| `--stdin-source NAME` | add stdin as one more source (e.g. a tool output) |
| `--estimator heuristic\|chars[:N]\|tiktoken\|auto` | token counting |
| `--max-chunk-tokens N` | split classes/sections larger than this (default 350) |
| `--base DIR`, `--exclude GLOB` | path display base, files to skip |

| Command | Output |
|---|---|
| `select` | selected chunks with level, tokens, score and main reason (`--json`: manifest) |
| `pack` | packed markdown (`-o FILE`, `--manifest FILE`, `--no-header`, `--json`) |
| `explain` | included/excluded chunks with reasons (`--json`) |
| `eval DATASET` | strategy comparison table (`--strategies`, `--mode`, `--budget`, `--task-id`, `--oracle`, `--per-task`, `--seed`, `--json`) |
| `chunk SOURCE...` | chunks with token counts per level (`--show LEVEL`, `--json`) |
| `tokens [SOURCE...\|-]` | token estimates per file or for stdin (`--json`) |

Exit codes: `0` success, `2` usage errors (missing sources, unknown strategy or weight).

**Dataset format** (`eval`): `{"sources": [...], "budget": N, "tasks": [{"id", "task", "gold": [...],
"budget"?, "sources"?, "mode"?}]}` with paths relative to the dataset file. Gold entries are chunk ids
(`traces/run1.jsonl#seq-2-3`), `path::Symbol.method`, `path:START-END` line ranges, `path#Heading`
or a bare `path`.

**Inputs**: `.py`, JS/TS and other code; `.md`/`.rst`/`.txt` docs; chat history as JSON (`[{role,
content}]` or `{"messages": [...]}`, content may be a list of text parts) or JSONL; tool outputs as
JSON objects/lists with `tool` + `output`; `.log` files; IronTrace `.jsonl` / `.ndjson` runs
(detected by sniffing the file head; large >1 MB IronTrace files stream directly without hitting
the 1 MB cap applied to regular files).

## Python API

```python
from context_optimizer import ContextOptimizer, Weights, source_from_text

co = ContextOptimizer()                                   # heuristic tokens, default weights
pool = co.chunk(co.load(["examples/project"], base="examples/project"))
pool += co.chunk([source_from_text(captured_stdout, "pytest-output.txt", kind="tool_output")])

sel = co.optimize("Fix the bug where the coupon discount is applied after tax in Invoice.total",
                  pool, budget=900, mode="budget")        # or mode="minimal"
print(sel.tokens_used, f"{sel.savings:.0%} saved", sel.included_ids)
prompt_context = co.pack(sel)                             # markdown with provenance
manifest = co.manifest(sel)                               # JSON-serialisable dict
print(co.explain(sel))
```

Oracle minimisation with your own judge (for example "the model's patch passes the tests"):

```python
from context_optimizer.oracle import minimal_sufficient

def judge(chunks) -> bool:
    return run_agent_and_tests(context=chunks)            # your sufficiency check

smallest = minimal_sufficient(pool, judge, start=sel.chunks)   # 1-minimal sufficient subset
```

Plug in exact token counts with `ContextOptimizer(estimator=get_estimator("tiktoken"))`, or any
object with `name` and `count(text) -> int`.

### Streaming & bounded IronTrace JSONL ingestion

Regular files larger than `MAX_BYTES` (1 MB) are skipped, but IronTrace `.jsonl` / `.ndjson`
files bypass the 1 MB limit automatically by sniffing only the first 4 KB and streaming events
with bounded memory (`MAX_TRACE_BYTES = 50_000_000`, `MAX_TRACE_EVENTS = 10_000`):

```python
from context_optimizer import iter_jsonl_file, load_trace_events, load_file

# Stream any JSONL file line-by-line (UTF-8 BOM safe, tolerates crash-truncated trailing lines)
for record in iter_jsonl_file("large_trace.jsonl", max_bytes=50_000_000):
    ...

# Bounded retention for >1 MB IronTrace files: keeps run_start, priority error / failed
# tool_result events, and the most recent tail events up to max_events in original order
events = load_trace_events("large_trace.jsonl", max_events=10_000, max_bytes=50_000_000)

# Or load directly as a Context Optimizer Source with custom bounds
src = load_file("large_trace.jsonl", max_trace_events=5_000, max_trace_bytes=20_000_000)
```

## Interoperability with other IronTools

- **IronTrace** runs from the Agent Flight Recorder are first-class sources: spans become chunks,
  failed tool results and `error` events count as evidence for problem reports, and traces over
  1 MB stream with bounded memory (`iter_jsonl_file` / `load_trace_events`) while retaining
  `run_start`, error/failed-tool evidence, and recent tail events.
- **Code Indexer**: `code-indexer search --json` / `callees --json` point at the files and symbols
  worth adding to the pool; the optimizer then decides what fits.
- **Knowledge Compiler** bundles and docs can be packed alongside code; the manifest format is
  stable (`context-optimizer/manifest`, version 1) for other tools to consume.

## Design notes

- **Objective.** `F(S) = Σ_t w_t (1 − Π_{c∈S}(1 − p_ct φ_c)) + Σ_{c∈S} r_c² φ_c`: idf-weighted,
  synonym-expanded query terms with saturating per-chunk coverage `p_ct = tf/(tf+1)` (diminishing
  returns), plus sharpened relevance; `φ` is the fidelity of the chosen level (1, 0.92, 0.55, 0.2).
  CELF runs cost-benefit and plain-gain lazy greedy and keeps the better one (the classic
  budgeted-submodular guarantee). Costs include provenance headings, per-source headers, needed
  import lines and required companions; after packing, a repair step guarantees the budget.
- **Dependencies, not just similarity.** Code chunks record the names they define and use
  (parameters and locals excluded). Relevance flows to definitions of used names for two hops;
  duplicates are removed *before* propagation so a copied module cannot steal half the credit.
- **Compression never grows text**, Python output at `stripped`/`signatures` stays parseable, and
  each level is computed per language (Python `ast`; brace depth for C-like code; first sentences
  for docs; error lines for logs, tool outputs and traces).
- **Deterministic**: no randomness except the seeded `random` baseline; ties break on pool order;
  the default token estimator is a dependency-free heuristic (tiktoken never loads unless asked,
  so nothing touches the network).
- **Honest evaluation**: baselines get the same budget and packing overhead; `full` reports the
  cost of sending everything; the ddmin oracle shows how far any strategy is from the minimum.
