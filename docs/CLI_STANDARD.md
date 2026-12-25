# IronTools CLI, Config & MCP Standard

This document defines the shared command-line interface, output format, configuration, and
Model Context Protocol (MCP) conventions across the unified `irontools` CLI and all fifteen
individual `irontools-*` packages.

## 1. Entry points & discovery

| Entry point | Scope | Example |
|---|---|---|
| `irontools` | Unified dispatcher, pipelines, MCP server, Web UI | `irontools verify-run run.jsonl --root .` |
| `irontools <tool-name> [args...]` | Transparent dispatch to any of the 15 tools (hyphenated or underscored) | `irontools flight-recorder validate run.jsonl` |
| `irontools-<tool-name>` | Standalone per-tool console script | `irontools-objective-verifier verify spec.json` |
| `python -m <package>` | Direct module invocation (zero-install repo checkout or installed) | `python -m workflow_distiller analyze traces/` |
| `irontools-mcp` / `irontools mcp serve` | Stdio MCP JSON-RPC 2.0 server | `irontools mcp serve --workspace .` |

Every CLI supports `--version` and `--help`, runs cleanly on Windows (including CP1252 consoles),
macOS, and Linux, and uses explicit UTF-8 I/O.

## 2. Standard exit codes

| Exit code | Meaning | Typical examples |
|---:|---|---|
| `0` | Success / check passed / objective achieved | Clean validation, `ACHIEVED` verdict, zero import cycles, no regressions |
| `1` | Check, verdict, or gate failed | False agent claim (`verify-run` / `check-trace`), `NOT_ACHIEVED` verdict, `--fail` cycles/dead code found, validation failure |
| `2` | Usage, CLI argument, config, or input error | Missing file, malformed JSON/TOML, unknown flag, invalid mode |

> **Tool-specific nuanced codes:** Individual tools may expose finer-grained non-zero codes where
> their domain distinguishes special states (for example, `objective-verifier` returns `3` for
> `INCONCLUSIVE`/`unverifiable`, and `experiment-engine compare --fail-on-regression` returns `3`
> when a statistical regression is detected). Unified pipelines (`irontools verify-run`,
> `irontools optimize-traces`, `irontools context-pack`) normalize outcomes to `0` (pass), `1`
> (failed check/verdict), and `2` (bad input/usage).

## 3. Output formats (`--format` and `--json`)

Tools and pipelines that emit structured reports or CI gate verdicts standardize on:

```text
--format text | json | md | sarif | junit | github-summary
```

- **`text`**: Concise, ASCII/CP1252-safe terminal output (default for interactive commands).
- **`json`**: Deterministic UTF-8 JSON for programmatic piping. Existing `--json` flags remain
  100% backwards-compatible aliases for `--format json`.
- **`md`**: Clean GitHub-Flavored Markdown report.
- **`sarif`**: [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html)
  JSON (`$schema`, `version: "2.1.0"`, `runs[].tool.driver.rules`, `runs[].results`) for GitHub
  Code Scanning and security/quality dashboards.
- **`junit`**: Valid JUnit XML (`<testsuites><testsuite><testcase>`) with `<failure>` elements
  and strict XML escaping for CI test reporters.
- **`github-summary`**: Compact Markdown tables and status badges designed to be appended directly
  to `$GITHUB_STEP_SUMMARY`.

Where supported, `--out <path>` writes the rendered report to disk (creating parent directories as
needed) instead of stdout, and errors/diagnostics always go to `stderr` so `stdout` remains clean
for piping.

### Tools supporting CI/CD native formats

| Command | Formats |
|---|---|
| `irontools verify-run` | `text`, `json`, `md`, `sarif`, `junit`, `github-summary` |
| `irontools-objective-verifier verify` / `check-trace` | `text`, `json`, `md`, `sarif`, `junit`, `github-summary` |
| `irontools-experiment-engine run` / `gate` / `compare` / `report` | `text`, `json`, `md`, `sarif`, `junit`, `github-summary` |
| `irontools-exception-engine clusters` / `report` / `test-rules` | `text`, `json`, `md`, `sarif`, `junit`, `github-summary` |
| `irontools-code-indexer cycles` / `dead` | `text`, `json`, `md`, `sarif`, `junit`, `github-summary` |

## 4. Workspace layout (`.irontools/`) and `irontools.toml`

Running `irontools init [--dir .]` scaffolds an idempotent local workspace:

```text
.irontools/
├── traces/          # IronTrace JSONL recordings
├── artifacts/       # Verification, distillation, and compiled skill outputs
└── cache/           # SQLite indexes & cached state
irontools.toml       # Project-level IronTools configuration
```

### Configuration discovery

1. Explicit `--config <path>` (highest precedence).
2. Auto-discovered `irontools.toml` walking upwards from the current working directory.
3. Built-in deterministic defaults (zero config required).

IronTools reads `irontools.toml` with stdlib `tomllib` on Python 3.11+ and a built-in zero-dependency
TOML fallback parser on Python 3.10.

### Example `irontools.toml`

```toml
[workspace]
name = "workspace"
traces_dir = ".irontools/traces"
artifacts_dir = ".irontools/artifacts"
cache_dir = ".irontools/cache"

[verify]
format = "text"
fail_on_warnings = false

[optimize]
min_examples = 2
accuracy_threshold = 1.0

[context]
default_budget = 4000
strategy = "optimizer"

[ui]
host = "127.0.0.1"
port = 8765

[mcp]
workspace = "."
```

## 5. MCP server conventions

IronTools ships a zero-dependency native MCP server (`irontools mcp serve` / `irontools-mcp`):

- **Transport:** JSON-RPC 2.0 over `stdio`, supporting both newline-delimited JSON-RPC frames
  (MCP 2024-11-05+ stdio transport) and `Content-Length:` headers.
- **Clean stdout invariant:** `stdout` carries exclusively valid JSON-RPC frames. Any diagnostic
  or startup messages go strictly to `stderr`.
- **Lifecycle methods:** `initialize` (`protocolVersion`, `capabilities`, `serverInfo`),
  `notifications/initialized`, `ping`, `tools/list`, `tools/call`, `resources/list`,
  `resources/read`.
- **Tool naming:** `<tool_pkg>_<action>` in snake_case (for example, `flight_recorder_validate`,
  `objective_verifier_check_trace`, `code_indexer_search`, `context_optimizer_pack`,
  `workflow_distiller_analyze`, `exception_engine_analyze`, `state_inspector_snapshot`,
  `gui_mapper_export_tools`).
- **Safety boundary:** Exposed MCP tools default to safe read, verify, and analysis operations,
  declare strict JSON Schema `inputSchema` objects, and return structured JSON text payloads with
  `isError: true` on domain/input errors rather than crashing the server process.
- **Resources:** `irontools://catalog` (all 15 tools + metadata) and `irontools://irontrace-spec`
  ([IronTrace v1 specification](IRONTRACE.md)).
- **Client configuration helper:** `irontools mcp config --client claude-code|cursor|codex|antigravity|generic`
  prints ready-to-paste client configuration snippets.

## See also

- [CONVENTIONS.md](../CONVENTIONS.md) — package layout and engineering rules
- [docs/IRONTRACE.md](IRONTRACE.md) and [docs/irontrace.v1.schema.json](irontrace.v1.schema.json) — shared trace specification & Draft 2020-12 JSON Schema
- [docs/recipes/claude-code.md](recipes/claude-code.md) — MCP & trace verification with Claude Code
- [docs/recipes/github-actions.md](recipes/github-actions.md) — CI/CD gating with SARIF, JUnit & Job Summaries
