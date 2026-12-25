# IronTools Engineering Conventions

Every tool in `tools/` is an independent, installable Python package. These rules keep the
fifteen tools consistent, composable and easy to test.

## Layout

```
tools/<tool-dir>/
├── README.md            # what it does, quickstart, CLI reference, Python API, architecture
├── PLAN.md              # the build-out plan, phases with checkboxes (all checked when done)
├── pyproject.toml       # setuptools, requires-python >= 3.10, console script entry point
├── src/<package>/
│   ├── __init__.py      # public API + __version__
│   ├── __main__.py      # `python -m <package>` -> cli.main()
│   ├── cli.py           # argparse CLI, subcommands, --json output where useful
│   └── ...              # core modules
├── examples/            # runnable sample inputs (traces, docs, logs, ...)
└── tests/               # pytest suite; must pass with `python -m pytest tools/<tool-dir>`
```

## Rules

1. **Runtime dependencies: Python standard library only.** Optional extras are allowed
   (e.g. `psutil`, `tree-sitter`) but must be imported lazily and the tool must degrade
   gracefully without them. Tests must pass with only `pytest` installed.
2. **Python 3.10+**, type hints everywhere, `from __future__ import annotations`.
3. **Deterministic by default.** Anything random takes a `seed`. Anything that would call an
   LLM goes through a pluggable `Model`/`Provider` protocol with a deterministic offline
   implementation used in tests. No network access in tests.
4. **Every tool has a CLI** (`irontools-<name>` console script, `python -m <package>`, and
   dispatch via `irontools <name>`) plus a Python API. Follow the
   [CLI, Config & MCP Standard](docs/CLI_STANDARD.md): standard exit codes (`0` pass/success,
   `1` check/verdict/gate failed, `2` usage/input error), backwards-compatible `--json` alongside
   `--format text|json|md|sarif|junit|github-summary` on CI/report commands, `.irontools/` +
   `irontools.toml` workspace config, and clean stdout JSON-RPC 2.0 for MCP tools.
5. **Tests**: each tool ships a real pytest suite (unit + an end-to-end CLI test) runnable
   from the repo root: `python -m pytest tools/<tool-dir> -q`. Repo-level conformance, schema,
   benchmark, and platform tests live in `tests/` and run alongside all 15 tool suites via
   `python scripts/test_all.py` (supports `-k root`, `-k <tool>`, and `--combined`). Tool tests
   import their package via `tests/conftest.py`, which guards and inserts `src/` onto `sys.path`,
   so no install step is needed. Shared fixture names (such as `examples_dir`) must resolve
   relative to `request.path` so sibling tools never shadow each other in a combined pytest session.
6. **Interoperability**: tools that consume or produce agent run data use the
   [IronTrace format](docs/IRONTRACE.md) validated against the canonical Draft 2020-12 schema
   ([docs/irontrace.v1.schema.json](docs/irontrace.v1.schema.json)) and enforced across all
   producers and consumers by [tests/test_irontrace_conformance.py](tests/test_irontrace_conformance.py).
7. **Safety**: tools that execute code or commands (Environment Cloner, Experiment Engine,
   Skill Compiler test runner, Knowledge Compiler procedures) run them in subprocesses with
   timeouts, inside temp directories, never with `shell=True` on untrusted input, and support
   a dry-run mode.
8. **Windows, macOS and Linux** must all work: use `pathlib`, `sys.executable`, explicit
   `encoding="utf-8"` for text file I/O, and no POSIX-only calls without a fallback.

## Package map

| Directory | Package | CLI |
|---|---|---|
| `tools/skill-compiler` | `skill_compiler` | `irontools-skill-compiler` |
| `tools/exception-engine` | `exception_engine` | `irontools-exception-engine` |
| `tools/workflow-distiller` | `workflow_distiller` | `irontools-workflow-distiller` |
| `tools/state-inspector` | `state_inspector` | `irontools-state-inspector` |
| `tools/knowledge-compiler` | `knowledge_compiler` | `irontools-knowledge-compiler` |
| `tools/flight-recorder` | `flight_recorder` | `irontools-flight-recorder` |
| `tools/code-indexer` | `code_indexer` | `irontools-code-indexer` |
| `tools/scenario-generator` | `scenario_generator` | `irontools-scenario-generator` |
| `tools/objective-verifier` | `objective_verifier` | `irontools-objective-verifier` |
| `tools/model-profiler` | `model_profiler` | `irontools-model-profiler` |
| `tools/context-optimizer` | `context_optimizer` | `irontools-context-optimizer` |
| `tools/environment-cloner` | `environment_cloner` | `irontools-environment-cloner` |
| `tools/gui-mapper` | `gui_mapper` | `irontools-gui-mapper` |
| `tools/experiment-engine` | `experiment_engine` | `irontools-experiment-engine` |
| `tools/decision-distiller` | `decision_distiller` | `irontools-decision-distiller` |
