# Universal State Inspector — Build-out Plan

## Goal

Give autonomous agents (and the humans supervising them) **structured, machine-readable
visibility into the state of a machine and a project**: which processes are running, which
ports are open and who owns them, which services are up, which runtimes are installed, what
the environment looks like, what databases exist, which dependencies are declared vs.
installed, and what state the git repository is in. Everything is returned as typed
dataclasses that serialise to JSON, can be snapshotted, diffed, queried and served to agents
over a JSON-RPC (MCP-style) stdio interface.

## Users

- **Agents** that need to answer "is the dev server up?", "what owns port 5432?", "is
  `requests` installed and at which version?" without screen-scraping shell output.
- **Agent harnesses** that want a before/after snapshot of a machine around an agent run
  (pairs well with the Flight Recorder and Environment Cloner).
- **Developers** debugging "works on my machine" problems.

## Scope

In scope:

- Collectors: system, processes, network listeners, services, runtimes, environment
  variables (masked), databases (SQLite introspection + well-known DB ports), dependencies
  (manifests + installed Python distributions), git repository state.
- Each collector: typed dataclasses, independent fault tolerance (errors captured, never
  raised), subprocess timeouts, OS-specific backends, optional `psutil` acceleration.
- Pure parsers for every command output we consume (`tasklist /fo csv`, `ps`, `netstat -ano`,
  `ss -ltnup`, `lsof -i`, `sc query`, `systemctl list-units`, `launchctl list`,
  `git status --porcelain=v2 --branch`) so they can be tested with captured samples.
- Snapshot document (versioned JSON), save/load, diff.
- Query engine (high-level functions + tiny path query language).
- Health checks (port responds, file fresh, process alive, http ok, command succeeds).
- Agent interface: tool catalog with JSON-schema definitions; stdio JSON-RPC 2.0 server
  implementing `initialize`, `tools/list`, `tools/call`.
- CLI: `snapshot`, `show`, `diff`, `query`, `health`, `deps`, `serve`, `tools`.

Out of scope (see Future work): remote hosts, container introspection beyond `docker
--version`, kernel-level tracing.

## Architecture

```mermaid
flowchart LR
    subgraph Backends
      CMD[runner.run_command<br/>timeouts, no shell]
      PS[psutil optional]
      FS[filesystem / sqlite3 / importlib.metadata]
    end
    subgraph Parsers
      P1[parse_tasklist_csv / parse_ps]
      P2[parse_netstat / parse_ss / parse_lsof]
      P3[parse_sc_query / parse_systemctl / parse_launchctl]
      P4[parse_requirements / pyproject / package.json / go.mod / Cargo / locks]
      P5[parse_git_status_v2]
    end
    subgraph Collectors
      C[system, processes, network, services,<br/>runtimes, environment, databases,<br/>dependencies, git]
    end
    CMD --> Parsers --> C
    PS --> C
    FS --> C
    C --> SNAP[Snapshot v1 JSON]
    SNAP --> DIFF[diff engine]
    SNAP --> Q[query engine + path language]
    Q --> HEALTH[health checks]
    Q --> TOOLS[tool catalog]
    TOOLS --> RPC[JSON-RPC 2.0 stdio server]
    SNAP --> CLI
    DIFF --> CLI
    Q --> CLI
    RPC --> CLI
```

### Modules (`src/state_inspector/`)

| Module | Responsibility |
|---|---|
| `models.py` | Dataclasses for every record + `to_dict` / `from_dict` helpers |
| `runner.py` | `run_command(argv, timeout)` → `CommandResult`; never raises; `which()` |
| `masking.py` | Secret detection for env var names/values, masking |
| `parsers/processes.py` | `tasklist` CSV, `ps` output |
| `parsers/network.py` | `netstat -ano` (Windows), `netstat -tulpn`/`-an` (POSIX), `ss`, `lsof` |
| `parsers/services.py` | `sc query`, PowerShell `Get-Service` CSV/JSON, `systemctl`, `launchctl` |
| `parsers/manifests.py` | requirements, pyproject, setup.cfg, package.json, package-lock, poetry.lock, uv.lock, go.mod, Cargo.toml; version spec checks |
| `parsers/git.py` | `git status --porcelain=v2 --branch`, `git log` record |
| `collectors/*.py` | one module per collector, each `collect(**opts) -> CollectorResult` |
| `snapshot.py` | build/save/load snapshot, schema version, collector registry |
| `diff.py` | diff two snapshots by collector with keyed matching |
| `query.py` | high-level questions + path query language |
| `health.py` | health check specs and runners |
| `tools.py` | tool catalog (JSON schema) and dispatcher |
| `server.py` | stdio JSON-RPC 2.0 server |
| `cli.py` | argparse CLI |

## Data formats

### Snapshot (version 1)

