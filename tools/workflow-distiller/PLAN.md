# Workflow Distiller — Build-out Plan

## Goal

Look at completed agent workflows (IronTrace runs), find LLM calls that are actually
doing deterministic work (arithmetic, extraction, reformatting, classification on
keywords, template filling, sorting, constant answers, lookups), synthesize plain Python
that reproduces them, **verify** that code against every observed example, and emit a
distilled workflow: deterministic functions plus a router that falls back to the LLM
for everything else. Report the token, latency and cost savings.

## Users

- **Teams running agents in production** who pay per token for calls that could be a regex.
- **Agent developers** who want a measured "what can be code?" report before refactoring.
- **Other IronTools**: Flight Recorder traces in; Skill Compiler skills can route their
  `llm` steps through the distilled router.

## Scope

In scope: llm_call collection, call-site clustering and prompt template induction,
nine synthesizer families with verification, accuracy/confidence/savings scoring, a
configurable price table, code generation (self-contained module + router with LLM
fallback), markdown report, JSON plan, held-out verification, CLI. Out of scope:
training ML models, calling a real LLM, rewriting the agent's own source code.

## Architecture

```mermaid
flowchart TD
    T[(IronTrace runs)] --> C[trace.py<br/>collect llm_calls]
    C --> K[templates.py<br/>cluster call-sites,<br/>induce prompt templates + slots]
    K --> S[synthesizers.py<br/>propose candidates]
    S --> E[evaluate.py<br/>accuracy · LOO · confidence]
    E --> P[planner.py<br/>replace / keep + reason]
    P --> $[pricing.py<br/>tokens · latency · cost]
    P --> G[codegen.py<br/>distilled module + router]
    P --> R[report.py<br/>markdown]
    P --> J[(plan.json)]
    J --> V[verify.py<br/>held-out traces]
    G --> V
    RT[runtime.py<br/>stdlib-only apply functions] --> S
    RT --> G
```

### Modules (`src/workflow_distiller/`)

| Module | Responsibility |
|---|---|
| `trace.py` | stand-alone IronTrace reader; `LLMExample` extraction; message-list prompts flattened |
| `templates.py` | tokenizer, progressive token alignment → `Template` (fixed text + named slots, anchored regex), call-site clustering |
| `runtime.py` | stand-alone apply functions for every synthesizer (selectors, number parsing/formatting, dates, case, JSON paths, regex, sorting); embedded verbatim in generated modules so analysis and emitted code share semantics |
| `synthesizers.py` | constant, lookup table, arithmetic (+ number formatting), extraction (regex learning), JSON (get / project / pluck / reformat), classification (keyword decision list), template filling, case/format/date transforms, sort/dedupe |
| `evaluate.py` | response normalisation modes, accuracy, leave-one-out generalisation, confidence |
| `pricing.py` | price table (defaults + JSON override), per-site and total savings |
| `planner.py` | orchestration → `Plan` (per call-site decision, reason, best + ranked candidates, savings) |
| `codegen.py` | distilled Python module: runtime + per-site functions + `CALL_SITES` + `route()` + `DistilledLLM` |
| `report.py` | markdown report with per-site table, before/after totals |
| `verify.py` | replay held-out traces through the plan or the generated module; agreement per site |
| `cli.py` | analyze / distill / report / verify |

## Data formats

- **Input**: IronTrace v1 `llm_call` events (`prompt` string or message list, `response`,
  tokens, latency, model). Optional `data.call_site` names a site explicitly.
- **Candidate spec** (JSON): `{"kind": "arithmetic", "op": "percent_of", "source": {...}, "format": {...}}`
  — evaluated by `runtime.apply(spec, prompt, slots)`.
- **plan.json**: `{version, settings, prices, call_sites: [{id, name, model, template, slots,
  n_examples, runs, decision, reason, best, candidates, savings}], totals: {before, after, saved}}`.
