# Synthetic Scenario Generator — Build-out Plan

> Generates realistic edge cases to stress-test agents and business systems.

## Goal

Agents and business systems usually break on the inputs nobody thought to write down: Feb 29,
a vendor that invoices twice, a bank transfer with transposed digits, an emoji in a name field,
a prompt that politely asks the agent to ignore its instructions. Scenario Generator produces
these inputs on purpose. All of it is seeded and reproducible, contains no real PII, and is
labelled with the expected outcome, so a test knows the right answer. It then runs the scenarios
against a target, records failures and shrinks failing inputs to minimal reproductions.

## Users

- **Agent builders** who need adversarial, multilingual, ambiguous and malformed prompts with
  expected behaviours.
- **Finance / ops engineers** who need realistic AP/AR/bank/payroll/expense/inventory data
  with known anomalies to test detectors and reconciliation logic.
- **API / data engineers** who want schema-driven boundary and fuzz inputs.

## Scope

In scope: JSON-Schema-subset generation (valid baselines plus targeted edge cases), six business
packs with labelled anomalies, persona-based prompt scenarios, pairwise (t-wise) combinatorial
coverage implemented from scratch, mutation fuzzing, a runner for Python callables and stdin/stdout
commands with timeouts, oracles and delta-debugging minimization, and JSONL/CSV/JSON output.

Out of scope: full JSON Schema (e.g. `if/then/else`, `dependentSchemas`), stateful/sequence
fuzzing, coverage-guided fuzzing.

## Architecture

```mermaid
flowchart LR
    S[JSON Schema] --> SC[schema.py<br/>refs · validate · regex gen]
    SC --> V[values.py<br/>valid records]
    SC --> E[edge.py<br/>boundaries · unicode · injection · dates · money]
    B[business.py<br/>6 packs · labelled anomalies] --> OUT
    P[prompts.py<br/>personas × variants] --> OUT
    PW[pairwise.py<br/>greedy t-wise + constraints] --> OUT
    M[mutate.py<br/>mutation operators] --> OUT
    V --> OUT[(scenarios<br/>JSONL · CSV · JSON)]
    E --> OUT
    OUT --> R[runner.py<br/>callable / command · timeouts · oracles]
    R --> DD[ddmin minimizer]
    R --> REP[results.jsonl + report.md]
```

| Module | Responsibility |
|---|---|
| `synth.py` | seeded RNG helpers, stable sub-streams, synthetic names/companies/addresses (no real PII) |
| `schema.py` | schema loading, local `$ref`, subset validator, regex-pattern string generator |
| `values.py` | valid value/record generation for every supported type and format |
| `edge.py` | targeted edge-case catalogue with `expect: valid/invalid` labels |
| `business.py` | AP, AR, bank reconciliation, payroll, expenses, orders/inventory packs |
| `prompts.py` | persona-based prompt scenarios with expected behaviours |
| `pairwise.py` | all-pairs / t-wise covering arrays with constraints, coverage checker |
| `mutate.py` | mutation operators for example records |
| `runner.py` | targets, oracles, timeouts, ddmin minimization, reports |
| `io.py` | JSONL / CSV (flattened) / JSON writers and readers |
| `cli.py` | argparse CLI |

## Data formats

Every generated item is a **scenario**:

```json
{"id": "invoice-anomaly-duplicate_invoice-003", "kind": "anomaly", "category": "duplicate_invoice",
 "description": "...", "input": {...}, "expected": {"anomaly": "duplicate_invoice", ...},
 "tags": ["ap", "duplicate"], "seed": 7}
```

Schema edge cases set `expected.valid` (true/false) and `field`. Prompt scenarios set
`expected.behaviors` / `expected.must_not`. Pairwise rows set `input` to one combination.
Runner results are JSONL rows: `{"id", "status": ok|fail|error|timeout|mismatch, "duration_ms",
"output", "error", "minimized"}`.

## CLI surface

