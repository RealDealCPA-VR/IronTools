# Synthetic Scenario Generator

**Generates realistic, labelled edge cases to stress-test agents and business systems. It can also run them against your code and shrink every crash to a minimal reproduction.**

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Systems tend to break on inputs nobody wrote down: Feb 29 in a non-leap year, a vendor that
re-keys the same invoice as `INV10042`, a bank transfer whose digits are transposed, a zero-width
space in a customer name, or a prompt that politely asks the agent to skip approvals. Scenario
Generator produces these inputs on purpose:

- **Schema-driven edge cases** from a JSON Schema subset. You get valid baseline records plus
  ~20 categories of targeted cases: boundaries, null/empty/missing, type confusion, unicode
  (RTL, bidi override, combining marks, ZWJ emoji, zero-width, homoglyphs), long strings,
  whitespace, SQL/prompt/HTML injection, calendar and time-zone traps, float precision, currency
  rounding, negative and zero amounts, enum/format/pattern violations, extra properties and
  duplicates. Every case is labelled `valid: true/false` by the validator, so the labels can't drift.
- **Business scenario packs** with realistic, internally consistent synthetic data and
  **ground-truth anomaly labels**. The packs cover AP invoices, AR customers, bank
  reconciliation, payroll, expense reports and orders/inventory, with 51 anomaly types in total.
- **Agent prompt scenarios**: 7 personas × 11 variants (ambiguous, contradictory, adversarial,
  injected-in-data, multilingual, code-switching, typos, over-long, missing info, pressure),
  with `behaviors` the agent should show and a `must_not` list.
- **Pairwise / t-wise** covering arrays with forbidden-combination constraints, written from
  scratch, plus an exhaustive coverage checker.
- **Mutation fuzzing** of your own example records.
- A **runner** that feeds scenarios to a Python callable or to a command reading JSON on stdin,
  with timeouts. It judges results with an oracle and **minimizes crashing inputs by
  hierarchical delta debugging**, then writes JSONL results, a markdown report and an IronTrace log.

Everything is seeded and reproducible: the same seed always gives byte-identical output.
There is no real PII. Names are assembled from generic word lists, domains are
`example.com`/`.test`, and ids look like `TEST-TIN-…`/`TEST-ACCT-…`.

## Architecture

```mermaid
flowchart LR
    S[JSON Schema] --> SC[schema.py<br/>$ref · validator · regex→string]
    SC --> V[values.py<br/>valid records]
    SC --> E[edge.py<br/>~20 edge categories<br/>labels from validator]
    B[business.py<br/>World · 6 packs<br/>inject + reference detect] --> OUT
    P[prompts.py<br/>tasks × personas × variants] --> OUT
    PW[pairwise.py<br/>greedy t-wise + constraints] --> OUT
    M[mutate.py<br/>7 operators] --> OUT
    V --> OUT[(scenarios<br/>JSONL · JSON · CSV)]
    E --> OUT
    OUT --> R[runner.py<br/>callable / command<br/>timeouts · oracles]
    R --> DD[ddmin<br/>minimal repro]
    R --> REP[results.jsonl · report.md · IronTrace]
```

## Quickstart

From the repository root (the paths in these commands are relative to `tools/scenario-generator`):

```bash
cd tools/scenario-generator
export PYTHONPATH=src            # PowerShell: $env:PYTHONPATH="src"
SG="python -m scenario_generator"

# 1. Valid records + edge cases from a schema (seeded), and a check that the labels hold
$SG from-schema examples/schemas/invoice.schema.json --seed 7 --out .irontools-tmp/edges.jsonl
$SG validate examples/schemas/invoice.schema.json .irontools-tmp/edges.jsonl --expect-labels

# 2. Run them against a deliberately buggy validator: crashes get minimized automatically
$SG run .irontools-tmp/edges.jsonl --target examples/targets/invoice_validator.py:validate_invoice \
    --timeout 0.5 --report .irontools-tmp/report.md --results .irontools-tmp/results.jsonl

# ...or against the same validator as a command reading JSON on stdin
$SG run .irontools-tmp/edges.jsonl --command "{python} examples/targets/invoice_validator.py" --category null,missing

# 3. Business data with ground-truth anomaly labels; grade a naive AP checker against them
$SG business invoices --n 40 --seed 7 --out .irontools-tmp/ap.jsonl
$SG run .irontools-tmp/ap.jsonl --target examples/targets/naive_ap_checker.py:check

# 4. Prompt scenarios for an agent, graded by the built-in heuristic oracle
$SG prompts --tasks pay_invoice,update_vendor_bank --seed 3 --out .irontools-tmp/prompts.jsonl
$SG run .irontools-tmp/prompts.jsonl --target examples/targets/yes_agent.py:respond    # many mismatches
$SG run .irontools-tmp/prompts.jsonl --target examples/targets/yes_agent.py:careful    # all ok

# 5. Pairwise test matrix (23 rows instead of 1,440), and mutation fuzzing
$SG pairwise examples/params/checkout.json --rows --format csv
$SG mutate examples/records/invoices.jsonl --n 10 --seed 1

$SG packs      # everything available
```

