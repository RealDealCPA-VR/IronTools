<p align="center">
  <img src="assets/hero.svg" alt="IronTools — forged instruments for autonomous agents" width="100%"/>
</p>

<p align="center">
  <a href="#-the-arsenal"><img src="https://img.shields.io/badge/tools-15-ff8c1a?style=for-the-badge&labelColor=0b0f17" alt="15 tools"/></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-4cc9f0?style=for-the-badge&logo=python&logoColor=white&labelColor=0b0f17" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/runtime%20deps-zero-06d6a0?style=for-the-badge&labelColor=0b0f17" alt="zero runtime dependencies"/>
  <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/RealDealCPA-VR/IronTools/ci.yml?branch=main&style=for-the-badge&label=CI&labelColor=0b0f17" alt="CI status"/></a>
  <img src="https://img.shields.io/badge/tests-2%2C105%20passing-06d6a0?style=for-the-badge&labelColor=0b0f17" alt="2,105 tests passing"/>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-b388ff?style=for-the-badge&labelColor=0b0f17" alt="MIT license"/></a>
</p>

<h3 align="center">Agents are brilliant improvisers and terrible bookkeepers.<br/>IronTools gives them memory, eyes, a test bench and a conscience.</h3>

<p align="center">
  <a href="#-start-with-3-tools">Start with 3 tools</a> ·
  <a href="#-the-loop">The Loop</a> ·
  <a href="#-the-arsenal">The Arsenal</a> ·
  <a href="#-quickstart">Quickstart</a> ·
  <a href="#-cookbooks--recipes">Recipes</a> ·
  <a href="docs/IRONTRACE.md">IronTrace</a> ·
  <a href="docs/CLI_STANDARD.md">CLI &amp; MCP</a> ·
  <a href="benchmarks/README.md">Benchmarks</a>
</p>

<img src="assets/divider.svg" width="100%" alt=""/>

## ⚒️ Why IronTools?

Every team running AI agents hits the same wall. The agent did something great on Tuesday and
nobody can make it do it again. It failed on Wednesday and nobody can say why. It *says* it
finished on Thursday, and it didn't. Every run burns tokens on work a ten-line function could do.

IronTools is fifteen sharp, single-purpose instruments that fix that wall, piece by piece:

<table>
<tr>
<td width="33%" valign="top">

### 🔥 Turn luck into assets
A good run becomes a **tested skill**. A failure becomes a **regression test and a runbook**.
A recurring judgment call becomes a **decision tree with confidence thresholds**.

</td>
<td width="33%" valign="top">

### 👁️ See everything
Record every decision and tool call like a **flight recorder**. Inspect processes, ports,
services and dependencies. Map desktop UIs and whole codebases into structures agents can reason over.

</td>
<td width="33%" valign="top">

### ⚖️ Trust, but verify
Verify outcomes against **evidence, not claims**. Stress-test with synthetic edge cases.
Race competing implementations and models, and let statistics pick the winner.

</td>
</tr>
</table>

<img src="assets/divider.svg" width="100%" alt=""/>

## ⚡ Start with 3 tools

You don't need to adopt fifteen tools on day one. Most teams start with the **3-tool wedge**
— **Record → Verify → Distill** — and pull in the other twelve instruments only as needed:

<table>
<tr>
<td width="33%" valign="top">

### 1. 📼 Record
**[Agent Flight Recorder](tools/flight-recorder)** captures every LLM call, tool call, decision,
and failure as crash-safe **[IronTrace v1](docs/IRONTRACE.md)** ([JSON Schema](docs/irontrace.v1.schema.json))
— via 2-line wrappers (`wrap_openai`, `wrap_anthropic`, `wrap_gemini`) or zero-code `import` from
Claude Code, OTel, OpenAI, Anthropic, Gemini, and LangGraph logs.

</td>
<td width="33%" valign="top">

### 2. 🎯 Verify
**[Objective Verifier](tools/objective-verifier)** checks what actually changed on disk, in
SQLite, or over HTTP against what the agent *claimed* — catching hallucinated completions in
local dev or PR gates (`irontools verify-run`, SARIF 2.1.0, JUnit XML, GitHub Job Summaries).

