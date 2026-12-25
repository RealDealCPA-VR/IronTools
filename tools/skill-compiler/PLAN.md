# Skill Compiler — Build-out Plan

## Goal

Turn successful agent executions (IronTrace runs) into **reusable, tested skills**: a
generalized tool-call program with parameters, a readable `skill.py`, a `SKILL.md` for
humans and agents, a machine-readable `skill.json`, and generated tests that replay
every source trace. Only skills whose tests pass are published to a versioned library.

## Users

- **Agent builders** who want to stop paying an LLM to rediscover the same procedure.
- **Platform teams** curating a library of vetted skills with semantic versions.
- **Other IronTools**: the Flight Recorder produces the input traces; the Workflow
  Distiller can later remove the remaining LLM steps from a compiled skill.

## Scope

In scope: trace loading/filtering, program extraction, dataflow generalization, loop
detection, multi-trace alignment with optional steps and learned conditions, code
generation, generated pytest suites, a subprocess validation gate, quality scoring, a
skill library with semver and change reports, and a CLI. Out of scope: nested loops,
optional steps inside loop bodies, branching on tool outputs (see Future work).

## Architecture

```mermaid
flowchart TD
    T[(IronTrace runs)] --> L[trace.py loader]
    L --> E[extract.py<br/>filter + steps]
    E --> LP[loops.py<br/>detect & fold for-each]
    LP --> A[align.py<br/>LCS multi-trace alignment]
    A --> G[generalize.py<br/>bindings, params, conditions, outcome]
    G --> P[program.py<br/>Program spec]
    P --> X[executor.py<br/>self-check vs traces]
    P --> C[codegen.py<br/>skill.py, SKILL.md, tests]
    X --> Q[quality.py]
    C --> V[gate.py<br/>pytest in subprocess]
    V -->|pass| LIB[library.py<br/>index.json + semver]
    Q --> LIB
```

### Modules (`src/skill_compiler/`)

| Module | Responsibility |
|---|---|
| `trace.py` | minimal stand-alone IronTrace reader (no cross-tool imports) |
| `extract.py` | reject unusable runs (status, truncation, no tool calls); turn tool/LLM calls into `RawStep`s; drop recovered failed calls |
| `values.py` | expression AST (`const`, `ref`, `template`, `join`, `len`, `num`, `object`, `array`), source enumeration, candidate generation, evaluation |
| `loops.py` | detect repeated blocks iterating a list output/input (for-each), fold single/zero-iteration loops using learned signatures |
| `align.py` | progressive LCS alignment of node signatures across traces → slots with presence sets |
| `generalize.py` | propose-from-one / verify-on-all binding of every argument, loop source and outcome; parameter schema; optional-step conditions; promotion of unbindable varying values to parameters |
| `program.py` | `Program`, `StepSlot`, `LoopSlot`, `Parameter` dataclasses with JSON round-trip |
| `executor.py` | interpreter for programs + `MockTools` built from recorded results (self-check) |
| `codegen.py` | readable `skill.py`, `SKILL.md`, `skill.json`, `skill_checks.py` + fixtures |
| `quality.py` | score + breakdown + grade, rejection reasons |
| `gate.py` | run generated tests in a temp copy via `sys.executable -m pytest` with timeout; dry-run |
| `library.py` | publish, semantic versions, `index.json`, spec diff / change report |
| `compiler.py` | orchestration: `compile_traces()` → `CompileResult` |
| `cli.py` | argparse CLI |

## Data formats

- **Input**: IronTrace v1 (`docs/IRONTRACE.md`). `llm_call` events become steps of the
  pseudo-tool `llm` (args `{"prompt": ...}`) unless `--no-llm`.
- **Expressions** (JSON): `{"const": v}`, `{"ref": "params.dir"}`,
  `{"ref": "s1.output", "path": [0, "name"]}`, `{"ref": "item", "path": ["id"]}`,
  `{"template": [expr | {"lit": str}, ...]}`, `{"join": ref, "sep": ", "}`,
  `{"len": ref}`, `{"num": ref, "as": "float"}`, `{"object": {...}}`, `{"array": [...]}`.
