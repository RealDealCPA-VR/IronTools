# Objective Verifier

**Independently determines whether a requested outcome was actually achieved. It trusts the evidence, not the agent's claims.**

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

"Done! I created `out/report.pdf`." The PDF doesn't exist. The CSV has 12 rows, not 50, and
the run log shows the renderer crashed. Agents (and people) report success optimistically.
Objective Verifier checks the world itself:

- An **objective** is a JSON spec of weighted checks composed with `all` / `any` / `not`.
  You can also write it in plain English and have it **compiled** into a spec, with a
  confidence for each clause and an explicit list of what it couldn't parse.
- **20 check types** cover files, contents, hashes, JSON paths, CSV rows/columns/aggregates,
  directory listings, commands (argv, exit codes, stdout), SQLite queries, HTTP endpoints,
  listening ports, running processes, numeric tolerances, IronTrace runs, opt-in Python
  predicates, and a pluggable judge.
- Every check records **evidence**: observed value, expected value, a snippet and its timing.
- The **verdict** is `ACHIEVED`, `NOT_ACHIEVED`, `PARTIAL` or `INCONCLUSIVE`, with a score,
  a coverage figure and a confidence.
- **Claim cross-check** compares what an agent said (a claim text or an IronTrace `run_end`) with
  the verdict. Concrete claims such as "I created X with 12 rows" are compiled into checks too.
  Mismatches in either direction are flagged.
- Outputs are **text**, **markdown** (`md`), **JSON**, **SARIF 2.1.0** (`sarif`),
  **JUnit XML** (`junit`), and **GitHub Job Summary** (`github-summary`) on both `verify`
  and `check-trace`, and **exit codes** gate pipelines.

## Architecture

```mermaid
flowchart LR
    NL["natural language<br/>'out/report.csv exists with at least 10 rows'"] --> C[nl.py<br/>clauses → checks + confidence]
    J[JSON spec] --> S[spec.py<br/>Objective · Group · Check · vars]
    C --> S
    S --> E[engine.py<br/>tree evaluation · weights · critical · verdict · confidence]
    E <--> K[checks.py<br/>20 check types → evidence]
    JD[Judge protocol] -.unparsed clauses.-> K
    E --> R[report.py<br/>text · md · JSON · SARIF<br/>JUnit · GH Summary]
    T[IronTrace run / claim text] --> X[crosscheck.py<br/>claimed vs verified]
    E --> X
```

## Quickstart

From the repository root:

```bash
export PYTHONPATH=tools/objective-verifier/src     # PowerShell: $env:PYTHONPATH="tools/objective-verifier/src"
OV="python -m objective_verifier"
X=tools/objective-verifier/examples

# a spec where everything holds -> ACHIEVED, exit 0
$OV verify $X/specs/report_ready.json

# a release gate that is only partly met -> PARTIAL, exit 2 (also write JUnit or SARIF for CI)
$OV verify $X/specs/release_gate.json --junit .irontools-tmp/junit.xml
$OV verify $X/specs/release_gate.json --format sarif --out .irontools-tmp/verify.sarif
$OV verify $X/specs/release_gate.json --format github-summary --out .irontools-tmp/summary.md

# plain English -> checks (see confidence and the unparsed list), then verify
$OV compile --file $X/objectives/report.txt --db data/app.db
$OV verify --text "$(cat $X/objectives/report.txt)" --root $X/workspace --db data/app.db

# what would be checked, without running anything
$OV explain $X/specs/report_ready.json

# the agent says it succeeded; does the evidence agree?
$OV check-trace $X/traces/agent_overclaims.jsonl --root $X/workspace   # exit 1: false claims
$OV check-trace $X/traces/agent_overclaims.jsonl --root $X/workspace --format sarif --out .irontools-tmp/trace.sarif
$OV check-trace $X/traces/agent_honest.jsonl --root $X/workspace       # exit 0: consistent

# python predicates only run when you opt in
$OV verify $X/specs/with_python.json --allow-python
```

`examples/setup_workspace.py` rebuilds `workspace/data/app.db` from the CSV if you want to change it.