</td>
<td width="33%" valign="top">

### 3. ⚗️ Distill
**[Workflow Distiller](tools/workflow-distiller)** replaces deterministic LLM calls with
verified Python (**90/108 calls — 83% — eliminated** on the bundled support traces), keeping an
LLM fallback only where judgment is genuinely needed.

</td>
</tr>
</table>

```bash
pip install "irontools[all]"        # unified CLI + all 15 zero-dep tools (or `pip install irontools`)
irontools demo                      # 60-second end-to-end tour: record -> catch false claim -> compile -> distill
irontools mcp serve                 # zero-dep native MCP server for Claude Code, Cursor, Codex, Antigravity
irontools ui                        # local self-contained Web dashboard for timelines, diffs, exceptions & ROI
```

<img src="assets/divider.svg" width="100%" alt=""/>

## 🌀 The Loop

<p align="center">
  <img src="assets/loop.svg" alt="The IronTools loop: Observe, Prepare, Test, Learn around your agent" width="88%"/>
</p>

The tools orbit your agent in four stages. Each stage feeds the next, and every lap leaves the
agent cheaper, safer and more capable than the last.

| Stage | Question it answers | Tools |
|---|---|---|
| 🔵 **Observe** | *What is actually happening?* | Agent Flight Recorder · Universal State Inspector · Semantic Code Indexer · Universal GUI Mapper |
| 🟣 **Prepare** | *What does the agent need, and where can it safely act?* | Context Optimizer · Executable Knowledge Compiler · Environment Cloner |
| 🟢 **Test** | *Did it work, and what is the best way to do it?* | Objective Verifier · Synthetic Scenario Generator · Parallel Experiment Engine · Model Capability Profiler |
| 🟠 **Learn** | *How do we keep what worked and kill what didn't?* | Skill Compiler · Workflow Distiller · Exception Engine · Decision Distiller |

<img src="assets/divider.svg" width="100%" alt=""/>

## 🗡️ The Arsenal

<table>
<tr>
<td><a href="tools/skill-compiler"><img src="assets/cards/skill-compiler.svg" alt="Skill Compiler" width="100%"/></a></td>
<td><a href="tools/exception-engine"><img src="assets/cards/exception-engine.svg" alt="Exception Engine" width="100%"/></a></td>
<td><a href="tools/workflow-distiller"><img src="assets/cards/workflow-distiller.svg" alt="Workflow Distiller" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/state-inspector"><img src="assets/cards/state-inspector.svg" alt="Universal State Inspector" width="100%"/></a></td>
<td><a href="tools/knowledge-compiler"><img src="assets/cards/knowledge-compiler.svg" alt="Executable Knowledge Compiler" width="100%"/></a></td>
<td><a href="tools/flight-recorder"><img src="assets/cards/flight-recorder.svg" alt="Agent Flight Recorder" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/code-indexer"><img src="assets/cards/code-indexer.svg" alt="Semantic Code Indexer" width="100%"/></a></td>
<td><a href="tools/scenario-generator"><img src="assets/cards/scenario-generator.svg" alt="Synthetic Scenario Generator" width="100%"/></a></td>
<td><a href="tools/objective-verifier"><img src="assets/cards/objective-verifier.svg" alt="Objective Verifier" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/model-profiler"><img src="assets/cards/model-profiler.svg" alt="Model Capability Profiler" width="100%"/></a></td>
<td><a href="tools/context-optimizer"><img src="assets/cards/context-optimizer.svg" alt="Context Optimizer" width="100%"/></a></td>
<td><a href="tools/environment-cloner"><img src="assets/cards/environment-cloner.svg" alt="Environment Cloner" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/gui-mapper"><img src="assets/cards/gui-mapper.svg" alt="Universal GUI Mapper" width="100%"/></a></td>
<td><a href="tools/experiment-engine"><img src="assets/cards/experiment-engine.svg" alt="Parallel Experiment Engine" width="100%"/></a></td>
<td><a href="tools/decision-distiller"><img src="assets/cards/decision-distiller.svg" alt="Decision Distiller" width="100%"/></a></td>
</tr>
</table>

