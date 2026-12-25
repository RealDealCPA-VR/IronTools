# Exception Engine — Build-out Plan

> Converts operational failures into regression tests, rules, and remediation workflows.

## Goal

Every production failure should leave something durable behind: a cluster that tells you how
often it happens, a regression test that pins it down, a rule that classifies it the next time
it shows up, and a runbook that says what to do about it. Exception Engine ingests raw failure
data (Python tracebacks, log files, JSON error reports, IronTrace agent runs), normalizes and
fingerprints each failure, clusters them in a local SQLite store, and turns each cluster into
those four artifacts.

## Users

- **Agent developers** whose agents fail inside tool calls and who want each failure to become
  a test before the next release.
- **SRE / on-call engineers** who need deduplicated failure groups, trends and runbooks instead
  of a wall of log lines.
- **CI pipelines** that evaluate a rule set against new errors and fail the build on
  high-severity matches.

## Scope

In scope:

- Ingestion of Python tracebacks (plain text or embedded in logs, including chained
  exceptions), generic `ERROR` / `FATAL` / `CRITICAL` log lines, JSON error reports (object,
  array, JSONL; flexible key names) and IronTrace `error` events plus failed `tool_result`s.
- Normalization (message templating) and stable fingerprinting.
- Clustering into failure groups in SQLite with counts, first/last seen, examples and trends.
- Regression test generation (real reproductions when derivable, xfail scaffolds otherwise).
- A JSON rule DSL with combinators, automatic rule generation, evaluation and a test harness.
- A remediation knowledge base producing runbooks, markdown/JSON export and a safe executor.
- A markdown incident report.

Out of scope (see Future work): non-Python stack trace formats, live log tailing, a web UI.

## Architecture

```mermaid
flowchart LR
    subgraph Ingest
      T[Traceback / log text] --> P[parsers.py]
      J[JSON error reports] --> P
      I[IronTrace JSONL] --> P
    end
    P -->|ErrorEvent| N[normalize.py<br/>template + stack signature + fingerprint]
    N --> S[(store.py<br/>SQLite: occurrences, clusters, artifacts)]
    S --> C[clusters / show / trends]
    S --> G[testgen.py<br/>pytest regression files]
    S --> R[rules.py<br/>rule DSL, generate, evaluate, harness]
    S --> K[remediation.py<br/>knowledge base → runbooks → safe executor]
    C & G & R & K --> M[report.py<br/>markdown incident report]
    CLI[cli.py] --- S
```

### Modules

| Module | Responsibility |
|---|---|
| `models.py` | `Frame`, `ExceptionInfo`, `ErrorEvent`, `Cluster` dataclasses + JSON round-trip |
| `parsers.py` | Format detection; traceback, log-line, JSON-report and IronTrace parsers |
| `normalize.py` | Message templating, module-path normalization, stack signature, fingerprint |
| `store.py` | SQLite persistence, idempotent ingest, cluster aggregation, trend buckets |
| `testgen.py` | Reproduction derivation and pytest file generation (compiled before writing) |
| `rules.py` | Rule DSL (leaf predicates + `all`/`any`/`not`), evaluation, generation, harness |
| `remediation.py` | Failure classifier, knowledge base of runbooks, export, safe executor |
| `report.py` | Markdown incident report (clusters, trends, rules, tests, remediation) |
| `cli.py` | argparse CLI |

### Data flow

1. `parsers.parse_file()` detects the format and yields `ErrorEvent`s, each carrying the
   primary `ExceptionInfo` (type, message, frames) plus the exception chain, timestamp, source
   and context (log message, IronTrace run/tool/args, JSON report fields).
2. `normalize.fingerprint()` computes `template`, `stack_signature` and a 16-hex fingerprint
   from `type | template | signature | root-cause type`.
3. `Store.add()` inserts occurrences idempotently (an occurrence key prevents double-ingest)
   and upserts the cluster row.
4. Downstream generators read clusters plus their example occurrences.

## Data formats

- **ErrorEvent JSON**: `{"exc_type", "message", "frames": [{"filename","lineno","function",
  "line"}], "chain": [...], "ts", "source", "context", "fingerprint", "template"}`.
- **Rule file**: `{"version": 1, "rules": [{"id", "description", "when": <cond>, "severity",
  "tags", "remediation"}]}` where `<cond>` is a leaf (`type`, `message`, `frame`, `source`,
  `fingerprint`, `field` with ops `eq/ne/in/regex/contains/gt/gte/lt/lte/exists`) or a
  combinator (`all`, `any`, `not`).
- **Rule test cases**: `{"cases": [{"name", "error": <ErrorEvent-ish>, "expect": [ids],
  "expect_severity"?}]}`.