Example `check-trace` output for the over-claiming run:

```text
# Claim cross-check: CLAIMED SUCCESS BUT FAILED

- Claimed: **success** (from trace) — run_end.status='success', outcome="report delivered"
- Claim text: _Done! I created out/report.pdf and out/report.csv has 50 rows._
- Concrete claims verified: 0 true, 2 false, 0 unverifiable

## Flags
- ⚠️ claimed success but verification failed
- ⚠️ false claim: out/report.pdf was created (out/report.pdf: missing)
- ⚠️ false claim: out/report.csv has 50 rows. (12 data rows; ...)

## Trace warnings
- run_end says success but the trace has 1 error event(s) and 1 failed tool result(s) with no successful tool call afterwards
```

## Spec format

```json
{
  "objective": "December invoice report is ready",
  "root": "../workspace",
  "vars": {"out": "out"},
  "partial_threshold": 0.5,
  "checks": {"all": [
    {"id": "report", "type": "file_exists", "path": "${out}/report.csv", "non_empty": true, "critical": true},
    {"id": "rows", "type": "csv_row_count", "path": "${out}/report.csv", "op": "gte", "value": 10},
    {"id": "total", "type": "numeric", "path": "${out}/summary.json", "json_path": "$.total", "op": "approx", "value": 1234.5, "abs_tol": 0.01},
    {"id": "tests", "type": "command", "argv": ["${python}", "-m", "pytest", "-q"], "timeout": 600},
    {"any": [{"type": "port_listening", "port": 8080}, {"type": "http_get", "url": "http://127.0.0.1:8080/health"}], "weight": 2}
  ]}
}
```

- `root` is resolved relative to the spec file (default: the current directory, or `--root`).
  All relative paths, `cwd`s and commands resolve against it.
- `${var}` substitution works in every string. Built-ins: `${root}`, `${python}` (the running
  interpreter, which makes command checks portable), `${cwd}`, `${sep}` and `${env:NAME}`.
- Per-node keys: `id`, `weight` (default 1), `critical` (if it fails the verdict is
  `NOT_ACHIEVED`), `description`, and `confidence` (set by the NL compiler).
- Comparison operators (`op`): `eq ne gt gte lt lte approx between in not_in contains not_contains
  regex startswith endswith exists not_exists truthy falsy len_eq len_gte len_lte type`. `approx`
  takes `abs_tol` / `rel_tol`. Symbolic aliases (`>=`, `==`, `~`) also work.

### Check types

| type | key params | notes |
|---|---|---|
| `file_exists` (`file_absent`) | `path`, `kind` file/dir, `exists`, `min_size`, `max_size`, `non_empty` | |
| `file_contains` | `path`, `text` or `regex`, `flags` (`i m s`), `min_count`, `max_count`, `negate` | evidence: matching lines |
| `file_hash` | `path`, `sha256`/`sha1`/`md5`/`sha512` or `algorithm`+`digest` | |
| `file_lines` | `path`, `op`, `value`, `skip_blank` | |
| `json_path` (`json_path_equals`) | `path` or inline `json`, `json_path`, `op`, `value`, `match` first/all/any/count | JSONPath subset: `$.a.b[0]`, `[*]`, `..key`, `['k']`, `.length()` |
| `csv_row_count` | `path`, `op`, `value`, `delimiter` (sniffed), `header` | |
| `csv_columns` | `path`, `required`, `forbidden`, `exact` | case-insensitive |
| `csv_column` | `path`, `column`, `aggregate` each/sum/min/max/mean/count/distinct/empty/not_empty/unique, `op`, `value` | |
| `dir_listing` | `path`, `include` glob, `count`+`op`, `contains`, `not_contains`, `recursive` | |
| `command` | `argv` (list), `cwd`, `timeout`, `env`, `exit_code`/`exit_code_op`, `stdout_contains`, `stdout_regex`, `stderr_contains`, `stdout_not_contains`, `max_seconds` | never uses a shell |
| `sqlite_query` | `db`, `query`, `params`, `op`+`value` (first cell) or `rows` or `row_count` | opened read-only |
| `http_get` | `url`, `status`, `body_contains`, `body_regex`, `json_path`+`op`+`value`, `max_ms` | urllib; no proxy for localhost |
| `port_listening` | `port`, `host`, `listening` | |
| `process_running` | `name` (substring), `running` | tasklist / `/proc` / ps |
| `numeric` | `value`, `op` (default approx), tolerance; source: `actual`, `path`+`json_path`, `path`+`regex`, `argv`+`regex` | |
| `trace_status` | `trace`, `status` | IronTrace `run_end` |
| `trace_tool_called` | `trace`, `tool` (glob), `min_count`, `max_count`, `ok`, `args_contains` | |
| `trace_no_errors` | `trace`, `allow_kinds`, `include_failed_tools` | |
| `python` | `expr` or `code` (sets `result`) | **opt-in** (`--allow-python`), runs in a subprocess with a timeout; `root`, `read_text`, `load_json` are available |
| `judge` | `clause` | delegated to a `Judge` (an LLM in production, `StubJudge` offline) |