- **Price table** JSON: `{"model-name": {"input": usd_per_1M, "output": usd_per_1M}, "default": {...}}`.

## CLI surface (`irontools-workflow-distiller` / `python -m workflow_distiller`)

| Command | Purpose |
|---|---|
| `analyze TRACES...` | call-sites, templates, best candidate, decision (no files written) |
| `distill TRACES... -o DIR` | write `distilled_workflow.py`, `report.md`, `plan.json` |
| `report PLAN` | render the markdown report from a plan |
| `verify TRACES... --plan PLAN \| --module FILE` | agreement on held-out traces |

`--json` on all data commands; `--threshold`, `--min-confidence`, `--min-examples`,
`--prices`, `--normalize` tune decisions.

## Phases

### Phase 1 — core model
- [x] `trace.py` llm_call collection, prompt flattening
- [x] `templates.py` tokenizer, template induction (slots, regex, names), clustering
- [x] `runtime.py` selectors, numbers, formatting, JSON paths, dates, case, sorting, apply()

### Phase 2 — synthesizers and evaluation
- [x] constant + lookup table
- [x] arithmetic (sum, difference, product, ratio, percent-of, percent change, mean, min, max, count, value) with learned output format
- [x] extraction with learned regex (context anchors + value shape)
- [x] JSON: field get, projection/renaming, pluck, reformat with learned serialisation style
- [x] classification: keyword decision list, accuracy + leave-one-out
- [x] template filling over slot values (with case variants)
- [x] case/format transforms incl. date and number reformatting
- [x] sort / dedupe of lists (JSON or delimited)
- [x] `evaluate.py` accuracy, LOO, confidence; `pricing.py` savings with configurable prices
- [x] `planner.py` decisions with reasons (threshold, confidence, min examples)

### Phase 3 — outputs and CLI
- [x] `codegen.py` self-contained module with router + LLM fallback + stats
- [x] `report.py` markdown (per-site table, savings totals, before/after)
- [x] `verify.py` held-out agreement via plan or generated module
- [x] `cli.py` analyze / distill / report / verify

### Phase 4 — tests, examples, docs
- [x] unit tests per synthesizer and for templates/runtime/pricing; end-to-end CLI tests
- [x] examples: support-desk traces (training + held-out) mixing replaceable and genuinely-LLM calls, invoice traces, price table, generator script, generated outputs
- [x] README

## Test strategy

- Every synthesizer: positive case (finds the rule, 100% accuracy), negative case (free
  text → no candidate or < threshold), and generated-code parity (the emitted module
  returns the same outputs as the in-process candidate).
- Templates: slot induction on varying prompts, regex round-trip, naming, clustering of
  interleaved call-sites.
- Planner: replaced vs kept with explicit reasons; threshold/confidence knobs.
- Verify: held-out traces agree; a tampered plan disagrees and the CLI exits non-zero.
- CLI end-to-end via `subprocess` and `sys.executable -m workflow_distiller`.

## Risks

| Risk | Mitigation |
|---|---|
| Overfitting (lookup/classification memorise training data) | leave-one-out generalisation folded into confidence; lookups abstain on unseen keys → LLM fallback |
| Mis-clustered call-sites | model must match; templates must keep enough fixed text; explicit `call_site` honoured |
| Emitted code diverging from analysed behaviour | runtime source embedded verbatim; parity tests |
| Slot boundaries splitting values | number-aware tokenizer; short literals between slots merged |

## Future work

- Learning multi-step programs (e.g. extraction followed by arithmetic) by composing synthesizers.
- Embedding-based clustering for paraphrased prompts.
- Continuous mode: shadow-run distilled functions next to the LLM in production and promote on agreement.
- Semantic classification (embedding/nearest-neighbour) for labels that depend on meaning rather than keywords —
  deliberately left to the LLM in this version; keyword rules are verified, embeddings would need a model.

## Status

All phases complete: 104 tests (unit + subprocess CLI end-to-end) pass in ~6 s. Nothing from the scope was cut.