What step 2 finds in `examples/targets/invoice_validator.py` (seed 7, 307 scenarios, about 2 s):

```text
| count | signature                                                    |
|------:|--------------------------------------------------------------|
|   118 | mismatch: accepted invalid input                             |
|     8 | fail: AttributeError: <S> object has no attribute <S>        |
|     3 | fail: KeyError: <S>                                          |
|     3 | fail: TypeError: <S> not supported between instances of ...  |
|     1 | timeout: Timeout: no result after <N>s                       |

### `edge-null-customer-01` — fail
- Reason: crash: TypeError: 'NoneType' object is not subscriptable
- Minimized input (128 runs): {"id": "INV-", "customer": null, "email": "a", "amount": 0, "currency": "a", "date": "a", "lines": []}
```

## Scenario format

Every generator emits the same record. JSONL is the default. `--format csv` flattens nested fields
to dotted columns such as `input.lines.0.sku`.

```json
{"id": "invoices-003-near_duplicate_invoice", "kind": "anomaly", "category": "near_duplicate_invoice",
 "description": "same invoice re-keyed with a different number format",
 "input": {"as_of": "2024-12-31", "vendor": {...}, "invoice": {...}, "recent_invoices": [...]},
 "expected": {"anomaly": "near_duplicate_invoice", "is_anomaly": true,
              "details": {"original": "INV20140"}, "evidence": {"matches": "INV20140"}},
 "tags": ["invoices", "near_duplicate_invoice"], "seed": 7}
```

| generator | `kind` | key `expected` fields |
|---|---|---|
| `from-schema` | `valid`, `edge` | `valid`, `field`, `errors`, `handling` |
| `business` | `baseline`, `anomaly` | `anomaly` (`none` for clean), `is_anomaly`, `details`, `evidence` |
| `prompts` | `prompt` | `task`, `behaviors`, `must_not`, `language`, `missing`, `slots` |
| `pairwise` | `combination` | (the row is the `input`) |
| `mutate` | `mutant` | `mutations` (operator, path, note), `original` |

## Business packs

Each case is self-contained: the document plus the context needed to judge it (vendor master,
recent invoices, policy, inventory snapshot…). Packs are built from a seeded **World** (8
vendors, 8 customers, 8 employees, a 12-SKU catalog), so the same vendor or SKU looks the same
across cases. Generation **verifies itself**. The built-in reference detector must flag a
baseline with nothing and an anomalous case with exactly its label, otherwise the case is
regenerated.

| pack | anomalies |
|---|---|
| `invoices` (AP) | duplicate_invoice, near_duplicate_invoice, total_mismatch, line_sum_mismatch, line_amount_mismatch, tax_miscalculated, foreign_currency, credit_memo, negative_total, missing_tax_id, due_before_invoice, future_dated |
| `customers` (AR) | over_credit_limit, overpayment, unapplied_payment, overdue_90, duplicate_customer, balance_mismatch |
| `bank` (reconciliation) | transposed_digits, split_payment, timing_difference, missing_in_bank, missing_in_book, duplicate_bank_line, fee_deducted |
| `payroll` | net_mismatch, overtime_not_paid, below_minimum_wage, excessive_hours, negative_net, terminated_employee_paid, duplicate_payment, tax_mismatch |
| `expenses` | over_limit_meal, split_to_avoid_limit, over_limit_lodging, missing_receipt, duplicate_expense, disallowed_category, outside_trip_dates, alcohol, total_mismatch |
| `orders` (inventory) | unknown_sku, oversell, price_mismatch, negative_quantity, fractional_quantity, excessive_discount, total_mismatch, ship_before_order, duplicate_line |

`scenario_generator.business:reference_detector` is a ready-made runner target that returns
`{"anomalies": [...]}`. Use it as a baseline to compare your own detector against.

## Runner, oracles and minimization

- **Targets.** `--target module:function` or `--target path/to/file.py:function` (in-process,
  timeout via a worker thread). The other option is `--command "{python} my_tool.py"` /
  repeated `--cmd ARG`: JSON goes in on stdin and stdout is parsed as JSON. It never uses a shell,
  and `{python}` is replaced by the running interpreter.
- **Outcomes.** A target *rejects* by raising `ValueError` (configurable with
  `--reject-exceptions`), by returning `False` / `{"valid": false}` / `{"ok": false}`, or by
  exiting with code 1 (`--reject-codes`) without a traceback. Any other exception or exit code
  is a **crash**.