```json
{
  "schema": "irontools.state-inspector/snapshot",
  "version": 1,
  "created": 1766600000.0,
  "host": "devbox",
  "platform": "win32",
  "root": "C:/proj",
  "collectors": {
    "system":    {"ok": true, "duration_ms": 12.1, "error": null, "warnings": [], "data": {...}},
    "processes": {"ok": true, "data": [ {"pid": 4, "name": "System", ...} ]},
    "...": {}
  }
}
```

Each collector result is `{ok, duration_ms, error, warnings, backend, data}`.

### Path query language

`collectors.processes.data[name~"^python"].pid`, `network[port=5432]`, `dependencies.data.missing[*].name`.
Grammar: dotted segments; `[n]` index; `[*]` wildcard; `[field=value]`, `[field!=value]`,
`[field~regex]`, `[field>n]`, `[field<n]` filters. Shorthand: a leading collector name is
expanded to `collectors.<name>.data`.

## CLI surface

```
irontools-state-inspector snapshot [-c system,processes,...] [--root DIR] [-o FILE] [--json]
irontools-state-inspector show FILE [--collector NAME] [--json]
irontools-state-inspector diff OLD NEW [--json]
irontools-state-inspector query EXPR [--snapshot FILE] | query port-owner 8080 | ...
irontools-state-inspector health --port 8080 --file x --max-age 60 --process python --json
irontools-state-inspector deps [--root DIR] [--json]
irontools-state-inspector serve            # JSON-RPC over stdio
irontools-state-inspector tools [--format mcp|openai]
```

## Phases

### Phase 1 — core model
- [ ] `models.py` dataclasses for all records + CollectorResult + serialisation
- [ ] `runner.py` safe subprocess wrapper with timeouts and `which`
- [ ] `masking.py` secret masking for env vars
- [ ] package skeleton, `pyproject.toml`, `__main__`, conftest

### Phase 2 — engines
- [ ] parsers: processes (tasklist csv, ps)
- [ ] parsers: network (netstat Windows/POSIX, ss, lsof)
- [ ] parsers: services (sc query, Get-Service json, systemctl, launchctl)
- [ ] parsers: manifests (requirements, pyproject, setup.cfg, package.json, package-lock, poetry.lock, uv.lock, go.mod, Cargo.toml) + version specifier evaluation
- [ ] parsers: git porcelain v2
- [ ] collectors: system, processes, network, services, runtimes, environment, databases, dependencies, git — each fault tolerant, psutil optional
- [ ] snapshot build / save / load (versioned)
- [ ] diff engine
- [ ] query engine (high-level functions + path language)
- [ ] health checks (port, http, file freshness, process alive, command)

### Phase 3 — CLI / outputs / agent interface
- [ ] tool catalog with JSON schemas (MCP + OpenAI formats)
- [ ] stdio JSON-RPC 2.0 server (initialize, tools/list, tools/call, ping)
- [ ] CLI subcommands snapshot, show, diff, query, health, deps, serve, tools
- [ ] human-readable text renderers + `--json`

### Phase 4 — tests / examples / docs
- [ ] parser tests fed with captured samples for Windows, Linux and macOS
- [ ] collector tests using temp SQLite DBs and temp project dirs
- [ ] snapshot/diff/query/health tests
- [ ] JSON-RPC server tests (in-process and subprocess)
- [ ] CLI end-to-end tests via `python -m state_inspector`
- [ ] live smoke test that only asserts structure
- [ ] examples: sample project, two snapshots for diffing, JSON-RPC request script
- [ ] README with quickstart, CLI reference, API, interop notes

## Test strategy

- **Parsers** are pure functions over strings; each gets captured output samples for every OS
  (stored in `tests/samples/`).
- **Collectors** take injectable `runner` callables so tests can feed sample outputs and
  simulate failures/timeouts; filesystem collectors use `tmp_path`.
- **Snapshots/diffs/queries** use hand-built snapshot dicts.
- **Server** is tested by feeding JSON lines to `serve(stdin, stdout)` with `io.StringIO` and by
  one subprocess round-trip.
- **Live smoke** builds a real snapshot of the host and only asserts the document structure.
- No network: the health test spins up a localhost socket server inside the test.

## Risks

| Risk | Mitigation |
|---|---|
| Command output differs across OS versions/locales | Tolerant parsers (header detection, column-count fallbacks), tests with multiple samples |
| Slow commands (`sc query`, `docker --version` when daemon hangs) | Per-command timeouts, per-collector error capture, runtimes collected in a thread pool |
| Leaking secrets through env collector | Name + value heuristics masking by default, `--no-mask` opt-out only |
| Huge process lists | Optional limit, cmdline truncation |
| TOML parsing on 3.10 (no `tomllib`) | Built-in minimal TOML subset parser fallback |

## Future work

- Remote collection over SSH / agent sidecar.
- Docker container & Kubernetes pod collectors (list containers, images, ports).
- Windows Event Log / journald tail collector.
- Continuous watch mode with change events emitted as IronTrace `state_change` events.
- PostgreSQL/MySQL schema introspection when a client library is available.
