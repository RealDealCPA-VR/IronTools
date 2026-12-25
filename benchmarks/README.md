# IronTools Reproducible Scale Benchmarks

Offline, deterministic, stdlib-only benchmarks measuring real end-to-end throughput and latency
across four core IronTools subsystems.

## Quickstart

```bash
# Fast CI-grade run (~0.6s)
python benchmarks/run_benchmarks.py --scale small

# Larger workload (~2.5s)
python benchmarks/run_benchmarks.py --scale medium

# Machine-readable JSON or Markdown table output
python benchmarks/run_benchmarks.py --scale small --json
python benchmarks/run_benchmarks.py --scale medium --markdown
```

Every workload is synthesized deterministically inside a temporary directory and cleaned up on
exit—no network access, no third-party dependencies, and zero files written to the repository
unless `--out <path>` is passed.

## What is measured

| Benchmark | Tool | Metrics captured |
|---|---|---|
| **code_indexer** | [Semantic Code Indexer](../tools/code-indexer) | Cold Python + TypeScript AST/token indexing (`files/s`, `symbols/s`, `index_ms`) and hybrid BM25F + vector search latency (`avg_search_ms`, `p95_search_ms`) |
| **flight_recorder** | [Agent Flight Recorder](../tools/flight-recorder) | Crash-safe IronTrace JSONL recording (`write_events_per_sec`), full schema & pairing validation (`validate_events_per_sec`), and loading (`load_events_per_sec`) |
| **context_optimizer** | [Context Optimizer](../tools/context-optimizer) | Multi-signal scoring, MinHash deduplication, and CELF lazy-greedy budget packing (`avg_pack_ms`, `p95_pack_ms`, `tokens_per_sec`, `token_savings_pct`) |
| **workflow_distiller** | [Workflow Distiller](../tools/workflow-distiller) | Call-site template induction, 9-synthesizer verification, and standalone Python module generation (`analyze_ms`, `codegen_ms`, `calls_per_sec`, `call_savings_pct`) |

## Reference measurements

Measured offline with Python 3.13.5 on Windows 11 (x86_64, 24 logical CPUs):

### `--scale small` (~0.6 s total)

| Benchmark | Workload | Primary throughput | Latency | Quality / Savings |
|---|---|---:|---:|---|
| **code-indexer** | 40 files, 196 symbols, 12 queries | 774.4 files/s (3,794 sym/s) | index 51.7 ms · search 7.79 ms avg | 120 hits |
| **flight-recorder** | 502 IronTrace events (97,942 B) | write 20,386 ev/s · validate 100,809 ev/s | write 24.6 ms · validate 5.0 ms | valid=True |
| **context-optimizer** | 29 sources, 84 chunks (9,628 tok) | 198,492 tok/s | 48.5 ms avg (53.5 ms p95) | 88.2% saved (1,138 / 9,628 tok) |
| **workflow-distiller** | 12 traces, 72 LLM calls (6 sites) | 2,726 calls/s | analyze 26.4 ms · codegen 0.5 ms | 5/6 sites (83.3% calls) |

### `--scale medium` (~2.5 s total)

| Benchmark | Workload | Primary throughput | Latency | Quality / Savings |
|---|---|---:|---:|---|
| **code-indexer** | 150 files, 772 symbols, 25 queries | 751.0 files/s (3,865 sym/s) | index 199.8 ms · search 27.39 ms avg | 250 hits |
| **flight-recorder** | 2,502 IronTrace events (492,624 B) | write 27,241 ev/s · validate 188,064 ev/s | write 91.8 ms · validate 13.3 ms | valid=True |
| **context-optimizer** | 91 sources, 270 chunks (31,765 tok) | 184,039 tok/s | 172.6 ms avg (193.8 ms p95) | 92.8% saved (2,298 / 31,765 tok) |
| **workflow-distiller** | 36 traces, 216 LLM calls (6 sites) | 3,510 calls/s | analyze 61.5 ms · codegen 0.7 ms | 5/6 sites (83.3% calls) |

## Reproducing in CI

The `repo-checks` job in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs
`python benchmarks/run_benchmarks.py --scale small --json` on every push and pull request, and
[`tests/test_benchmarks_and_schema.py`](../tests/test_benchmarks_and_schema.py) verifies the JSON
and Markdown outputs as part of the root test suite.
