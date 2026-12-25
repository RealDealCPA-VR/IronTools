# Exception Engine

**Converts operational failures into regression tests, rules, and remediation workflows.**

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

A failure that only lives in a log file will happen again. Exception Engine reads failure data
(Python tracebacks, application logs, JSON error reports and [IronTrace](../../docs/IRONTRACE.md)
agent runs), normalizes and fingerprints every failure, groups them in a local SQLite store, and
turns each group into four lasting outputs:

1. a **regression test**: a pytest file that reproduces the failure when the inputs can be
   recovered, or an `xfail` scaffold with everything that was captured when they can't;
2. a **rule** in a small JSON DSL that classifies the failure (severity, tags, remediation) the
   next time it appears. A CI job can fail on it;
3. a **runbook**: ordered diagnose → fix → verify steps from a built-in knowledge base of 13
   common failure classes, with retry/backoff policies and a safe executor;
4. **CI-native & human incident reports** (`text`, `json`, `md`, `sarif`, `junit`, and
   `github-summary`) covering clusters, trends, rule coverage, and rule test results.

Everything runs offline on the Python standard library.

## Architecture

```mermaid
flowchart LR
    subgraph Ingest
      T[tracebacks / logs] --> P[parsers]
      J[JSON error reports] --> P
      I[IronTrace runs] --> P
    end
    P -->|ErrorEvent| N[normalize<br/>template · stack signature · fingerprint]
    N --> S[(SQLite store<br/>occurrences · clusters · artifacts)]
    S --> G[testgen → pytest files]
    S --> R[rules → JSON DSL, match, harness]
    S --> K[remediation → runbooks, safe executor]
    S & G & R & K --> M[report → text · md · JSON<br/>SARIF · JUnit · GH Summary]
```

| Module | Role |
|---|---|
| `parsers.py` | traceback (incl. chained `direct cause` / `during handling` and 3.11+ caret lines), log lines (`ERROR`/`FATAL`/`CRITICAL`, logging/basicConfig/logfmt), JSON reports (flexible keys, Sentry-like frames), IronTrace (`error` events, failed `tool_result`s joined to their `tool_call` args), streaming JSONL (`iter_jsonl_file`, `iter_parse_file`) |
| `normalize.py` | message templating (`<TS> <UUID> <EMAIL> <URL> <IP> <PATH> <HEX> <NUM>`), machine-independent stack signature (top 5 frames, no line numbers), 16-hex fingerprint |
| `store.py` | WAL-mode SQLite store, idempotent ingest, clusters with counts/first/last seen and `offset` pagination, day buckets, trends, related clusters |
| `testgen.py` | reproduction derivation and pytest generation (each file is compiled before it is written) |
| `rules.py` | rule DSL, evaluation, generation from clusters, test harness |
| `remediation.py` | classifier, variable extraction, knowledge base, markdown/JSON export, safe executor |
| `report.py` | incident report, cluster list, and rule-test formatters (`text`, `json`, `md`, `sarif`, `junit`, `github-summary`) |

## Quickstart

From the repository root (no install needed; or `pip install -e tools/exception-engine`):

```bash
export PYTHONPATH=tools/exception-engine/src      # PowerShell: $env:PYTHONPATH="tools/exception-engine/src"
EE="python -m exception_engine --db .irontools-tmp/ee.db"
X=tools/exception-engine/examples

# 1. ingest a log, a JSON error report and an IronTrace agent run (JSONL streams line-by-line)
$EE ingest $X/app.log $X/partner_errors.json $X/agent_run.jsonl
$EE clusters --limit 10 --offset 0
$EE clusters --format sarif --out .irontools-tmp/clusters.sarif
$EE show 19fb0cb8          # any unique fingerprint prefix

# 2. regression tests (3 real reproductions, 14 xfail scaffolds)
$EE gen-tests --out .irontools-tmp/regressions --project-root $X/demo_project \
    --tool-map parse_amount=invoicing:parse_amount
python -m pytest .irontools-tmp/regressions -q   # 3 failed (the bug is still there), 14 xfailed

# 3. rules: generate, self-test, evaluate, gate CI
$EE gen-rules --out .irontools-tmp/rules.json --with-class-rules
$EE match --rules $X/rules/custom_rules.json --fail-on critical    # exit 1: disk full matched
$EE test-rules --rules $X/rules/custom_rules.json --cases $X/rules/cases.json --format junit --out .irontools-tmp/rules.xml

# 4. runbooks (dry run by default) and incident reports (md, text, json, sarif, junit, github-summary)
$EE remediate 2b35575e --execute
$EE remediate --type ModuleNotFoundError --message "No module named 'yaml'" --execute --no-dry-run
$EE report --rules .irontools-tmp/rules.json --out .irontools-tmp/incident.md
$EE report --rules .irontools-tmp/rules.json --format github-summary --out .irontools-tmp/summary.md
```