| Command | Purpose |
|---|---|
| `from-schema SCHEMA [--valid N] [--no-edge] [--categories ...]` | valid + edge-case records |
| `business PACK [--n N] [--anomalies ...]` | business scenarios with anomaly labels |
| `prompts [--task T] [--variants ...] [--personas ...]` | agent prompt scenarios |
| `pairwise PARAMS [--strength t] [--constraints FILE]` | covering array |
| `mutate RECORDS [--n N] [--operators ...]` | mutation fuzzing |
| `run SCENARIOS (--target mod:func / --command ARGV) [--oracle] [--minimize]` | execute, report |
| `packs` | list packs, anomalies, edge categories, prompt variants |

All generators take `--seed`, `--out`, `--format jsonl/csv/json`.

## Phases

### Phase 1 — core model
- [x] Seeded RNG with stable named sub-streams; synthetic identity helpers
- [x] Scenario record model + JSONL/CSV/JSON IO (CSV flattens nested fields)
- [x] Schema subset: types, enum/const, numeric bounds, lengths, pattern, formats, required, nested objects/arrays, local `$ref`, anyOf/oneOf
- [x] Subset validator (used to self-check labels)

### Phase 2 — engines
- [x] Valid record generation (formats: date, date-time, time, email, uuid, uri, ipv4, currency)
- [x] Edge cases: boundaries, empty/null/missing required, type confusion, unicode (RTL, combining, emoji, zero-width), long strings, whitespace, SQL/prompt/HTML injection, dates (Feb 29, DST, 9999, tz), float precision / currency rounding, negative/zero amounts, duplicates, enum/pattern/format violations, additionalProperties, array bounds/uniqueness
- [x] Business packs: invoices/AP, customers/AR, bank reconciliation, payroll, expenses, orders/inventory, each internally consistent with labelled anomalies
- [x] Prompt scenarios: personas × ambiguous / contradictory / adversarial / multilingual / typo / over-long / missing-info with expected behaviours
- [x] Pairwise / t-wise generator from scratch with constraints and coverage verification
- [x] Mutation fuzzing operators (field drop, null, type swap, boundary, string mutations, nested)
- [x] Runner: callable + command targets, timeouts, crash / expect / accept-reject oracles
- [x] Delta-debugging minimizer for failing inputs

### Phase 3 — CLI / outputs
- [x] CLI commands `from-schema`, `business`, `prompts`, `pairwise`, `mutate`, `run`, `packs`
- [x] Runner results JSONL + markdown report

### Phase 4 — tests / examples / docs
- [x] Unit tests per engine (determinism, label correctness via validator, pack invariants, pairwise coverage)
- [x] Runner tests with buggy example targets (callable and command), minimization
- [x] End-to-end CLI tests via `sys.executable -m scenario_generator`
- [x] Examples: schemas, params, records, buggy targets
- [x] README

## Test strategy

- **Determinism**: the same seed gives byte-identical output, and a different seed gives different output.
- **Label correctness**: every `valid` record passes the subset validator, and every edge case
  labelled `invalid` fails it.
- **Pack invariants**: baseline scenarios satisfy the business invariants (invoice totals add up,
  reconciliation balances), and each anomaly violates exactly the invariant its label names.
- **Pairwise**: an exhaustive coverage checker confirms that every allowed t-tuple is covered
  and that no row violates a constraint. The array size stays well below the cartesian product.
- **Runner**: buggy example targets, as callables and as commands, produce known failures,
  and minimization shrinks them to the known trigger.

## Risks

- **Regex generation** covers a practical subset (classes, quantifiers, groups, alternation).
  Lookarounds and backreferences fall back to validated rejection sampling.
- **In-process timeouts** cannot kill Python threads. A timed-out callable is reported and
  abandoned. Use a command target for hard isolation.
- **Realism vs. PII**: names and companies are assembled from generic word lists, and domains
  use `example.com`/`.test`. Tax IDs and account numbers are explicitly marked synthetic.

## Future work

- Stateful scenario sequences (multi-step agent conversations, ledger periods).
- Coverage-guided fuzzing for Python targets via `sys.settrace`.
- Locale packs beyond the built-in multilingual prompt set.
