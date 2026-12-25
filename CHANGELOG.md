# Changelog

All notable changes to **IronTools** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-25

Initial public release of **IronTools** — fifteen zero-runtime-dependency Python 3.10+ instruments, a unified CLI, a native MCP server, cross-tool pipelines, a local Web dashboard, and the canonical IronTrace v1 specification.

### Added

#### Unified platform (`irontools`)
- **Unified meta-package & CLI** (`irontools`): `list`, `doctor` (with `--strict`), `init` (`.irontools/` workspace + `irontools.toml`), `demo` (60-second Record → Verify → Compile → Distill tour), `completions` (`bash`, `zsh`, `powershell`), and seamless direct dispatch (`irontools <tool> ...`).
- **Stage extras** in `pyproject.toml`: `irontools[observe]`, `irontools[prepare]`, `irontools[test]`, `irontools[learn]`, and `irontools[all]`.
- **Native stdlib MCP server** (`irontools mcp serve` / `irontools-mcp`): zero-dependency JSON-RPC 2.0 over stdio exposing **20 MCP tools** plus the `irontools://irontrace-schema` resource (with embedded wheel-safe fallback) and `irontools mcp config` for Claude Code, Cursor, Codex, Antigravity, and generic clients.
- **Turnkey cross-tool pipelines**:
  - `irontools verify-run`: validates IronTrace, cross-checks agent claims against workspace evidence, and clusters failures.
  - `irontools optimize-traces`: distills deterministic LLM calls, compiles skills, and computes ROI savings.
  - `irontools context-pack`: indexes a repository symbol graph and selects minimal token-budgeted context.
- **Self-contained local Web Dashboard** (`irontools ui`): zero-CDN dark dashboard on `127.0.0.1` for browsing IronTrace runs, timelines, run diffs, exception clusters/runbooks, workflow savings, interactive **Verify** and **Decisions** views, **Profiler** (zero-dependency inline SVG Pareto scatter chart), and catalog health.

#### The 15 zero-dependency tools
- **Observe**:
  - `irontools-flight-recorder` (`flight_recorder`): crash-safe IronTrace recorder, deterministic cassette replay, secret redaction, run diffs, terminal timelines, HTML viewer, 2-line duck-typed wrappers (`wrap_openai`, `wrap_anthropic`, `wrap_gemini`, `@trace_tool`), and zero-code trace importers (`otel`, `openai`, `anthropic`, `gemini`, `claude-code`, `langgraph`, `auto`).
  - `irontools-state-inspector` (`state_inspector`): cross-platform snapshots, diffs, queries, health checks, and JSON-RPC 2.0 server across processes, ports, services, runtimes, environment (masked), SQLite, dependencies, and git state.
  - `irontools-code-indexer` (`code_indexer`): incremental SQLite AST/polyglot index (Python, JS/TS, Go, Rust, Java, C#), hybrid search, callers/callees, shortest import path, impact analysis, Tarjan import-cycle detection, and DOT/Mermaid/JSON export.
  - `irontools-gui-mapper` (`gui_mapper`): canonical accessibility model across Windows UIA, macOS AX, Linux AT-SPI, HTML/ARIA, and live Chromium CDP WebSocket capture, robust selector generation, MCP/OpenAI tool export, navigation graphs, and UI diffing.
- **Prepare**:
  - `irontools-context-optimizer` (`context_optimizer`): code/doc/chat/log/trace chunking, dependency propagation, MinHash deduplication, and CELF lazy-greedy selection with compression levels.
  - `irontools-knowledge-compiler` (`knowledge_compiler`): parses Markdown/reST/plain runbooks into typed procedures, ~45 safety/risk rules (`KC101–KC170`), sandboxed execution, and MCP/OpenAI/Python export.
  - `irontools-environment-cloner` (`environment_cloner`): manifest capture, drift reports, gitignore-aware sandbox clones (with copy-on-write / hardlink / reflink adapters), content-addressed checkpoints, patch apply with conflict detection, TTL GC, and Dockerfile/devcontainer generation.
- **Test**:
  - `irontools-objective-verifier` (`objective_verifier`): 20 evidence check types, plain-English objective compiler, claim cross-checking against IronTrace, and CI exit codes.
  - `irontools-scenario-generator` (`scenario_generator`): JSON-Schema edge-case generation (21 categories), 6 business accounting packs (51 labelled anomaly types), pairwise combinatorial generator, mutation fuzzing, and crash shrinking.
  - `irontools-experiment-engine` (`experiment_engine`): isolated process-pool benchmarking, correctness gates, Mann-Whitney U / Cliff's delta / bootstrap CIs, successive-halving tournaments, regression gating, and HTML box-plot reports.
  - `irontools-model-profiler` (`model_profiler`): 8 built-in suites (143 items), 9 scorers, Ollama / OpenAI / Anthropic / Gemini / OpenAI-compatible HTTP providers + deterministic mocks, bootstrap CIs, and Pareto `route()` codegen.
- **Learn**:
  - `irontools-skill-compiler` (`skill_compiler`): multi-run alignment, parameter/loop/condition generalization, `skill.py` + `SKILL.md` + generated replay tests, sandboxed validation gate, and semver publishing.
  - `irontools-workflow-distiller` (`workflow_distiller`): prompt-template induction, 9 verified deterministic synthesizers, leave-one-out confidence, token/latency/cost ROI, and Python `route()` codegen with live or mock LLM fallback.
  - `irontools-exception-engine` (`exception_engine`): traceback/log/logfmt/JSON/IronTrace ingestion, stack fingerprinting, SQLite clustering, regression-test synthesis, JSON rule engine, and 13 failure-class remediation runbooks.
  - `irontools-decision-distiller` (`decision_distiller`): CART from scratch with cost-complexity pruning, Wilson-bound confidence thresholds with `ESCALATE_TO_HUMAN`, standalone Python/policy export, consistency auditing, rationale mining, and PSI drift detection.

#### Standards, CI/CD, conformance & release engineering
- **Canonical IronTrace v1**: specification ([docs/IRONTRACE.md](docs/IRONTRACE.md)), Draft 2020-12 JSON Schema ([docs/irontrace.v1.schema.json](docs/irontrace.v1.schema.json)), and cross-tool conformance suite ([tests/test_irontrace_conformance.py](tests/test_irontrace_conformance.py)) covering all 4 producers, all 6 trace importers, all 7 consumers, and every committed example trace.
- **CI output formats & GitHub Action**: unified `--format text|json|md|sarif|junit|github-summary` (SARIF 2.1.0, JUnit XML, GitHub Step Summaries) documented in [docs/CLI_STANDARD.md](docs/CLI_STANDARD.md), plus reusable composite action ([.github/actions/verify/action.yml](.github/actions/verify/action.yml)).
- **Reproducible benchmarks & cookbooks**: offline scale benchmark harness ([benchmarks/run_benchmarks.py](benchmarks/run_benchmarks.py)) and 4 integration recipes ([docs/recipes/](docs/recipes/claude-code.md)).
- **Release engineering & packaging**: PEP 639 `MIT` SPDX license metadata (`license-files = ["LICENSE"]`) and PEP 561 `py.typed` typing markers across all 16 packages, version-parity verifier ([scripts/verify_versions.py](scripts/verify_versions.py)), staged PyPI distribution builder with relative link rewriting and `SHA256SUMS.txt` ([scripts/build_dists.py](scripts/build_dists.py)), multi-OS/Python CI matrix, GitHub Release automation, and OIDC PyPI publishing.