### Before/after demo

`examples/demo_before_after.py` copies the demo project into a temp dir, ingests the log,
generates the test for the `ValueError` cluster, runs it against the buggy code (it **fails**),
applies the fix from `examples/fix/` and runs it again (it **passes**):

```text
$ python tools/exception-engine/examples/demo_before_after.py
1. ingest the production log
   cluster 19fb0cb8b1df1429: ValueError x3 - could not convert string to float: '<NUM>'
2. generate a regression test from the cluster
   test_regression_19fb0cb8b1df1429.py: strategy=frame-literal-args target=invoicing:parse_amount
3. run it against the buggy code (expected: FAIL)
   1 failed in 0.17s
4. apply the fix and run again (expected: PASS)
   1 passed in 0.01s
demo succeeded
```

## CLI reference

`irontools-exception-engine [--db PATH] <command>` (also `python -m exception_engine`). The
store defaults to `$EXCEPTION_ENGINE_DB` or `./.exception-engine.db`. Commands that produce data
accept `--json`.

| Command | Description |
|---|---|
| `ingest PATH... [--format auto/text/traceback/log/json/irontrace] [--source S]` | Parse files or directories (streams JSONL/IronTrace line-by-line); re-ingesting is idempotent |
| `clusters [--sort count/last_seen/first_seen/type] [--limit N] [--offset N] [--min-count N] [--format text\|json\|md\|sarif\|junit\|github-summary] [--out F]` | Failure groups with count, last seen, trend, class, pagination, and CI outputs |
| `show FP [--examples N]` | Cluster detail: examples, chain, frames, failing tool args, trend sparkline, related clusters |
| `gen-tests [FP...] --out DIR [--project-root DIR] [--tool-map tool=mod:func]...` | One `test_regression_<fp>.py` per cluster |
| `gen-rules --out FILE [--min-count N] [--with-class-rules] [--merge FILE]` | Generate rules and self-test them against their clusters (exit 1 if a rule misses its own cluster) |
| `match --rules FILE [PATH...] [--first] [--fail-on SEVERITY]` | Evaluate rules on files, or on stored clusters if no paths are given; exit 1 if a match is at or above `--fail-on` |
| `test-rules --rules FILE --cases FILE [--format text\|json\|md\|sarif\|junit\|github-summary] [--out F]` | Rule test harness with CI outputs (exit 1 on failure) |
| `remediate [FP] [--type T --message M] [--class C] [--format md/json] [--out F] [--execute] [--no-dry-run] [--allow-network] [--allow-commands]` | Runbook, optional safe execution |
| `report [--format text\|json\|md\|sarif\|junit\|github-summary] [--out F] [--rules FILE] [--top N] [--title T]` | Incident report (default `--format md`) |

Exit codes: `0` ok, `1` gating failure (`match --fail-on`, `test-rules`, `gen-rules` self-test), `2` usage/input error.

### How reproductions are found

1. **`repro` block** in a JSON report: `{"repro": {"callable": "pkg.mod:func", "args": [...], "kwargs": {...}}}`.
2. **Tool map**: a failed IronTrace `tool_call` is replayed with its recorded `args` against the
   callable you map it to (`--tool-map read_csv=etl.io:read_csv`).
3. **Frame literals**: the innermost project frame's function is located under `--project-root`
   (path suffix matching, so tracebacks from other machines work; package roots are detected),
   and if the caller's source line calls it with literal arguments (`parse_amount("1,234.50")`)
   those arguments are replayed. Only module-level functions qualify.

Generated tests fail only when the *recorded* exception type is raised again. Other exceptions
propagate as errors, so a different bug isn't hidden behind the old one. If no reproduction
can be found, the scaffold keeps the frames, context, chain and raw traceback as constants,
together with hints, and is marked `xfail(strict=False)`.

### Rule DSL

```json
{"version": 1, "rules": [{
  "id": "upstream-5xx-partner", "severity": "high", "tags": ["http"], "remediation": "http_5xx",
  "when": {"all": [
    {"field": "context.status_code", "gte": 500, "lt": 600},
    {"not": {"source": "staging"}},
    {"any": [{"type": ["HTTPError", "ServerError"]}, {"message": {"regex": "5\\d\\d", "flags": "i"}}]}
  ]}}]}
```

