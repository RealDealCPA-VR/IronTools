# Executable Knowledge Compiler — Build-out Plan

## Goal

Turn technical documentation (runbooks, how-to guides, API references, CLI references) into
**callable, validated tools**: typed procedures that can be rendered, checked and executed in a
sandbox, plus tool definitions an agent can call (MCP, OpenAI function calling, plain Python).
Documentation stops being prose an agent has to re-interpret every time and becomes a compiled,
versioned artifact whose drift is detected when the docs change.

## Users

- **Agent builders** who want their agents to call "restart the cache" as a tool instead of
  improvising shell commands from a wiki page.
- **SRE / platform teams** who want runbooks linted (unbound placeholders, dangerous commands,
  missing expected outputs) and smoke-tested in CI.
- **Docs owners** who want to know which compiled tools break when a page is edited.

## Scope

In scope: Markdown (CommonMark-ish + GitHub/MkDocs admonitions), reStructuredText basics, plain
text; procedure / parameter / precondition / warning / expectation / endpoint / CLI extraction;
JSON-schema tool specs; MCP, OpenAI and Python exports; static validation; dry-run and sandboxed
execution; change detection. Out of scope: HTML/PDF parsing, LLM-based extraction (a pluggable
hook is future work), remote execution.

## Architecture

```mermaid
flowchart LR
  D[docs .md/.rst/.txt] --> P[parsers<br/>markdown / rst / text]
  P --> T[Document tree<br/>Section → Blocks]
  T --> X[extract<br/>procedures, params, preconditions,<br/>warnings, expectations, endpoints, CLI]
  X --> C[compiler<br/>Procedure + ToolSpec bundle]
  C --> V[validate<br/>placeholders, shlex, risk,<br/>dependencies, assertions]
  C --> E[export<br/>MCP / OpenAI / Python module]
  C --> R[render / dry-run]
  C --> S[sandbox executor<br/>timeouts, env allowlist,<br/>assertions, run log, IronTrace]
  C --> H[hashing + diff<br/>changed tools on doc edits]
```

### Modules (`src/knowledge_compiler/`)

| Module | Responsibility |
|---|---|
| `doctree.py` | Document tree node types (Section, Paragraph, CodeBlock, ListBlock, Table, Admonition) |
| `parsers.py` | Markdown, reStructuredText and plain-text parsers → `Document` |
| `params.py` | Placeholder detection (`<HOST>`, `{{name}}`, `${VAR}`, `$VAR`, `[your-token]`), normalisation, type inference, substitution |
| `risk.py` | Dangerous-command detection rules with risk levels |
| `model.py` | `Parameter`, `Command`, `Expectation`, `Step`, `Precondition`, `Procedure`, `ToolSpec`, `Bundle` + JSON (de)serialisation + hashing |
| `extract.py` | Procedure / precondition / warning / expectation / endpoint / CLI extraction from the tree |
| `compiler.py` | Orchestrates parse → extract → `Bundle`; loads docs, dirs or compiled bundles |
| `validate.py` | Validation report with severities and codes |
| `render.py` | Binds parameters and renders exact commands (dry-run) |
| `executor.py` | Sandboxed runner: shell-line mini-interpreter (no `shell=True`), python via `sys.executable`, file-write steps, assertions, run log, IronTrace output |
| `toolcall.py` | Calls compiled HTTP endpoint tools (`urllib`) and CLI tools |
| `exporters.py` | MCP tools JSON, OpenAI function definitions, generated Python module |
| `diffing.py` | Procedure/tool hashing and change detection between two compilations |
| `cli.py` | argparse CLI |

### Data flow

1. A parser produces a `Document` (tree of sections with typed blocks and line numbers).
2. `extract` walks sections; a section with an ordered list of command-bearing items (or
   `Step N` subsections, or a sequence of shell blocks) becomes a `Procedure`. Placeholders
   become `Parameter`s whose types are inferred from names, defaults and parameter tables.
3. Endpoints (`GET /users/{id}`) with their parameter tables become HTTP `ToolSpec`s; usage
   lines and flag tables become CLI `ToolSpec`s; every procedure also becomes a `ToolSpec`.
4. The `Bundle` (JSON, `*.kc.json`) is the unit for validate / render / run / export / diff.

## Data formats

- **Bundle JSON**: `{"format": "knowledge-compiler/bundle", "version": 1, "sources": [...],
  "procedures": [...], "tools": [...]}`; each procedure carries a content `hash`.
- **Run log JSON**: procedure id, redacted params, per-step status, commands (argv), exit codes,
  stdout/stderr excerpts, assertion results, durations, overall status.
- **IronTrace** (optional `--trace`): `run_start`, `tool_call`/`tool_result` per command, `error`, `run_end`.
- **Exports**: MCP `{"tools": [{name, description, inputSchema}]}`; OpenAI
  `[{"type": "function", "function": {name, description, parameters}}]`; Python module.

