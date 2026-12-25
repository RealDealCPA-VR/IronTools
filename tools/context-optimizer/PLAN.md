# Context Optimizer — Build-out Plan

## Goal

Given a task description, a pool of candidate context (source files and directories, docs,
chat history, tool outputs, logs, IronTrace runs) and a token budget, produce the **smallest
packed context that is sufficient for the task**: the right chunks, at the right level of detail,
with provenance, a manifest that explains every inclusion and exclusion, and an evaluation
harness that measures how well a strategy recovers gold-required context and how many tokens it
saves.

## Users

- **Agents and agent frameworks** that must fit repository/doc/chat context into a model window.
- **Engineers** tuning retrieval for coding agents, who need recall/precision/savings numbers.
- **Other IronTools**: consumes IronTrace runs (Flight Recorder), code (Code Indexer outputs),
  compiled bundles (Knowledge Compiler).

## Scope

In scope: candidate loading for files/dirs/markdown/chat JSON/tool outputs/logs/IronTrace;
code-aware chunking; token estimation; multi-signal scoring; dependency closure and companions;
MinHash near-duplicate elimination; budgeted lazy-greedy submodular selection with per-chunk
compression levels; "minimum sufficient" stopping; packed markdown + manifest JSON + exclusion
explanations; evaluation harness with strategy comparison; oracle delta-debugging minimiser.
Out of scope: calling an LLM, learned rankers, embeddings beyond the stdlib (future work).

## Architecture

```mermaid
flowchart LR
  T[task] --> SC
  P[candidate pool<br/>files, dirs, docs, chat,<br/>tool outputs, logs, IronTrace] --> L[loaders]
  L --> CH[chunkers<br/>python ast, brace/blank-line,<br/>markdown headings, chat turns,<br/>log windows, trace spans]
  CH --> TK[token estimator]
  CH --> SC[scoring<br/>BM25, identifier overlap,<br/>explicit mentions, recency,<br/>type priors]
  SC --> DEP[dependency closure<br/>+ companions]
  DEP --> RD[MinHash near-dup<br/>elimination]
  RD --> SEL[lazy-greedy submodular<br/>selection under budget<br/>x compression levels]
  SEL --> PK[packer: markdown with provenance]
  SEL --> MF[manifest JSON + explanations]
  SEL --> EV[eval harness / oracle ddmin]
```

### Modules (`src/context_optimizer/`)

| Module | Responsibility |
|---|---|
| `model.py` | `Source`, `Chunk`, `ScoredChunk`, `Selection`, `Decision` dataclasses |
| `textutil.py` | identifier-aware tokenizer, stemming, stopwords, mention extraction |
| `tokens.py` | `TokenEstimator` protocol, heuristic estimator, lazy `tiktoken` estimator |
| `sources.py` | loading candidates: files, directories, chat JSON, tool outputs, logs, IronTrace JSONL |
| `chunking.py` | Python `ast` chunker (functions/classes/methods with their imports), brace/blank-line chunker, markdown sections, chat turns, log windows, trace spans |
| `compress.py` | compression levels: full → strip comments/docstrings → signatures only → summary line |
| `scoring.py` | BM25, identifier overlap, explicit mentions, recency, type priors, dependency propagation |
| `dedup.py` | word-shingle MinHash with LSH banding, near-duplicate clusters |
| `select.py` | budgeted lazy-greedy submodular selection, companions, minimum-sufficient mode |
| `pack.py` | packed markdown with provenance headers, manifest JSON, exclusion explanation |
| `evaluate.py` | dataset loading, strategies (full, bm25, random, optimizer), metrics, tables |
| `oracle.py` | delta-debugging minimal sufficient subset with a judge callable |
| `optimizer.py` | façade wiring everything: `optimize(task, sources, budget, ...)` |
| `cli.py` | argparse CLI |

## Data formats

- **Chunk ids** are stable: `path#L10-42` (or `path#turn-3`, `trace:run#seq-4-9`).
- **Manifest JSON** (`context-optimizer/manifest`, v1): task, budget, tokens used, strategy,
  `included[]` (id, source, kind, lines, level, tokens, score, score breakdown, reasons),
  `excluded[]` (id, tokens, score, reason), totals and savings.
