# Objective Verifier — Build-out Plan

> Independently determines whether a requested outcome was actually achieved — trusting
> evidence, not the agent's claims.

## Goal

Agents routinely report "done" when the file is empty, the tests never ran, or the service is
not listening. Objective Verifier turns an objective (a JSON spec, or a natural-language
request compiled into one) into concrete, independent checks against the real world — files,
JSON/CSV contents, commands, SQLite, HTTP endpoints, ports, processes, IronTrace runs — records
evidence for every check, and produces a verdict (`ACHIEVED`, `NOT_ACHIEVED`, `PARTIAL`,
`INCONCLUSIVE`) with a confidence score. It can cross-check an agent's claims (claim text or an
IronTrace run) against that verdict and flag mismatches.

## Users

- **Agent harnesses** that must decide whether to accept an agent's result or retry.
- **CI pipelines** that gate on objectives (JUnit XML + exit codes).
- **Evaluators** comparing what agents *said* with what they *did*.

## Scope

In scope: objective spec with `all`/`any`/`not` composition and weights; 20 check types; a
deterministic natural-language → check-plan compiler with per-clause confidence and an
`unparsed` list; a pluggable `Judge` protocol (offline stub in tests); evidence and verdict
engine; claim cross-checking; markdown / JSON / JUnit outputs; CLI `verify`, `compile`,
`explain`, `check-trace`.

Out of scope: remote execution, screenshots/GUI checks, a hosted LLM judge (only the protocol).

## Architecture

```mermaid
flowchart LR
    NL[natural-language objective] --> C[nl.py compiler<br/>clauses → checks + confidence]
    C --> S
    J[JSON spec] --> S[spec.py<br/>Objective / Group / Check]
    S --> E[engine.py<br/>evaluate tree, weights, verdict, confidence]
    E --> K[checks.py registry<br/>files · json · csv · dir · command · sqlite · http · port · process · numeric · irontrace · python · judge]
    K --> EV[(CheckResult evidence)]
    EV --> E
    E --> R[report.py<br/>markdown · JSON · JUnit]
    T[IronTrace / claim text] --> X[crosscheck.py<br/>claimed vs verified]
    E --> X
    JD[Judge protocol] -.optional.-> K
```

| Module | Responsibility |
|---|---|
| `spec.py` | Spec dataclasses, parsing/validation, `${var}` substitution, path resolution |
| `compare.py` | Comparison operators incl. numeric tolerance (`approx`, `between`, …) |
| `jsonpath.py` | JSONPath subset (`$.a.b[0]`, `[*]`, `..key`, `['k']`) |
| `checks.py` | Check registry and the check implementations |
| `engine.py` | Tree evaluation, scores, verdict, confidence |
| `nl.py` | Heuristic NL compiler + `Judge` protocol + stub judges |
| `crosscheck.py` | Claim extraction (text / IronTrace) and discrepancy detection |
| `report.py` | Markdown, JSON and JUnit XML renderers |
| `cli.py` | argparse CLI |

## Data formats

Spec:

```json
{"objective": "Nightly export produced", "root": ".", "vars": {"out": "build"},
 "partial_threshold": 0.5,
 "checks": {"all": [
   {"id": "csv", "type": "csv_row_count", "path": "${out}/report.csv", "op": "gte", "value": 10, "critical": true},
   {"any": [{"type": "port_listening", "port": 8080}, {"type": "http_get", "url": "http://127.0.0.1:8080/health"}], "weight": 2}
 ]}}
```

Result JSON: `{"objective", "verdict", "confidence", "score", "coverage", "checks": [{"id",
"type", "status", "observed", "expected", "evidence", "message", "duration_ms", "weight"}],
"tree": {...}}`.

Exit codes: `0` ACHIEVED, `1` NOT_ACHIEVED, `2` PARTIAL, `3` INCONCLUSIVE, `4` usage error.

## CLI surface

| Command | Purpose |
|---|---|
| `verify SPEC [--root] [--format md/json/junit] [--out] [--allow-python] [--accept-partial]` | run checks, verdict |
| `compile "TEXT" / --file F [--out spec.json] [--json]` | NL → spec, with clause confidence and unparsed list |
| `explain SPEC / --text "..."` | human-readable plan of what will be checked (no execution) |
| `check-trace TRACE [--spec S / --objective TEXT] [--claim TEXT]` | cross-check claims vs evidence |

## Phases

### Phase 1 — core model
- [x] Spec model (`Objective`, `Group`, `Check`) with validation and helpful errors
- [x] `${var}` substitution (`${root}`, `${python}`, user vars) and root-relative paths
- [x] Comparison operators with numeric tolerance
- [x] JSONPath subset

### Phase 2 — engines
- [x] File checks: `file_exists`, `file_contains`, `file_hash`, `file_lines`
- [x] Data checks: `json_path`, `csv_row_count`, `csv_columns`, `csv_column`, `dir_listing`
- [x] Execution checks: `command` (argv, timeout, exit code, stdout/stderr contains/regex)
- [x] Data stores / network: `sqlite_query`, `http_get`, `port_listening`, `process_running`
- [x] `numeric` with sources (literal, file+json_path, file+regex, command stdout)
- [x] IronTrace checks: `trace_status`, `trace_tool_called`, `trace_no_errors`
- [x] Opt-in `python` predicate (subprocess, timeout) and `judge` checks
- [x] Engine: group semantics, weights, critical checks, verdict, confidence, coverage
- [x] NL compiler: clause splitting, ≥14 phrasing families, comparators, confidence, unparsed
- [x] Judge protocol + deterministic stub judges
- [x] Claim cross-check for text and IronTrace (claims compiled into checks)

### Phase 3 — CLI / outputs
- [x] Markdown, JSON, JUnit XML reports
- [x] CLI `verify`, `compile`, `explain`, `check-trace` with exit codes

### Phase 4 — tests / examples / docs
- [x] Unit tests per check type, compare, jsonpath, engine, NL compiler, crosscheck, reports
- [x] Localhost HTTP + port tests (server started in-test), SQLite fixtures
- [x] End-to-end CLI tests via `sys.executable -m objective_verifier`
- [x] Examples: workspace with outputs, specs, NL objectives, IronTrace runs with true/false claims
- [x] README

## Test strategy

Every check type gets pass, fail and error cases against `tmp_path` fixtures. HTTP and port
checks use a `ThreadingHTTPServer` bound to `127.0.0.1:0` inside the test. Command checks use
`sys.executable -c ...` so they behave the same on every OS. The NL compiler is tested with a
table of phrasings → expected check types/params, including unparsed fragments. Cross-check tests
use IronTrace fixtures where the agent claims success but the file is missing, and the reverse.

## Risks

- **NL ambiguity**: heuristics can misread a clause. Mitigated with per-clause confidence, an
  explicit `unparsed` list, `explain` before `verify`, and the optional judge.
- **Side effects of command checks**: they run user-specified argv lists without a shell and with
  timeouts. Python predicates are opt-in (`--allow-python`).
- **Flaky environment checks** (ports, HTTP): they get a lower reliability weight, which lowers
  confidence instead of flipping the verdict.

## Future work

- Real LLM judge adapters (the protocol exists; adapters belong in a provider package).
- Remote targets (SSH/containers) and screenshot-based GUI checks.
- Watch mode that re-verifies when files change.