## CLI surface

`irontools-knowledge-compiler` / `python -m knowledge_compiler`:
`compile`, `list`, `show`, `validate`, `render`, `run`, `export (mcp|openai|python)`, `diff`, `call`.

## Phases

### Phase 1 — core model
- [x] Document tree node types with line numbers
- [x] Markdown parser: ATX/setext headings, nested ordered/unordered lists, fenced code with language, tables, blockquotes, admonitions (`> **Warning**`, `> [!NOTE]`, `!!! warning`, `Warning:` paragraphs)
- [x] reStructuredText parser: underline/overline headings, `.. code-block::`, `::` literal blocks, admonition directives, enumerated/bullet lists, simple tables
- [x] Plain-text parser: heading heuristics, numbered steps, `$ ` command lines, indented code
- [x] Model dataclasses with JSON round-trip and stable content hashing

### Phase 2 — engines
- [x] Placeholder detection for all five syntaxes + `${VAR:-default}` defaults + API `{param}`
- [x] Type inference (int, number, bool, path, url, email, string) from names, defaults, tables
- [x] Procedure extraction (ordered lists, `Step N` subsections, implicit shell-block sequences)
- [x] Inline command detection in list items; console/pycon blocks split into command + expected output
- [x] File-write steps ("Create a file `x.yaml` with:" + block)
- [x] Preconditions (sections and sentences), command-availability preconditions
- [x] Warnings / dangerous-operation notes attached to steps and procedures
- [x] Expected outcomes ("should print", "you should see", "Expected output:" blocks, exit codes)
- [x] Output capture variables ("save the output as `NAME`", shell assignments)
- [x] API endpoint extraction with parameter tables → HTTP ToolSpecs
- [x] CLI reference extraction (usage lines, flag tables, argparse-style help) → command ToolSpecs
- [x] Risk engine (critical/high/medium/low rules for shell, SQL, Python, PowerShell/cmd)
- [x] Validation: unbound placeholders, shlex tokenisation, shell features, python syntax, risk, step dependencies, assertions present, interactive commands, unused declared params
- [x] Renderer (dry-run) with bound params, defaults and unbound detection
- [x] Sandbox executor: temp cwd, per-step timeout, env allowlist, stop-on-failure, risk refusal, `cd`/`export` handling without a shell, opt-in shell, python via `sys.executable`, assertions, run log
- [x] Hashing + diff between compilations (added / removed / changed tools with changed fields)

### Phase 3 — CLI and outputs
- [x] `compile`, `list`, `show`, `validate`, `render`, `run`, `export`, `diff`, `call` subcommands with `--json`
- [x] MCP tools JSON and OpenAI function exports
- [x] Generated Python module (one function per procedure; render + execute)
- [x] IronTrace output for runs
- [x] HTTP tool calling via urllib

### Phase 4 — tests, examples, docs
- [x] `examples/runbook.md` — multi-procedure runbook with cross-platform `python -c` commands
- [x] `examples/api_reference.md` — REST API reference
- [x] `examples/cli_reference.md` — CLI reference
- [x] `examples/guide.rst` — reStructuredText guide
- [x] Unit tests for parsers, params, risk, extraction, validation, render, executor, exporters, diff, HTTP calling
- [x] End-to-end CLI tests via `python -m knowledge_compiler`
- [x] README with quickstart, CLI reference, Python API, architecture, interop

## Test strategy

- Parser tests on small inline documents for each construct (nesting, fences inside lists, tables).
- Extraction tests on the example docs asserting procedure counts, parameter types, expectations.
- Risk tests: a table of dangerous and benign commands.
- Executor tests run real `python -c` commands in temp sandboxes (cross-platform), covering
  assertions, failure stop, captures, timeouts, risk refusal, file writes, cd escaping.
- HTTP tool test against a `http.server` started on localhost inside the test.
- CLI tests via `subprocess` + `sys.executable -m knowledge_compiler`.
- All offline, deterministic, temp files cleaned with `tmp_path`.

## Risks

- **Heuristic extraction** misses or over-extracts procedures → confidence scores, `show` for
  inspection, and validation warnings; extraction rules are conservative.
- **Executing doc commands is dangerous** → risk engine, refusal of high-risk steps, no
  `shell=True` unless `--allow-shell`, sandbox cwd, env allowlist, timeouts, dry-run default in API.
- **Cross-platform shells** → built-in mini-interpreter for `cd`, `export`, assignments and
  simple commands; `python` mapped to `sys.executable`.

## Future work

- Pluggable LLM extractor for prose-only procedures (protocol + offline stub).
- HTML / Confluence / Notion importers.
- Container-based sandboxes (Docker/Podman) for stronger isolation.
- Auto-generated regression tests per procedure from recorded runs.