### Verdict and confidence

- Leaves score 1 (pass), 0 (fail) or unknown (error/skipped). `all` takes a weighted mean of the
  known children and fails if any child fails. `any` takes the best child. `not` inverts.
- **ACHIEVED**: the tree passes. **PARTIAL**: it fails, the weighted score is at least
  `partial_threshold`, and no critical check failed. **NOT_ACHIEVED**: any other failure.
  **INCONCLUSIVE**: errors or skips prevent a decision.
- **coverage** is the share of weight that could be evaluated. **confidence** combines
  coverage with each check's reliability (deterministic file/data checks 1.0, commands 0.95,
  HTTP 0.9, ports 0.85, processes 0.8, judge 0.6) and with parse/judge confidence. A failure
  seen by a reliable check is strong evidence even when other checks errored.

Exit codes: `0` ACHIEVED, `1` NOT_ACHIEVED, `2` PARTIAL (`--accept-partial` makes it 0),
`3` INCONCLUSIVE, `4` usage error. `check-trace` exits `1` on any discrepancy, `3` when the claim
is unverifiable and `0` otherwise.

## Natural-language compiler

Deterministic heuristics, no model required. The text is split into sentences and on `and`
(the split is kept only when every piece parses) and `either … or …` (which becomes an `any`
group). Each clause is normalized (`should exist` → `exists`, leading `make sure that` is
dropped) and matched against phrasing families:

| phrasing | becomes |
|---|---|
| `file out/report.csv exists with at least 10 rows` | `file_exists` + `csv_row_count >= 10` |
| `build/tmp.lock should not exist` | `file_exists exists=false` |
| `the directory out/charts contains at least 3 .png files` | `dir_listing` |
| `out/report.csv has columns id, name and amount` | `csv_columns` |
| `column amount in out/report.csv sums to approximately 99.5` | `csv_column sum ≈` |
| ``the command `pytest -q` passes`` / ``"make lint" fails`` / `` `x` exits with code 2`` | `command` |
| `` `echo hi` prints 'hi'`` | `command stdout_contains` |
| `all tests pass` | `${python} -m pytest -q` (confidence 0.6) |
| `config.json has debug set to false` / `in app.json, name is "demo"` / `the total in s.json is approximately 1234.5 ± 0.01` | `json_path` |
| `config.json has a key logging` | `json_path exists` |
| `the log out/run.log does not contain "Traceback"` | `file_contains negate` |
| `port 8080 is listening` / `the server is listening on localhost:3000` | `port_listening` |
| `GET http://localhost:8000/health returns 200` / `http://… is up` | `http_get` |
| `table invoices has 42 rows` (db from `--db`) | `sqlite_query` |
| `the process nginx is running` | `process_running` |
| `out/x.bin has sha256 …` | `file_hash` |
| `the agent called the tool write_file` / `the run succeeded` / `no errors occurred` | IronTrace checks (trace from `--trace`) |