Leaves: `type`, `cause_type`, `message`, `template`, `frame` (`module`/`function`/`file` regexes,
`position: any|innermost`), `source`, `fingerprint` (prefix), `class` (knowledge-base class),
`field` (dotted path into the event view, with `eq ne in not_in regex contains startswith endswith
gt gte lt lte exists`), `always`. Combinators: `all`, `any`, `not`. Severities: `info low medium
high critical`. Test cases support `expect`, `exact`, `expect_not`, `expect_none`,
`expect_severity`, `expect_remediation`, with either an `error` object or raw `text`.

### Knowledge base

`file_not_found`, `permission_denied`, `timeout`, `connection_error`, `http_429`, `http_5xx`,
`json_decode`, `schema_drift` (KeyError / validation), `unicode_decode`, `memory_error`,
`disk_full`, `import_error`, `auth_expired`. Each step has a `kind` (diagnose/fix/verify), an
optional shell command for humans, a Python snippet, an executor `action`, and `automatable` and
`safe` flags. Transient classes also carry a retry/backoff policy (`RetryPolicy.delays()` gives the
deterministic schedule).

**Executor safety:** it is dry-run by default. Only steps flagged both `automatable` and `safe`
run, and those are read-only built-in checks (`path_exists`, `nearest_parent`, `check_access`,
`disk_usage`, `check_import`, `python_info`, `env_present` (reports whether a variable is set,
never its value), `json_validate`, `detect_encoding`, `memory_info`). Network probes need
`--allow-network`. `command` steps need `--allow-commands` and run as argv lists with a timeout,
never through a shell. Human-facing shell commands in runbooks are never executed.

## Python API

```python
from exception_engine import (
    Store, iter_parse_file, iter_jsonl_file, parse_file, generate_test, generate_rules,
    build_runbook, execute_runbook, render_clusters, render_report, render_report_format, render_rule_tests,
)

with Store("failures.db") as store:
    store.add(iter_parse_file("agent_run.jsonl"))              # streams JSONL / IronTrace line-by-line
    for cluster in store.clusters(limit=20, offset=0, examples=5):
        print(cluster.fingerprint, cluster.count, cluster.template)
        generate_test(cluster, "tests/regressions", project_root=".")
        runbook = build_runbook(cluster)
        print(runbook.to_markdown())
        print(execute_runbook(runbook))                        # dry run
    generate_rules(store.clusters(examples=5)).save("rules.json")
    print(render_report(store))
    sarif = render_report_format(store, "sarif")               # text|json|md|sarif|junit|github-summary
```

## Interoperability

- **Agent Flight Recorder** produces IronTrace files. Ingest them directly: failed tool calls
  become clusters, and their recorded arguments become reproductions.
- **Objective Verifier** can gate on Exception Engine output, for example with a `command` check
  that runs `match --fail-on high` or the generated regression tests.
- **Scenario Generator** runner reports exceptions from targets. Feeding those tracebacks to
  `ingest` turns fuzzing crashes into deduplicated clusters and regression tests.
- **Skill Compiler / Workflow Distiller** can consume the generated rules (`remediation` ids)
  to attach recovery steps to compiled skills.

## Design notes

- **Fingerprint** = sha256(short type, message template, stack signature, root-cause type)[:16].
  Line numbers and absolute paths are left out, so a fingerprint survives deploys and machine
  changes. Quoted identifiers such as KeyError keys are kept, because they tell different
  failures apart.
- **SQLite WAL mode & pagination**: `Store` runs with `PRAGMA journal_mode=WAL`,
  `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=15000`, and composite indexes
  (`(fingerprint, ts)`, `(count DESC, last_seen DESC)`). `clusters`, `list_clusters`, and
  `occurrences` support `limit` and `offset` pagination (`--offset` on `clusters`).
- **Streaming JSONL ingestion**: `ingest` calls `iter_parse_file()`, which inspects only
  the head of each file and streams JSONL error logs and IronTrace traces line-by-line via
  `iter_jsonl_file()` (handling UTF-8 BOMs and truncated trailing lines in O(1) memory per
  line).
- **Idempotent ingest**: each occurrence has a key (fingerprint, timestamp, location, message,
  source), so re-reading the same log never double counts.
- **Related clusters**: same type and signature but a different template. `show` lists them to
  help spot over-splitting.
- Tracebacks whose lines all carry a log prefix (Docker/journald style) are not yet unwrapped.
  Strip the prefix before ingesting.