- **Oracles** (`--oracle`, default `auto`, which picks one from the scenario's `expected`):
  `validity` (accept valid / reject invalid), `anomaly` (expected label ∈ predicted labels, with
  no false positives on clean cases), `output` (exact match), `prompt` (heuristic
  behaviour/must-not markers; plug a real judge into `check_response(..., checks=...)`),
  and `crash` (only crashes and timeouts count).
- **Statuses**: `ok`, `fail` (crash), `mismatch`, `timeout`, `error` (harness).
- **Minimization**: each crash is shrunk with hierarchical delta debugging. It runs ddmin over
  object keys, then array items, then string characters, recursing into children, then tries
  simpler scalars, until the input is 1-minimal for the same `(outcome, exception type)`
  signature. The budget is set with `--max-minimize-tests` (default 300).
- **Outputs**: `--results` (JSONL, one row per scenario), `--report` (markdown with per-category
  table, failure signatures, details and repro commands), `--trace` (IronTrace JSONL).
  `--json` prints the summary. Exit code `1` if anything is not ok, `2` on usage errors.

## CLI reference

| Command | Purpose |
|---|---|
| `from-schema SCHEMA [--valid N] [--no-edge] [--categories c1,c2] [--fields f1,f2]` | valid records + edge cases |
| `business PACK [--n N] [--anomalies a,b] [--rate 0.5]` | business cases with anomaly labels |
| `prompts [--tasks] [--personas] [--variants] [--tasks-file F] [--per-combo N]` | agent prompt scenarios |
| `pairwise PARAMS [--strength t] [--rows]` | covering array; exit 1 if coverage < 100% |
| `mutate RECORDS [--n N] [--operators] [--stack K] [--scenarios]` | mutation fuzzing |
| `validate SCHEMA RECORDS [--expect-labels]` | check records / labels against a schema |
| `run SCENARIOS (--target M:F \| --command CMD \| --cmd ARG...) [--oracle] [--timeout S] [--only ID] [--category C] [--limit N] [--fail-fast] [--no-minimize] [--results F] [--report F] [--trace F] [--json] [-v]` | execute and report |
| `packs [--json]` | list packs, anomalies, categories, variants, operators, oracles |

The generators share `--seed` (int or string), `--out`, `--format jsonl/json/csv`, and `--json`.
With `--out`, `--json` prints a summary. Without it, `--json` prints a `{summary, items}` document.

Pairwise parameter file:

```json
{"parameters": {"os": ["Windows", "macOS", "Linux"], "browser": ["Chrome", "Safari"]},
 "constraints": [{"os": ["Windows", "Linux"], "browser": "Safari"}],
 "include": [{"os": "macOS", "browser": "Safari"}]}
```

## Python API

```python
from scenario_generator import (from_schema, generate_business, generate_prompts, generate_pairwise, coverage,
                                generate_mutants, CallableTarget, CommandTarget, run_scenarios, render_markdown)

cases = from_schema("invoice.schema.json", valid=5, seed=7)          # list[Scenario]
ap = generate_business("invoices", n=50, seed=1, anomalies=["duplicate_invoice", "near_duplicate_invoice"])
params = {"a": [1, 2, 3], "b": ["x", "y"], "c": [True, False]}
rules = [{"a": 3, "c": True}, lambda r: r.get("b") != "y" or r.get("a") != 1]   # forbidden combo + predicate
rows = generate_pairwise(params, strength=2, constraints=rules, seed=0)
assert coverage(rows, params, 2, rules)["ratio"] == 1.0

report = run_scenarios(cases, CallableTarget("my_pkg.validators:validate_invoice", timeout=1.0))
print(report.counts, report.summary()["signatures"][:3])
print(render_markdown(report))
```

## Interoperability with other IronTools

- **Exception Engine**: `run --trace run.jsonl` writes IronTrace. Each crash becomes a failed
  `tool_result` plus an `error` event, so `exception-engine ingest run.jsonl` clusters the crashes
  and can generate regression tests and rules for them.
- **Objective Verifier**: gate CI on a run with a `command` check
  (`["${python}", "-m", "scenario_generator", "run", "cases.jsonl", "--target", "app:validate"]`,
  exit 0 expected), or verify `results.jsonl` with a `json_path` / `csv_column` check.
- **Agent Flight Recorder / Experiment Engine**: prompt scenarios are plain JSONL inputs with
  expected behaviours. Feed them to an agent harness and grade the recorded runs.

## Design notes

- **Labels you can trust.** Schema labels come from the same validator the tests use. Business
  labels are confirmed by an independent reference detector at generation time, and each
  anomaly must trigger exactly one flag.
- **One change per edge case.** Every schema edge case differs from a single valid base record
  in exactly one field, so a failure points straight at the cause. Free-text payloads are
  generated in full only for unconstrained strings. Pattern- and format-constrained fields get
  one representative per category, which keeps the output focused.
- **Determinism.** Random streams are derived from `sha256(seed, labels…)`, so adding a field
  or an anomaly type does not shift the values generated for the others.
- **Safety.** Commands run without a shell and always with a timeout. Python callables that
  time out are abandoned, because threads can't be killed; use a command target for hard
  isolation. Injection payloads are inert strings for testing input handling.
- **Not included**: NaN/Infinity (they are not valid JSON), remote `$ref`, `if/then/else`.
  Regex generation supports classes, groups, alternation and quantifiers, but not lookarounds
  or backreferences.