<!-- ARSENAL-DETAILS:START -->

### 🔥 Exceptional tier

<details>
<summary><b>⚒️ Skill Compiler</b>: converts successful agent executions into reusable, tested skills · <a href="tools/skill-compiler">tools/skill-compiler</a></summary>
<br/>

- Aligns several successful IronTrace runs step by step and **rejects failed runs with a reason**.
- Generalises every argument into a constant, a parameter, an earlier output, a template, a join or a length. Detects **for-each loops** and learns conditions for optional steps.
- Emits `skill.py`, `SKILL.md`, a JSON-schema program, fixtures and **generated tests that replay the source runs**.
- A validation gate runs those tests in a sandboxed subprocess; only passing skills are **published with semver bumps** and structural diffs.

```text
skill total-invoices-directory-write-report: 1 parameter(s) [dir]
  1. s1 = list_files(path=params.dir)
  2. for item in s1:  (iterations seen: [2, 3])
       s2 = read_file(path="{params.dir}/{item}")
       s3 = llm(prompt="Extract the invoice amount as a plain number from this JSON:\n{s2}")
```
</details>

<details>
<summary><b>🛡️ Exception Engine</b>: converts operational failures into regression tests, rules, and remediation workflows · <a href="tools/exception-engine">tools/exception-engine</a></summary>
<br/>

- Ingests Python tracebacks (chained too), log files including logfmt, JSON error reports and IronTrace runs.
- Normalises messages, **fingerprints stack signatures** and clusters failures in SQLite with trends and sparklines.
- Generates **real failing-before / passing-after regression tests** where a reproduction exists, xfail scaffolds otherwise.
- A JSON rule language with auto-generation, self-tests and a case harness; **13 failure classes with runbooks**, run by a dry-run-by-default executor.
</details>

<details>
<summary><b>⚗️ Workflow Distiller</b>: replaces unnecessary LLM calls with deterministic code · <a href="tools/workflow-distiller">tools/workflow-distiller</a></summary>
<br/>

- Groups every `llm_call` into call sites and **induces prompt templates** (fixed text vs slots).
- **Nine synthesizers**, each verified against every observed example: constant, lookup, arithmetic, regex extraction, JSON projection, keyword classification, template filling, case/date transforms, sort/dedupe.
- Leave-one-out confidence, configurable accuracy gates, and **token / latency / cost savings** from a price table.
- Emits a Python module with a `route()` function and an LLM fallback, a report and a plan; **verifies on held-out runs**.

```text
12 call-site(s), 108 LLM call(s); 10 replaceable, 2 kept
saved: 90/108 calls, 3,202 tokens, $0.0037 of $0.0474, 28.4 s LLM latency
```
</details>

<details>
<summary><b>📡 Universal State Inspector</b>: structured visibility into processes, services, apps, databases and dependencies · <a href="tools/state-inspector">tools/state-inspector</a></summary>
<br/>

- Collectors for system, processes, network listeners (port → pid), services, runtimes, environment (secrets masked), SQLite databases, dependency manifests and lockfiles, and git state, each with Windows, macOS and Linux backends.
- **Versioned snapshots** you can save, diff and query ("who owns port 5432?", "is pytest installed?").
- Health checks plus a **JSON-RPC 2.0 stdio server** (MCP-style `tools/list` and `tools/call`), so agents call it directly.
</details>

<details>
<summary><b>📖 Executable Knowledge Compiler</b>: converts technical documentation into callable tools and validated procedures · <a href="tools/knowledge-compiler">tools/knowledge-compiler</a></summary>
<br/>

- Parses Markdown, reStructuredText and plain text; extracts **procedures, typed parameters** (6 placeholder styles), preconditions, expected outputs, REST endpoints and CLI usage.
- **~45 risk rules** and validation checks KC101–KC170 catch unbound placeholders, dangerous commands and missing assertions.
- Runs procedures in a sandbox (temp cwd, timeouts, env allowlist, high-risk steps refused) and exports **MCP tools, OpenAI functions or a Python module**.
</details>

### ⚡ Very-high tier