- **skill.json**: `{name, version, description, parameters (JSON Schema), program: {steps},
  returns, source_traces, quality, tools, compiler}`.
- **Library**: `<lib>/index.json` = `{skills: {name: {latest, versions: [{version, created,
  quality, changes, path}]}}}`, packages in `<lib>/<name>/<version>/`.

## CLI surface (`irontools-skill-compiler` / `python -m skill_compiler`)

| Command | Purpose |
|---|---|
| `compile TRACES... -o DIR` | build a skill package (self-checked), print quality / rejections |
| `test PKG` | run the package's generated tests in a subprocess (validation gate) |
| `publish PKG --library LIB` | gate + version bump + index update + change report |
| `list --library LIB` | list published skills |
| `show NAME[@VER] \| PKG` | show a skill summary and SKILL.md |
| `diff A B` | structural diff between two skill specs |

`--json` on all data commands.

## Phases

### Phase 1 — core model
- [x] `trace.py` loader and `extract.py` step extraction + run rejection reasons
- [x] `values.py` expression AST, evaluation, source enumeration
- [x] `program.py` dataclasses with JSON round-trip

### Phase 2 — engines
- [x] candidate generation: exact, nested paths, numeric conversion, len, string templates (greedy cover), list joins
- [x] `loops.py` for-each detection over list outputs/inputs (scalar and dict items), 0/1-iteration folding
- [x] `align.py` LCS progressive alignment, optional slots
- [x] `generalize.py` verify-on-all bindings, constants, parameter schema, conditions for optional steps, unbindable → parameters
- [x] outcome generalization (return expression)
- [x] `executor.py` interpreter + `MockTools`, self-check against every trace
- [x] `quality.py` scoring + rejection reasons (failed runs, inconsistent sequences, self-check failure)

### Phase 3 — outputs and CLI
- [x] `codegen.py` readable `skill.py` (`run(params, tools)`), `SKILL.md` with frontmatter, `skill.json`, generated pytest checks + fixtures
- [x] `gate.py` subprocess test runner with timeout and dry-run
- [x] `library.py` publish, semver bump (major/minor/patch) with change report, index.json, list/show/diff
- [x] `cli.py` with compile/test/publish/list/show/diff

### Phase 4 — tests, examples, docs
- [x] unit tests per engine; end-to-end CLI tests via subprocess
- [x] examples: invoice traces (copied Flight Recorder samples), backup traces (optional step + condition), issue-triage traces (loop over dict items), generator script, published sample library
- [x] README

## Test strategy

- Unit tests for candidate generation and template cover on hand-built contexts.
- Loop detection on synthetic step lists (2-iteration, 3-iteration, dict items, folding
  of 1- and 0-iteration traces).
- Alignment: optional steps, insertion order, inconsistent traces → rejection.
- Interpreter vs generated code: both run every source trace through `MockTools` and must
  produce the recorded call sequence and outcome.
- Gate: generated tests pass in a subprocess; a deliberately corrupted `skill.py` fails
  and blocks publishing.
- Library: first publish 1.0.0; recompiling with an extra trace that adds an optional step →
  minor bump with a change list; identical → unchanged.

## Risks

| Risk | Mitigation |
|---|---|
| Coincidental bindings (short strings, small ints) | minimum substring length, trivial-value filter, verification across every instance |
| Over-fitting to one trace | bindings are preferred over constants even with one trace; quality score reports generality |
| Generated code executing untrusted values | values are embedded with `repr`/JSON, never `eval`; tests run in a temp dir subprocess with timeout |
| Tool outputs that are not JSON-equal after round trip | fixtures and mocks compare JSON-normalized values |

## Future work

- Nested loops and optional steps inside loop bodies.
- Branch learning from tool outputs (if/else on result values).
- Emitting skills for other runtimes (TypeScript, MCP server manifests).
