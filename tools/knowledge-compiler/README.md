# Executable Knowledge Compiler

**Compile runbooks, how-tos, API references and CLI references into callable, validated tools.**

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Agents and on-call engineers keep re-reading the same documentation and re-improvising the same
shell commands from it. The knowledge compiler turns that documentation into a compiled artifact:

- **Procedures**: an ordered list of steps with exact commands, typed parameters (`<HOST>`,
  `{{name}}`, `${VAR:-default}`, `$VAR`, `[your-token]`), preconditions, warnings, expected
  outputs as assertions, captured variables and a risk level.
- **Tool specs** with JSON-schema parameters for every procedure, every REST endpoint
  (`GET /items/{id}` + parameter tables) and every CLI command (usage lines + flag tables),
  exported as **MCP tools**, **OpenAI functions** or a **generated Python module**.
- **Validation**: unbound/undocumented placeholders, commands that do not tokenize, Python blocks
  that do not parse, shell features that need a real shell, dangerous commands (`rm -rf /`,
  `mkfs`, `dd of=/dev/…`, `curl | sh`, `chmod 777`, `DROP TABLE`, …), variables used before a
  step produces them, steps without assertions, interactive commands, files written outside the sandbox.
- **Execution**: dry-run rendering, and real runs in a sandbox (temp cwd, per-step timeout,
  environment allowlist, stop-on-failure, refusal of high-risk steps, expected-output assertions,
  JSON run log, optional IronTrace output).
- **Drift detection**: content hashes per procedure/tool; `diff` tells you exactly which compiled
  tools changed (and re-validates them) when the docs change.

## Architecture

```mermaid
flowchart LR
  D[docs: .md / .rst / .txt] --> P[parsers]
  P --> T[document tree]
  T --> X[extract: procedures, params,<br/>preconditions, warnings, expectations,<br/>endpoints, CLI]
  X --> B[(bundle .kc.json)]
  B --> V[validate]
  B --> R[render / dry-run]
  B --> S[sandbox executor] --> L[run log + IronTrace]
  B --> E[export: MCP / OpenAI / Python]
  B --> H[diff / lock]
  B --> C[call HTTP + CLI tools]
```

| Module | Role |
|---|---|
| `parsers.py`, `doctree.py` | Markdown (fences, nested lists, tables, GitHub/MkDocs/bold admonitions), reST (headings, `code-block`, `::` literals, admonitions, simple/grid tables), plain text |
| `params.py` | placeholder syntaxes, canonical names, type inference (`port`→int, `*_path`→path, `*_url`→uri, `email`, booleans, defaults), coercion |
| `extract.py` | procedures (ordered lists, `Step N` subsections, bullet lists, implicit code sequences), inline commands, console/pycon transcripts, file-write steps, captures, endpoints, CLI tools |
| `risk.py` | ~45 rules with `low`/`medium`/`high`/`critical` levels plus documentation-warning escalation |
| `validate.py` | report with codes `KC1xx` and severities |
| `render.py`, `executor.py` | binding, dry-run, sandboxed runner |
| `toolcall.py` | HTTP calls (`urllib`) and CLI argv construction/execution |
| `exporters.py`, `diffing.py`, `cli.py` | outputs and CLI |

## Quickstart

From `tools/knowledge-compiler` (or install with `pip install -e tools/knowledge-compiler` and use
`irontools-knowledge-compiler`):

```bash
export PYTHONPATH=src            # PowerShell: $env:PYTHONPATH="src"
python -m knowledge_compiler compile examples/ -o inventory.kc.json --lock kc.lock.json
python -m knowledge_compiler list inventory.kc.json
python -m knowledge_compiler show rotate_api_key inventory.kc.json
python -m knowledge_compiler validate inventory.kc.json
python -m knowledge_compiler render health_check_service inventory.kc.json -p service_name=inventory
python -m knowledge_compiler run health_check_service inventory.kc.json -p service_name=inventory
python -m knowledge_compiler run rotate_api_key inventory.kc.json -p service_name=inv -p region=eu-west --log run.json --trace run.jsonl
python -m knowledge_compiler run purge_old_log_files inventory.kc.json        # REFUSED: high risk
python -m knowledge_compiler export inventory.kc.json --format mcp -o tools.mcp.json
python -m knowledge_compiler export inventory.kc.json --format python -o inventory_tools.py
python -m knowledge_compiler call list_items inventory.kc.json -p limit=5 -p category=tools
python -m knowledge_compiler diff kc.lock.json examples/ --validate
```

Every example procedure uses `python -c` commands so the runs work on Windows, macOS and Linux.

## CLI reference