<details>
<summary><b>📼 Agent Flight Recorder</b>: records decisions, tool calls, state changes and outcomes for deterministic replay · <a href="tools/flight-recorder">tools/flight-recorder</a></summary>
<br/>

- A recording SDK (context manager, tool/LLM wrappers, decisions, state, spans) that writes crash-safe **IronTrace** with **secret redaction**.
- **Cassette-style deterministic replay** that pinpoints the first diverging event; run diffs, stats, terminal timelines and a **self-contained HTML viewer**.
</details>

<details>
<summary><b>🕸️ Semantic Code Indexer</b>: an AST-backed dependency and semantic search index across repositories · <a href="tools/code-indexer">tools/code-indexer</a></summary>
<br/>

- Full Python `ast` extraction plus a hand-written JS/TS tokenizer and parser; **multi-repo SQLite index**, incremental by sha256, FTS5 when available.
- Hybrid search (weighted keyword ranking over identifier parts + hashed embeddings, pluggable providers).
- Callers/callees, shortest import path, **impact analysis**, **Tarjan import cycles**, dead code, exported as DOT, mermaid or JSON.
</details>

<details>
<summary><b>🎲 Synthetic Scenario Generator</b>: realistic edge cases to stress-test agents and business systems · <a href="tools/scenario-generator">tools/scenario-generator</a></summary>
<br/>

- JSON-Schema-driven generation with **21 edge-case categories**, each labelled valid/invalid by its own validator.
- **Business packs** (AP, AR, bank reconciliation, payroll, expenses, inventory) with **51 labelled anomaly types** in internally consistent books.
- Persona-based agent prompts, a from-scratch **pairwise generator** (23 rows instead of 1,440), mutation fuzzing, and a runner that **shrinks crashes to minimal inputs**.
</details>

<details>
<summary><b>🎯 Objective Verifier</b>: independently determines whether a requested outcome was achieved · <a href="tools/objective-verifier">tools/objective-verifier</a></summary>
<br/>

- **20 check types** (files, JSON paths, CSV, commands, SQLite, HTTP, ports, processes, IronTrace…) composed with all/any/not and weights.
- A plain-English compiler ("out/report.csv exists with at least 10 rows") with confidence per clause.
- **Claim cross-check**: catches agents that say "done" when the evidence disagrees. Outputs markdown, JSON and JUnit, with CI exit codes.
</details>

<details>
<summary><b>📊 Model Capability Profiler</b>: which local model performs best for each task category · <a href="tools/model-profiler">tools/model-profiler</a></summary>
<br/>

- Ollama, any OpenAI-compatible server (llama.cpp, LM Studio, vLLM) and deterministic mocks.
- **8 built-in suites, 143 items**, including code checked by actually running it; 9 scorer kinds.
- Bootstrap confidence intervals, paired significance tests, and a **quality-vs-latency Pareto routing table** exported as a dependency-free `route()` module.
</details>

<details>
<summary><b>🧲 Context Optimizer</b>: the minimum context an agent needs to get the task right · <a href="tools/context-optimizer">tools/context-optimizer</a></summary>
<br/>

- Code-aware chunking (Python `ast`, braces, Markdown sections, chat turns, log windows, trace spans).
- Multi-signal scoring with dependency propagation, MinHash de-duplication and **CELF lazy-greedy selection** with per-chunk compression levels.
- On the bundled benchmark: **0.90 recall at 93% token savings**, versus 0.64 for plain BM25 at the same budget.
</details>

<details>
<summary><b>🧪 Environment Cloner</b>: disposable replicas of execution environments for autonomous experimentation · <a href="tools/environment-cloner">tools/environment-cloner</a></summary>
<br/>

- Captures environment manifests and reports drift between machines; a gitignore-aware **sandbox clone** in one call.
- Run commands inside the clone, take content-addressed **checkpoints and restore** them, fork clones for parallel experiments.
- Diff against the source, export a patch and **apply it back safely** with conflict detection; TTL garbage collection; Dockerfile/devcontainer generation.
</details>

<details>
<summary><b>🖱️ Universal GUI Mapper</b>: desktop controls and accessibility trees as machine-readable interfaces · <a href="tools/gui-mapper">tools/gui-mapper</a></summary>
<br/>