- **Eval dataset JSON**: `{"tasks": [{"id", "task", "sources": [...], "budget", "gold": [...]}]}`
  where gold entries are chunk ids, `path::symbol`, `path:START-END`, or `path#heading`.
- Chat history: a JSON list of `{role, content}` or `{"messages": [...]}`. Tool outputs: JSON
  `{tool, output}` objects or lists of them; `.log` files are logs. IronTrace: JSONL per docs/IRONTRACE.md.

## CLI surface

`irontools-context-optimizer` / `python -m context_optimizer`:
`select`, `pack`, `explain`, `eval`, `chunk`, `tokens` (all data commands support `--json`).

## Phases

### Phase 1 — core model and text
- [ ] Dataclasses for sources, chunks, decisions and selections with stable ids
- [ ] Identifier-aware tokenizer (camelCase/snake_case/digits), stemming, stopwords, mention extraction
- [ ] Token estimation: heuristic estimator + optional lazily-imported tiktoken

### Phase 2 — engines
- [ ] Loaders: files, directories (with ignores), markdown/rst/text docs, chat JSON, tool-output JSON, logs, IronTrace JSONL
- [ ] Python chunker: functions, classes (split into methods when large) with the imports they use, module header
- [ ] Brace/blank-line chunker for other languages; markdown heading sections; chat turns; log windows; trace spans
- [ ] Compression levels with per-language implementations (strip comments/docstrings, signatures-only with `...`, summary line)
- [ ] Scoring: BM25, identifier overlap, explicit mentions (paths, file names, symbols), recency, type priors, score breakdown
- [ ] Dependency closure: callee/import propagation and required companions (class header for methods, definitions of used names)
- [ ] MinHash/shingle near-duplicate elimination with LSH banding
- [ ] Lazy-greedy submodular selection (coverage with diminishing returns) under budget, choosing a compression level per chunk
- [ ] Minimum-sufficient mode (stop when marginal gain < threshold)
- [ ] Packer (markdown with file/line provenance), manifest JSON, exclusion explanations
- [ ] Evaluation harness: recall, precision, tokens, savings; strategies full / bm25 / random / optimizer; comparison table
- [ ] Oracle mode: delta-debugging minimal sufficient subset with a judge callable

### Phase 3 — CLI
- [ ] `select`, `pack`, `explain`, `eval`, `chunk`, `tokens` with `--json`

### Phase 4 — tests, examples, docs
- [ ] `examples/`: sample codebase, docs, chat history, tool output, log, IronTrace run, tasks with gold labels
- [ ] Unit tests for every engine; end-to-end CLI tests via `python -m context_optimizer`
- [ ] README with quickstart, CLI reference, Python API, interop, design notes

## Test strategy

- Chunkers on inline sources (nested classes, decorators, async, JS braces in strings, markdown
  heading levels, chat formats, IronTrace).
- Compression levels are monotone in tokens and keep signatures; Python output of level 1/2 parses.
- Scoring: explicit mentions dominate; BM25 ranks the obviously relevant chunk first.
- Selection never exceeds the budget; companions are included; min-sufficient mode uses fewer
  tokens than budget-filling mode; near-duplicates are excluded with a reason.
- Evaluation: on the example dataset the optimizer has higher recall than bm25/random at the same
  budget and saves tokens versus full context; numbers are deterministic (seeded random).
- Oracle ddmin returns a 1-minimal subset for a synthetic judge.
- CLI via subprocess with temp output files cleaned up.

## Risks

- **Heuristic token counts** differ from real tokenizers → estimator is pluggable; tiktoken used
  when installed; budgets leave a safety margin option.
- **Relevance without embeddings** can miss paraphrases → synonyms + identifier splitting +
  dependency closure; strategies are measurable with the eval harness.
- **Compression can drop needed detail** → levels are chosen only when the full chunk does not
  fit or adds little; the manifest records the level so a caller can re-request.

## Future work

- Embedding-based relevance via a provider protocol.
- Using a Code Indexer database directly for cross-file call graphs.
- Learned weight tuning from eval datasets.