| Command | Purpose | Key options |
|---|---|---|
| `compile SOURCES…` | parse + extract into a bundle | `-o bundle.json`, `--lock lock.json`, `--doc-format`, `--json` |
| `list SOURCES…` | list tools | `--kind procedure\|http\|cli`, `--json` |
| `show NAME SOURCES…` | procedure/tool detail | `--json` |
| `validate SOURCES…` | static checks (exit 1 on errors) | `--name`, `-p k=v`, `--strict`, `--check-commands`, `--min-severity`, `--json` |
| `render NAME SOURCES…` | exact commands with bound params | `-p k=v`, `--params-json`, `--allow-unbound`, `--json` |
| `run NAME SOURCES…` | sandboxed execution (exit 1 unless passed) | `--dry-run`, `--timeout`, `--allow-risk`, `--allow-shell`, `--keep-going`, `--workdir`, `--env-allow VAR`, `--no-preconditions`, `--log`, `--trace`, `--json` |
| `export SOURCES…` | `--format mcp\|openai\|python\|bundle` | `-o` |
| `diff OLD NEW` | changed tools (bundle, lock, doc or dir on either side) | `--validate`, `--exit-code`, `--json` |
| `call NAME SOURCES…` | build (or `--execute`) an HTTP/CLI tool call | `-p k=v`, `--base-url`, `--timeout`, `--allow-risk` |

`SOURCES` may be Markdown/reST/text files, directories (searched recursively) or a compiled bundle JSON.

### Validation codes

| Code | Severity | Meaning |
|---|---|---|
| KC101 / KC104 | error | required parameter not bound / value does not coerce to its type or enum |
| KC102 / KC103 | info / warning | placeholder undocumented / documented parameter never used |
| KC110 / KC112 | error | shell line does not tokenize / Python block does not parse |
| KC111 | warning | line needs a real shell (pipe, redirect, substitution, glob…) |
| KC113 / KC114 / KC115 | warning / info | interactive command / not on PATH / PowerShell-cmd block |
| KC120 | error (critical) / warning (high) / info (medium) | dangerous operation |
| KC130 / KC131 | error / warning | variable used before the producing step / unexplained `$VAR` |
| KC140 / KC141 / KC142 / KC143 / KC144 | info / warning / info / warning / error | no assertion / none in procedure / manual step / nothing executable / bad regex |
| KC150 / KC151 / KC152 | info / error / info | low extraction confidence / file write escapes sandbox / duplicate title |
| KC160–KC163, KC170 | mixed | HTTP/CLI tool issues, invalid tool names |

## Python API

```python
from knowledge_compiler import compile_paths, validate_bundle, render_procedure, run_procedure, to_mcp
from knowledge_compiler.executor import RunOptions, TraceWriter

bundle = compile_paths(["examples/"])
report = validate_bundle(bundle)
print(report.format_text("warning"))

proc = bundle.procedure("rotate_api_key")
print(render_procedure(proc, {"service_name": "inv", "region": "eu-west"}).to_text())

trace = TraceWriter("rotate-1")
log = run_procedure(proc, {"service_name": "inv", "region": "eu-west"}, RunOptions(timeout=30), trace)
print(log.summary())          # PASSED, per-step status and assertion results
trace.write("rotate.jsonl")   # IronTrace v1

mcp_tools = to_mcp(bundle)["tools"]
```

Generated Python modules expose one function per tool; procedures default to a dry run:

```python
import inventory_tools
inventory_tools.health_check_service("inventory")                 # -> rendered commands
inventory_tools.health_check_service("inventory", execute=True)  # -> run log dict
inventory_tools.list_items(limit=5)                              # -> HTTP request preview
```

## Safety model

- Commands never go through `shell=True`. Each logical line is tokenised with `shlex` and run as
  an argv list; `cd`, `export`, `VAR=value`, `VAR=$(simple command)`, `&&` and `;` are interpreted
  natively, and `echo`/`pwd`/`mkdir`/`touch`/`cat`/`sleep` are portable builtins.
- Parameter values are substituted **per token after tokenisation**, so a value such as
  `a; rm -rf ~` stays a single argument.
- Lines that truly need a shell run only with `--allow-shell` (values are `shlex.quote`d).
- Risk is assessed on the template **and on the rendered command** (binding `<DIR>=/` turns
  `rm -r <DIR>` into a critical operation). `high`/`critical` steps are refused without `--allow-risk`.
- Runs use a fresh temp directory as cwd and `HOME`, an environment allowlist, a per-step
  timeout and stop-on-failure; builtins and file-write steps cannot leave the sandbox.
- `python`/`python3`/`py` map to the running interpreter so Python steps behave the same everywhere.

## Interoperability with other IronTools

- `run --trace` writes **IronTrace** JSONL (`run_start`, `tool_call`/`tool_result` per command,
  `error`, `run_end`), so runs can be inspected by the Flight Recorder, distilled by the Workflow
  Distiller or checked by the Objective Verifier.
- The MCP/OpenAI exports plug compiled tools into any agent; the Context Optimizer can pack the
  bundle JSON or the source docs as context; the Code Indexer can index generated tool modules.

## Design notes

- Extraction is heuristic but conservative: procedures need at least one executable step, steps
  keep their source line, every procedure has a `confidence`, and `show` prints exactly what was
  understood. Expected-output intros ("Expected output:", "should print `x`", console transcripts,
  pycon sessions) become assertions; unquoted "you should see…" sentences become manual checks.
- Parameter type inference combines parameter tables (`Type`/`Default`/`Required`/`In` columns),
  definition lists, `${VAR:-default}`, "default: x" phrases, "one of `a`, `b`" enums and names.
- Hashes ignore line numbers, so moving a section does not count as a change; renames are detected
  by identity-free content hashes.
- Deterministic: no randomness, no network in tests (HTTP tests use a localhost server).
