# Recipe: Cutting Agent Token, Latency & Model Costs

Most production agent spend comes from three avoidable sources: stuffing whole repositories into
prompts, calling an LLM for deterministic sub-steps, and routing easy tasks to expensive frontier
models. IronTools gives you a measurable, offline-verifiable pipeline to eliminate all three.

## Measured impact on bundled workloads

| Optimization lever | IronTools command | Verified baseline result |
|---|---|---|
| **1. Pack only the needed context** | `irontools context-pack` / `context_optimizer` | **0.90 recall at 93% token savings** on the bundled eval suite (vs. 0.64 recall for plain BM25 at the same token budget) |
| **2. Replace deterministic LLM calls** | `irontools optimize-traces` / `workflow_distiller` | **90 / 108 calls (83.3%) replaced**, saving **3,202 tokens**, **28.4 s LLM latency**, and **$0.0037 of $0.0474** on the bundled support traces |
| **3. Distill recurring judgments** | `irontools decision-distiller train` | **90.2% of expense cases automated at 92.5% accuracy** (confidence threshold `0.774`), escalating only low-confidence cases to humans/LLMs |
| **4. Route remaining calls by Pareto frontier** | `irontools model-profiler run` + `route` | Exports a zero-dependency `route(category)` module selecting the fastest/cheapest model per task category |

## Step 1: Shrink prompt context with `context-pack`

Index your repository once and pack only the highest-utility code chunks and dependency neighbors
under a strict token budget using CELF lazy-greedy optimization + multi-level compression:

```bash
irontools context-pack ./my-repo \
  --query "Fix tax rounding bug in invoice settlement" \
  --budget 3000 \
  --format md
```

On the reproducible `--scale medium` benchmark (`91` sources, `270` chunks, `31,765` raw tokens),
`context-optimizer` packs a `2,400`-token context window in **~173 ms** (**92.8% token savings**,
**~184,000 tok/s**).

## Step 2: Eliminate deterministic LLM calls from recorded traces

Record production runs with `flight-recorder` (or import them via `irontools-flight-recorder import`),
then run the unified optimization pipeline:

```bash
irontools optimize-traces .irontools/traces/ \
  --prices tools/workflow-distiller/examples/prices.json \
  --out-dir .irontools/artifacts/optimized \
  --format md
```

To try it immediately on the bundled support-triage traces:

```bash
irontools workflow-distiller analyze tools/workflow-distiller/examples/traces/support/train \
  --prices tools/workflow-distiller/examples/prices.json

# Distill to a standalone Python module and verify on held-out runs
irontools workflow-distiller distill tools/workflow-distiller/examples/traces/support/train \
  --prices tools/workflow-distiller/examples/prices.json \
  -o build/support_distilled

irontools workflow-distiller verify tools/workflow-distiller/examples/traces/support/holdout \
  --plan build/support_distilled/plan.json
```

`workflow-distiller` tests nine verified synthesizers (constant, lookup, arithmetic, regex
extraction, JSON projection, keyword classification, template filling, case/date transforms, and
sort/dedupe) with leave-one-out confidence gating—any call site that cannot be replaced safely
stays routed to your LLM fallback.

## Step 3: Turn repeated multi-step runs into compiled skills

When an agent repeats the same tool sequence across inputs, compile the successful runs into a
parameterized, tested Python skill:

```bash
irontools skill-compiler compile tools/skill-compiler/examples/traces/invoice -o build/invoice_skill
```

## Step 4: Pick the cheapest accurate model for the calls you keep

Profile local (Ollama / llama.cpp / vLLM) and hosted (`openai://`, `anthropic://`, `gemini://`)
models across the 8 built-in benchmark suites (143 items) and export a Pareto routing table:

```bash
irontools model-profiler run \
  -m ollama://qwen2.5:7b \
  -m openai://gpt-4o-mini \
  -m anthropic://claude-sonnet-4-20250514 \
  --out runs/profile

irontools model-profiler route runs/profile --python build/model_router.py
```

## Step 5: Track your own throughput & savings reproducibly

Run the offline benchmark harness at any time to measure indexing, trace validation, context
packing, and distillation throughput on your hardware:

```bash
python benchmarks/run_benchmarks.py --scale medium --markdown
```

See [benchmarks/README.md](../../benchmarks/README.md) for reference measurements and methodology.