- **Runbook JSON**: `{"id", "title", "summary", "variables", "steps": [{"kind": "diagnose|fix|
  verify", "title", "detail", "command"?, "code"?, "action"?, "params"?, "automatable",
  "safe", "retry"?}], "retry_policy"?}`.
- **SQLite** tables `occurrences`, `clusters`, `artifacts` (schema in `store.py`).

## CLI surface

`irontools-exception-engine` / `python -m exception_engine`, global `--db PATH`:

| Command | Purpose |
|---|---|
| `ingest PATH... [--format] [--source]` | parse and store failures |
| `clusters [--limit] [--sort]` | list failure groups |
| `show FINGERPRINT` | cluster detail, examples, trend, related clusters |
| `gen-tests [FP...] --out DIR [--project-root] [--tool-map tool=mod:func]` | write pytest files |
| `gen-rules --out FILE [--min-count]` | derive rules from clusters |
| `match --rules FILE [PATH...] [--fail-on SEV]` | evaluate rules on files or stored clusters |
| `test-rules --rules FILE --cases FILE` | rule test harness |
| `remediate FP [--format md/json] [--execute] [--no-dry-run]` | runbook + safe executor |
| `report [--out FILE] [--rules FILE]` | markdown incident report |

All data-producing commands accept `--json`.

## Phases

### Phase 1 — core model
- [ ] `models.py` dataclasses with `to_dict` / `from_dict`
- [ ] Traceback parser incl. chained exceptions (`direct cause` / `during handling`) and 3.11 caret lines
- [ ] Log-line parser (ERROR/FATAL/CRITICAL; timestamp + logger extraction; traceback attachment)
- [ ] JSON error report parser (object / array / JSONL, flexible keys, string or list stack traces)
- [ ] IronTrace parser (`error` events, failed `tool_result` joined to `tool_call` args)
- [ ] Format auto-detection
- [ ] Message templating (timestamps, UUIDs, emails, URLs, IPs, paths, hex, numbers)
- [ ] Stack signature + stable fingerprint

### Phase 2 — engines
- [ ] SQLite store with idempotent ingest, clusters, artifacts, day-bucket trends
- [ ] Related-cluster detection (same type + signature, different template)
- [ ] Reproduction derivation: tool map, explicit `repro` block, frame + literal call args
- [ ] pytest generator (real repro or xfail scaffold), compiled before writing
- [ ] Rule DSL evaluation with combinators and dotted field access
- [ ] Rule generation from clusters (type, message regex from template, top frame)
- [ ] Rule test harness
- [ ] Failure classifier + knowledge base (13 classes) with variable extraction
- [ ] Runbook export (markdown, JSON) and safe executor (dry-run default, safe+automatable only)

### Phase 3 — CLI / outputs
- [ ] All subcommands with `--json`
- [ ] `match --fail-on` exit codes for CI
- [ ] Markdown incident report

### Phase 4 — tests / examples / docs
- [ ] Unit tests per engine
- [ ] End-to-end CLI tests via `sys.executable -m exception_engine`
- [ ] Demo: generated test fails before a fix and passes after it
- [ ] Examples: app log, chained traceback, JSON reports, IronTrace run, demo project, rules, cases
- [ ] README with quickstart, CLI reference, Python API, architecture

## Test strategy

- Parser tests use literal fixtures for each format, including chained and 3.11+ tracebacks.
- Normalization tests assert that variable parts template identically and fingerprints are
  stable across machines (different absolute paths, line numbers).
- Store tests use `tmp_path` databases and check idempotency, counts and first/last seen.
- Testgen tests compile every generated file and run the before/after demo in a temp copy.
- Rule tests cover every leaf op and combinator plus generated rules matching their own
  cluster examples.
- Remediation tests cover each knowledge-base class, variable extraction and executor
  dry-run vs. execution (only safe local checks).
- CLI tests run the full ingest → clusters → gen-tests → gen-rules → match → remediate →
  report pipeline in a temp dir.

## Risks

- **Over/under-clustering**: templating too aggressive merges distinct failures; too weak
  splits one failure into many. Mitigated by keeping quoted identifiers (e.g. KeyError keys)
  and exposing related clusters.
- **Reproductions with side effects**: generated tests call user code. They are written, not
  run, by the engine; the user decides when to run them.
- **Executor safety**: only built-in, read-only diagnostic actions are marked safe; commands
  require `--allow-commands` and run without a shell, with timeouts.

## Future work

- Other languages' stack traces (Java, Node, Go).
- Streaming ingestion (`tail -f`) and log rotation awareness.
- Similarity clustering (MinHash over templates) as an optional second pass.
- Exporting rules to Sentry / Alertmanager formats.