- One canonical UI model with role normalisation across Windows UIA, macOS AX, Linux AT-SPI and HTML/ARIA.
- **Robust selector generation** with uniqueness checks, and a resolver.
- Synthesises **JSON-schema action interfaces** (MCP / OpenAI tool definitions), builds **navigation graphs** from interaction sessions and diffs UI versions to catch broken selectors.
</details>

<details>
<summary><b>🏁 Parallel Experiment Engine</b>: runs competing implementations and selects the objectively superior one · <a href="tools/experiment-engine">tools/experiment-engine</a></summary>
<br/>

- Python callables or external commands, run in isolated process pools with timeouts, crash isolation, CPU time and peak-memory measurement.
- Correctness gate first, then **Mann-Whitney U, Cliff's delta and bootstrap CIs**; only declares a winner when it is significantly better.
- **Successive-halving tournaments** (37% fewer trials on the sorting example), regression gating for CI, and HTML reports with box plots.
</details>

<details>
<summary><b>🌳 Decision Distiller</b>: recurring business judgments as executable decision trees with confidence thresholds · <a href="tools/decision-distiller">tools/decision-distiller</a></summary>
<br/>

- **CART from scratch** with categorical subset splits, class weights and cross-validated cost-complexity pruning.
- Wilson-bound leaf confidence with `ESCALATE_TO_HUMAN` below a threshold chosen to **hit a target accuracy**.
- Exports a **standalone if/else Python module**, rules, mermaid and a policy document; audits inconsistent history, checks written policies, mines rationales and detects drift (PSI).

Real output, learned from 1,200 synthetic expense decisions:

```text
threshold 0.774: automates 90.2% of cases at 92.5% accuracy; the rest -> ESCALATE_TO_HUMAN
IF has_receipt = false AND amount > 72.69 THEN reject  [conf 0.90, n=115]
IF has_receipt = true AND category = entertainment AND employee_level = staff THEN require_approval  [conf 0.87, n=106]
rationales point at factors the features do not capture:
  - 'duplicate' -> reject (38 cases, 100% mispredicted)
```
</details>

<!-- ARSENAL-DETAILS:END -->

<img src="assets/divider.svg" width="100%" alt=""/>

## 🧬 How it fits together

The tools share one lingua franca: **[IronTrace](docs/IRONTRACE.md)**, a tiny JSONL format for
agent runs. The Flight Recorder writes it; the learning and testing tools read it. Everything else
speaks plain JSON, so you can wire any tool into any agent framework in an afternoon.

```mermaid
flowchart LR
    A([🤖 Your agent]) -->|records| FR[Agent Flight Recorder]
    FR -->|IronTrace JSONL| SC[Skill Compiler]
    FR -->|IronTrace JSONL| WD[Workflow Distiller]
    FR -->|IronTrace JSONL| EE[Exception Engine]
    FR -->|IronTrace JSONL| OV[Objective Verifier]
    FR -->|IronTrace JSONL| CO[Context Optimizer]

    SI[Universal State Inspector] -->|JSON-RPC tools| A
    GM[Universal GUI Mapper] -->|action schemas| A
    CI[Semantic Code Indexer] -->|symbol graph| CO
    KC[Executable Knowledge Compiler] -->|callable procedures| A
    CO -->|minimal context| A

    SG[Synthetic Scenario Generator] -->|edge cases| EX[Parallel Experiment Engine]
    MP[Model Capability Profiler] -->|routing table| A
    EC[Environment Cloner] -->|disposable sandboxes| EX
    EX -->|winner| A

    SC -->|tested skills| A
    WD -->|deterministic code| A
    EE -->|regression tests + runbooks| A
    DD[Decision Distiller] -->|decision trees| A
    OV -->|verdict + evidence| A

    classDef learn fill:#2a1606,stroke:#ff8c1a,color:#ffd8b0;
    classDef observe fill:#071f2b,stroke:#4cc9f0,color:#c8f1ff;
    classDef prepare fill:#1c1233,stroke:#b388ff,color:#e6d9ff;
    classDef test fill:#06241c,stroke:#06d6a0,color:#c6fff0;
    class SC,WD,EE,DD learn;
    class FR,SI,CI,GM observe;
    class KC,CO,EC prepare;
    class OV,SG,EX,MP test;
```