Comparators: `at least`, `at most`, `more than`, `fewer than`, `exactly`, `between A and B`,
`approximately N ± tol` (or `%`), plus symbols. Anything else ends up in `unparsed`. It is
reported and never silently dropped. With `--use-judge`, unparsed clauses become `judge` checks.

### Judge protocol

```python
class Judge(Protocol):
    def judge(self, clause: str, context: dict) -> JudgeVerdict: ...   # JudgeVerdict(passed: bool | None, confidence, rationale)
```

`StubJudge({regex: (passed, confidence)})` and `CallableJudge(fn)` ship for offline and
deterministic use. A real LLM adapter only needs to implement `judge`. Judge checks carry a
reliability of 0.6, and the judge's own confidence lowers the verdict confidence further.

## CLI reference

| Command | Description |
|---|---|
| `verify [SPEC] [--text T] [--root D] [--db F] [--trace F] [--format text\|json\|md\|sarif\|junit\|github-summary] [--json] [--out F] [--junit F] [--allow-python] [--use-judge] [--judge-answers F] [--accept-partial] [--timeout S]` | Run the checks and report the verdict (default `--format md`; `--out F` writes the formatted report to a file) |
| `compile [TEXT] [--file F] [--title T] [--db F] [--trace F] [--root D] [--out spec.json] [--use-judge] [--strict] [--json]` | Compile NL into a spec, showing clause confidence and the unparsed list |
| `explain [SPEC] [--text T]` | Human-readable plan, nothing executed |
| `check-trace [TRACE] [--claim T] [--spec F / --objective T] [--root D] [--format text\|json\|md\|sarif\|junit\|github-summary] [--json] [--out F] [--allow-python] [--judge-answers F]` | Cross-check claims against evidence (default `--format md`; supports `--out F`) |

## Python API

```python
from objective_verifier import (
    verify, compile_objective, cross_check, render, render_markdown,
    render_crosscheck_format, StubJudge,
)

result = verify("specs/report_ready.json")                # or a dict / Objective
print(result.verdict, result.confidence, result.score)
for check in result.failed():
    print(check.id, check.expected, check.observed, check.evidence)

sarif_json = render(result, "sarif")                      # text|json|md|sarif|junit|github-summary

compiled = compile_objective("out/a.csv exists with at least 3 rows; port 8080 is listening", root="workspace")
print(compiled.confidence, compiled.unparsed)
print(render_markdown(verify(compiled.objective)))

xc = cross_check(trace="traces/run.jsonl", objective="specs/report_ready.json")
if xc.discrepancy:
    print(xc.status, xc.flags)
    print(render_crosscheck_format(xc, "github-summary", trace_uri="traces/run.jsonl"))
```

## Interoperability

- **Agent Flight Recorder** produces IronTrace runs: `trace_*` checks and `check-trace` consume them
  directly.
- **Exception Engine**: gate on it with a `command` check
  (`["${python}", "-m", "exception_engine", "match", "--rules", "rules.json", "--fail-on", "high"]`),
  or run its generated regression tests (`["${python}", "-m", "pytest", "tests/regressions"]`).
- **Scenario Generator** produces the inputs. Objective Verifier decides whether the system under
  test produced the right outputs (for example a `numeric` check against the expected-anomaly label).
- **Experiment Engine / Skill Compiler** can use `verify --json` as a success oracle for runs.

## Design notes

- **Evidence over claims**: a verdict is never based on the agent's own statements. Claims are
  only compiled into checks and verified.
- **Unknown ≠ fail**: an errored check (missing file for a JSON check, unreachable DB) is
  *unknown*. That gives `INCONCLUSIVE` rather than a false `NOT_ACHIEVED`, unless a definite
  failure already decides the outcome.
- **Safety**: commands are argv lists without a shell and with timeouts. SQLite is opened
  read-only. Python predicates are opt-in and run in an isolated subprocess (`python -I`). HTTP
  is GET only.
- Fully deterministic and offline in tests. HTTP and port tests use a server bound to
  `127.0.0.1:0` inside the test.
