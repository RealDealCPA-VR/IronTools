# Skill Compiler

**Compile successful agent runs into reusable, tested skills: a generalized tool-call program, readable Python, a SKILL.md, and generated tests that replay every source trace.**

![python](https://img.shields.io/badge/python-3.10%2B-blue) ![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen) ![tests](https://img.shields.io/badge/tests-70%20passing-brightgreen) ![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

An agent that succeeds at a task has worked out a procedure. Usually that procedure is
thrown away, and the next run pays an LLM to work it out again. The Skill Compiler reads
the successful runs ([IronTrace](../../docs/IRONTRACE.md) files, e.g. from the Agent
Flight Recorder) and turns the procedure into a **skill**: a deterministic program that
calls the same tools in the same order, with arguments worked out from parameters and
earlier results instead of copied literally.

For example, given the two successful invoice runs (one failed run is rejected), it
produces:

```text
alignment (x = present in trace):
  [xx] list_files
  [xx] loop(read_file,llm) iterations=[2, 3]
  [xx] llm
  [xx] write_report
skill total-invoices-directory-write-report: 1 parameter(s) [dir]
  1. s1 = list_files(path=params.dir)
  2. for item in s1:  (iterations seen: [2, 3])
       s2 = read_file(path="{params.dir}/{item}")
       s3 = llm(prompt="Extract the invoice amount as a plain number from this JSON:\n{s2}")
  3. s4 = llm(prompt="Add these amounts and reply with the total only: {join(L1.s3, ', ')}")
  4. s5 = write_report(content="Invoices: {len(s1)}\nTotal: {s4} USD\n", path="{params.dir}/report.txt")
  return {files: len(s1), report: s5['path'], total: float(s4)}
quality 0.967 (A): coverage 1.0, generality 1.0, consistency 1.0
```

None of those bindings were given to it. The compiler found them from the data:

- `{params.dir}/{item}` is a path join of a run input and a loop element.
- `{s2}` is dataflow from the previous tool result.
- `join(L1.s3, ', ')` is the list of LLM answers collected by the loop.
- `len(s1)` is a count of a list output.
- `float(s4)` converts the LLM's text answer to the number in the outcome.

## Features

- **Extraction**: tool calls and (optionally) LLM calls become steps. Failed calls the
  agent recovered from are dropped. Failed, aborted or truncated runs are rejected with a
  reason.
- **Generalization**: each argument value gets a set of candidate expressions proposed
  from one observed instance. A candidate is kept only if it reproduces the value in
  **every** trace and every loop iteration. Candidate types:
  - an exact reference to a parameter or an earlier output, including nested paths like
    `s2['items'][0]['id']`
  - numeric conversion
  - `len`
  - path components (`basename`/`dirname`)
  - string templates that cover the value with references
  - list joins
- **Loops**: a block that repeats once per element of an earlier list output (or input)
  becomes a `for item in ...` loop. Items can be scalars or dicts. Body signatures learned
  from multi-iteration traces fold traces that ran the loop once or zero times.
- **Multi-trace merging**: progressive LCS alignment over step signatures. Steps missing
  from some traces become **optional**, and their condition is learned from the inputs
  (e.g. `notify` only when `channel` is set). If no input explains the pattern, an
  `include_<step>` flag parameter is created.
- **Constants and parameters**: a value that is the same everywhere stays a constant. A
  value that varies and cannot be explained becomes a new parameter, which lowers the
  generality score.
- **Outputs**: `skill.py` (readable, stdlib-only `run(params, tools)`), `SKILL.md`
  (frontmatter name/description/version/parameters/tools plus instructions), `skill.json`
  (machine-readable spec with a JSON-Schema for parameters), and
  `tests/skill_checks.py` with one JSON fixture per source trace.
- **Validation gate**: the generated tests run in a temporary copy of the package, with
  `sys.executable -m pytest` in a subprocess and a timeout. Only passing skills are
  published.
- **Library**: `index.json` plus `<name>/<version>/`. Recompiling bumps the semantic
  version and records the changes:
  - **major**: a parameter is removed or becomes required, or a return field is removed
  - **minor**: an optional parameter is added, the procedure changes, or a return field is added
  - **patch**: argument bindings or constants change, or new source traces are added
- **Quality score**: a 0–1 score and a grade, broken down as
  - coverage: traces reproduced exactly
  - trace acceptance
  - consistency: steps present in every trace
  - generality: values explained vs. promoted
  - parameter economy

  Rejection reasons are listed explicitly: failed runs, inconsistent sequences,
  self-check failures, optional loops.

## Architecture

```mermaid
flowchart TD
    T[(IronTrace runs)] --> E[extract<br/>filter + steps]
    E --> LP[loops<br/>for-each detection & folding]
    LP --> A[align<br/>LCS across traces]
    A --> G[generalize<br/>propose-from-one / verify-on-all]
    G --> P[Program spec]
    P --> X[executor<br/>self-check with MockTools]
    P --> C[codegen<br/>skill.py · SKILL.md · skill.json · tests]
    C --> V[gate<br/>pytest subprocess]
    V -->|pass| L[library<br/>index.json + semver]
```

| Module | Role |
|---|---|
| `trace.py` | stand-alone IronTrace reader |
| `extract.py` | run rejection, step extraction |
| `values.py` | expression language, source enumeration, candidates, evaluation |
| `loops.py` | for-each detection and folding |
| `align.py` | LCS alignment into slots |
| `generalize.py` | bindings, parameters, conditions, outcome |
| `program.py` | `Program` / `StepSpec` / `LoopSpec` / `Parameter` |
| `executor.py` | interpreter, `MockTools`, fixtures, self-check |
| `codegen.py` | package generation |
| `gate.py` | subprocess test runner |
| `library.py` | publishing, versions, program diff |
| `providers.py` | stdlib live HTTP LLM providers (`http_llm_provider`, `HttpLLMProvider`, `ProviderError`) |
| `quality.py` | scoring |

## Quickstart

Run these from `tools/skill-compiler` (or `pip install -e .` and use `irontools-skill-compiler`):

```bash
export PYTHONPATH=src            # PowerShell: $env:PYTHONPATH="src"

# compile the example traces (the failed invoice run is rejected with a reason)
python -m skill_compiler compile examples/traces/invoice -o build
python -m skill_compiler compile examples/traces/backup  -o build   # optional notify step
python -m skill_compiler compile examples/traces/triage  -o build   # loop over dict items

# run the generated tests (validation gate) and publish
python -m skill_compiler test build/total-invoices-directory-write-report
python -m skill_compiler publish build/total-invoices-directory-write-report --library my-library
python -m skill_compiler list --library my-library

# recompiling with more traces bumps the version and reports what changed
python -m skill_compiler compile examples/traces/backup/backup-app-notify.jsonl -o build/v1 --publish my-library
python -m skill_compiler compile examples/traces/backup -o build/v2 --publish my-library
python -m skill_compiler diff back-up-configuration-file-notify-team@1.0.0 back-up-configuration-file-notify-team@1.1.0 --library my-library
python -m skill_compiler show back-up-configuration-file-notify-team --library my-library --markdown
```

`examples/library/` holds the three skills already compiled and published.
`examples/make_traces.py` regenerates the backup and triage traces.

## CLI reference

| Command | Description | Key options |
|---|---|---|
| `compile TRACES...` | Compile files/directories into `<output>/<name>/`. Exit 1 if rejected. | `-o`, `--name`, `--description`, `--no-llm`, `--no-loops`, `--min-traces`, `--min-consistency`, `--force`, `--publish LIB`, `--json` |
| `test PKG` | Run the generated tests in a subprocess | `--timeout`, `--dry-run`, `-v`, `--json` |
| `publish PKG` | Gate + semver bump + index update | `--library` (required), `--force`, `--timeout`, `--json` |
| `list` | Skills in a library | `--library`, `--json` |
| `show SKILL` | Summary (a package dir, or `NAME[@VERSION]` with `--library`) | `--markdown`, `--json` |
| `diff A B` | Structural diff and implied bump | `--library`, `--json` |

## Python API

```python
from skill_compiler import compile_traces, CompileOptions, MockTools, run_program
from skill_compiler.library import Library

result = compile_traces(["examples/traces/backup"], CompileOptions(min_traces=2))
print(result.ok, result.quality["score"], result.rejected)
pkg = result.write("build")                       # skill.py, SKILL.md, skill.json, tests/

# run the compiled program directly (interpreter) against recorded calls
fixture = result.fixtures[0]
print(run_program(result.program, fixture["params"], MockTools(fixture["calls"])))

# publish (runs the generated tests in a subprocess first)
print(Library("my-library").publish(pkg).to_dict())
```

Using a published skill needs only the standard library:

```python
import importlib.util
spec = importlib.util.spec_from_file_location("skill", "my-library/back-up-configuration-file-notify-team/1.1.0/skill.py")
skill = importlib.util.module_from_spec(spec); spec.loader.exec_module(skill)
skill.run({"src": "/etc/hosts", "dest_dir": "/backups/today"},
          tools={"read_file": ..., "checksum": ..., "write_file": ..., "notify": ...})
```

LLM steps call `tools["llm"](prompt=...)`. Pass your model client there, use the built-in
stdlib live HTTP provider (`http_llm_provider`), or send the skill to the **Workflow
Distiller** to replace deterministic LLM calls with code.

### Live HTTP LLM steps (`http_llm_provider`)

`from skill_compiler import http_llm_provider, HttpLLMProvider, ProviderError` provides an
optional stdlib-only (`urllib.request`) callable that accepts both `provider(prompt="...")`
(how compiled skills invoke `tools["llm"]`) and positional `provider("...")`:

| Spec | Default endpoint | Environment variables |
|---|---|---|
| `openai://<model>` | `https://api.openai.com/v1` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| `anthropic://<model>` | `https://api.anthropic.com` | `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` |
| `gemini://<model>` | `https://generativelanguage.googleapis.com` | `GEMINI_API_KEY`, `GEMINI_BASE_URL` |
| `ollama://<model>` | `http://localhost:11434` | `OLLAMA_HOST` |

```python
from skill_compiler import http_llm_provider

result = skill.run(
    {"dir": "./invoices"},
    tools={
        "list_files": list_files,
        "read_file": read_file,
        "write_report": write_report,
        "llm": http_llm_provider("openai://gpt-4o-mini", timeout=60.0, temperature=0.0),
    },
)
```

Override the endpoint with `base_url=...` or `@<url>` in the spec (e.g.
`ollama://llama3.1:8b@http://localhost:11434`). Calls block HTTP 3xx redirects, send Gemini
keys via the `x-goog-api-key` header, scrub credentials from error messages, expose
`last_latency_ms` / `last_usage`, and raise `ProviderError` on missing keys or HTTP failures.

## How it fits with other IronTools

- **Agent Flight Recorder** records the input traces. `examples/traces/invoice/` are
  copies of its sample runs.
- **Workflow Distiller** removes LLM steps that turn out to be deterministic.
- **Objective Verifier / Exception Engine** can check the failed runs that the compiler rejected.

## Design notes

- **Propose from one, verify on all.** Candidates come from one instance and are checked
  against every other instance. A coincidental match therefore never survives, while
  even a single trace still yields parameters (bindings are preferred over constants).
- **Safety.** The generated code embeds values with `repr` and never `eval`s data. The
  gate uses a fixed argument vector (no shell), a temp directory copy and a timeout, and
  `--dry-run` prints the command without running it.
- **Determinism.** Compilation has no randomness or timestamps, so recompiling the same
  traces produces byte-identical packages (the library index has no clock values either).
- **Limits.** These are listed under Future work in PLAN.md: nested loops, optional steps
  inside loop bodies, and branching on tool outputs.