<img src="assets/divider.svg" width="100%" alt=""/>

## 🚀 Quickstart

### Unified CLI, MCP server & local Web UI

```bash
pip install irontools               # unified CLI, MCP server, pipelines & local Web UI
pip install "irontools[all]"        # or install with all 15 tool packages (extras: observe, prepare, test, learn)

irontools init                      # scaffold .irontools/ workspace + irontools.toml
irontools doctor                    # check Python, optional extras, and all 15 tools
irontools demo                      # run the end-to-end Record -> Verify -> Compile -> Distill tour
irontools mcp serve                 # start the zero-dep stdio MCP server (see `irontools mcp config`)
irontools ui                        # browse runs, timelines, diffs, exceptions & savings locally
```

Turnkey cross-tool pipelines:

```bash
irontools verify-run path/to/run.jsonl --root . --format github-summary
irontools optimize-traces .irontools/traces/ --out-dir .irontools/artifacts/optimized
irontools context-pack . --query "Fix invoice rounding" --budget 3000
```

### From a repo checkout (zero install step)

```bash
git clone https://github.com/RealDealCPA-VR/IronTools.git
cd IronTools
python -m pip install pytest            # the only thing you need for the test suites
python scripts/test_all.py              # run all 15 tool suites + root conformance/benchmark suites
```

Every tool also runs straight from the repo or installs standalone with its own console script:

```bash
cd tools/flight-recorder
PYTHONPATH=src python -m flight_recorder --help

# or install one package standalone:
python -m pip install -e tools/objective-verifier
irontools-objective-verifier --help
```

<!-- QUICKSTART-DETAILS:START -->

<p align="center">
  <img src="assets/terminal.svg" alt="Animated terminal: record runs, compile a skill, distill LLM calls, catch a false claim" width="92%"/>
</p>

### A five-minute tour

Each command below runs against examples that ship with the tool. Run it from inside that tool's
folder with `PYTHONPATH=src` (PowerShell: `$env:PYTHONPATH="src"`). Every tool README has the full walkthrough.

| Tool | Try this |
|---|---|
| 📼 Flight Recorder | `python -m flight_recorder timeline examples/runs/demo-invoice-failure.jsonl` |
| ⚒️ Skill Compiler | `python -m skill_compiler compile examples/traces/invoice -o build` |
| ⚗️ Workflow Distiller | `python -m workflow_distiller analyze examples/traces/support/train --prices examples/prices.json` |
| 🛡️ Exception Engine | `python -m exception_engine ingest examples/app.log` then `python -m exception_engine clusters` |
| 🎯 Objective Verifier | `python -m objective_verifier check-trace examples/traces/agent_overclaims.jsonl --root examples/workspace` (exits 1: it catches the agent's false claims) |
| 📡 State Inspector | `python -m state_inspector diff examples/snapshots/before.json examples/snapshots/after.json` |
| 📖 Knowledge Compiler | `python -m knowledge_compiler compile examples/ -o inventory.kc.json` then `python -m knowledge_compiler validate inventory.kc.json` |
| 🕸️ Code Indexer | `python -m code_indexer index examples/inventory_py examples/storefront_ts` then `python -m code_indexer cycles` |
| 🧲 Context Optimizer | `python -m context_optimizer eval examples/tasks.json --per-task` |
| 🎲 Scenario Generator | `python -m scenario_generator from-schema examples/schemas/invoice.schema.json --seed 7` |
| 📊 Model Profiler | `python -m model_profiler run -m mock:swift-3b -m mock:atlas-8b -m mock:sage-14b --out runs/demo` |
| 🏁 Experiment Engine | `python -m experiment_engine run examples/sorting/experiment.json --tournament` |
| 🧪 Environment Cloner | `python examples/walkthrough.py` |
| 🖱️ GUI Mapper | `python -m gui_mapper export-tools examples/web/login.html --to mcp` |
| 🌳 Decision Distiller | `python -m decision_distiller train examples/expense_history.csv --label decision --rationale rationale --id report_id --target-accuracy 0.925 --out expense.json` |

<!-- QUICKSTART-DETAILS:END -->

<img src="assets/divider.svg" width="100%" alt=""/>

## 📚 Cookbooks & Recipes

Copy-paste guides for wiring IronTools into real agent stacks, CI pipelines, and cost-reduction loops:

| Guide | What it covers |
|---|---|
| 🤖 **[Claude Code](docs/recipes/claude-code.md)** | Connect `irontools mcp serve` (20 MCP tools), import Claude Code transcripts (`--format claude-code`), verify claims, and launch `irontools ui` |
| 🧩 **[OpenAI, Anthropic & Gemini Agents](docs/recipes/openai-agents.md)** | 2-line duck-typed wrappers (`wrap_openai`, `wrap_anthropic`, `wrap_gemini`, `@trace_tool`), offline log import, replay & live HTTP fallbacks |
| 🚦 **[GitHub Actions CI](docs/recipes/github-actions.md)** | Reusable composite action ([`.github/actions/verify/action.yml`](.github/actions/verify/action.yml)) with SARIF 2.1.0 Code Scanning, JUnit XML & Job Summaries |
| 💸 **[Cost & Context Optimization](docs/recipes/cost-optimization.md)** | Combine `context-pack` (93% token savings), `optimize-traces` (83% calls distilled), `decision-distiller`, and `model-profiler` Pareto routing |

### Standards, specs & benchmarks

- **[IronTrace v1 Specification](docs/IRONTRACE.md)** & **[Canonical Draft 2020-12 JSON Schema](docs/irontrace.v1.schema.json)** — validated across all 4 producers and 7 consumers in [`tests/test_irontrace_conformance.py`](tests/test_irontrace_conformance.py)
- **[CLI, Config & MCP Standard](docs/CLI_STANDARD.md)** — unified exit codes (`0`/`1`/`2`), `--format text|json|md|sarif|junit|github-summary`, `irontools.toml` & `.irontools/` workspace
- **[Reproducible Scale Benchmarks](benchmarks/README.md)** — offline stdlib harness (`python benchmarks/run_benchmarks.py --scale medium --markdown`) covering `code-indexer`, `flight-recorder`, `context-optimizer`, and `workflow-distiller`

<img src="assets/divider.svg" width="100%" alt=""/>

## 🏆 The forge, by the numbers

| | Tool | Source lines | Test lines | Tests | |
|---|---|--:|--:|--:|---|
| 01 | [skill-compiler](tools/skill-compiler) | 3,563 | 1,121 | **70** | `████` |
| 02 | [exception-engine](tools/exception-engine) | 4,633 | 1,844 | **138** | `████████` |
| 03 | [workflow-distiller](tools/workflow-distiller) | 3,349 | 1,426 | **108** | `██████` |
| 04 | [state-inspector](tools/state-inspector) | 5,965 | 2,393 | **280** | `████████████████` |
| 05 | [knowledge-compiler](tools/knowledge-compiler) | 5,322 | 1,400 | **130** | `███████` |
| 06 | [flight-recorder](tools/flight-recorder) | 6,995 | 2,163 | **113** | `██████` |
| 07 | [code-indexer](tools/code-indexer) | 7,760 | 2,128 | **103** | `██████` |
| 08 | [scenario-generator](tools/scenario-generator) | 4,523 | 1,027 | **101** | `██████` |
| 09 | [objective-verifier](tools/objective-verifier) | 3,642 | 1,442 | **142** | `████████` |
| 10 | [model-profiler](tools/model-profiler) | 3,627 | 1,570 | **118** | `███████` |
| 11 | [context-optimizer](tools/context-optimizer) | 3,514 | 1,053 | **78** | `████` |
| 12 | [environment-cloner](tools/environment-cloner) | 3,638 | 1,605 | **125** | `███████` |
| 13 | [gui-mapper](tools/gui-mapper) | 5,070 | 2,589 | **262** | `███████████████` |
| 14 | [experiment-engine](tools/experiment-engine) | 3,572 | 1,425 | **81** | `█████` |
| 15 | [decision-distiller](tools/decision-distiller) | 3,217 | 1,246 | **87** | `█████` |
| — | [irontools (CLI, MCP, UI, conformance)](src/irontools) | 6,839 | 4,062 | **169** | `██████████` |
| | **Total** | **75,229** | **28,494** | **2,105** | 16 / 16 suites green |

Every suite also passes in one combined pytest session. CI runs each suite in isolation, a combined pytest session, and PEP 517 package/CLI install checks on Linux, macOS and Windows with Python 3.10 and 3.13.

<img src="assets/divider.svg" width="100%" alt=""/>

## 🧭 Design principles

| | Principle | What it means in practice |
|---|---|---|
| 🪶 | **Zero runtime dependencies** | Every tool runs on the Python standard library alone. Optional extras (psutil, tree-sitter, tiktoken) are detected and used when present, never required. |
| 🎯 | **Deterministic by default** | Anything random takes a seed. Anything that would call an LLM goes through a pluggable provider with an offline deterministic stand-in, so tests never touch the network. |
| 🔌 | **CLI + API + JSON** | Each tool is a library, a `python -m` CLI and an `irontools-*` console script. Data-producing commands speak `--json`. |
| 🧪 | **Tested like it matters** | Every tool ships unit tests and end-to-end CLI tests, run by CI on Linux, macOS and Windows. |
| 🛡️ | **Safe to hand to an agent** | Tools that execute anything use argv lists, timeouts, sandboxes, dry-run defaults and risk gates. |
| 🧩 | **Small, sharp, composable** | One tool, one job. IronTrace and plain JSON are the glue. |

## 🗂️ Repository layout

```
IronTools/
├── pyproject.toml                # unified irontools meta-package (extras: observe, prepare, test, learn, all)
├── src/irontools/                # unified CLI, native MCP server, cross-tool pipelines & local Web UI
├── tools/                        # fifteen independent packages, one per tool
│   └── <tool>/
│       ├── PLAN.md               # the build-out plan (every box ticked)
│       ├── README.md             # deep-dive docs for the tool
│       ├── src/<pkg>/            # the implementation
│       ├── tests/                # pytest suite
│       └── examples/             # runnable sample inputs
├── docs/
│   ├── IRONTRACE.md              # shared IronTrace v1 agent-run specification
│   ├── irontrace.v1.schema.json  # canonical Draft 2020-12 JSON Schema
│   ├── CLI_STANDARD.md           # exit codes, CI formats, irontools.toml & MCP conventions
│   └── recipes/                  # Claude Code, OpenAI/Anthropic/Gemini, GitHub Actions, Cost Optimization
├── benchmarks/                   # offline reproducible scale benchmarks (run_benchmarks.py)
├── tests/                        # repo-level IronTrace conformance, schema, benchmark & platform suites
├── .github/
│   ├── actions/verify/           # reusable GitHub Action for PR/CI verification
│   └── workflows/                # ci.yml (3 OS x 2 Python versions) & release.yml (PyPI OIDC)
├── assets/                       # animated SVG artwork (generated by scripts/gen_art.py)
├── scripts/                      # test_all.py, gen_art.py, checkpoint.sh
└── CONVENTIONS.md                # engineering rules every tool follows
```

## 🤝 Contributing

1. Read [CONTRIBUTING.md](CONTRIBUTING.md) and [CONVENTIONS.md](CONVENTIONS.md).
2. Pick a tool, read its `PLAN.md`, and look at the **Future work** section for open ideas.
3. Keep it stdlib-only, keep it deterministic, keep the suite green: `python scripts/test_all.py -k <tool>`.

## 📜 Releases, Security & License

- **Changelog**: [CHANGELOG.md](CHANGELOG.md)
- **Security policy & vulnerability reporting**: [SECURITY.md](SECURITY.md)
- **Contributing & release process**: [CONTRIBUTING.md](CONTRIBUTING.md)
- **License**: [MIT](LICENSE). Forge freely.

<p align="center">
  <img src="assets/divider.svg" width="60%" alt=""/>
  <br/>
  <sub>Built in the forge, one hammer strike at a time. ⚒️</sub>
</p>
