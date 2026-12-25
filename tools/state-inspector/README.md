# Universal State Inspector

> Structured, machine-readable visibility into processes, ports, services, runtimes, environment,
> databases, dependencies and git state — for agents that need facts, not screen-scraped shell output.

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/runtime%20deps-stdlib%20only-brightgreen)
![tests](https://img.shields.io/badge/tests-279%20passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

An agent that is about to start a dev server, run a migration or debug "works on my machine"
needs to know the state of the machine: *is something already on port 8000? is Postgres running?
is `requests` installed at a version the project accepts? is the repo dirty?* Today it shells out
to `netstat`, `ps`, `pip list` and parses text that differs on every OS.

The State Inspector answers those questions with **typed JSON**:

- **9 collectors** — `system`, `processes`, `network`, `services`, `runtimes`, `environment`,
  `databases`, `dependencies`, `git`. Each has OS-specific backends (Windows / Linux / macOS),
  uses `psutil` when available, runs every command with a timeout and **never raises**: a failing
  collector reports `ok: false` + `error` and the rest of the snapshot is unaffected.
- **Snapshots** — one versioned JSON document (`irontools.state-inspector/snapshot`, v1) you can
  save, load, validate and **diff** (started/exited processes, opened/closed ports, service
  status changes, dependency drift, schema/row-count changes in SQLite DBs, git changes).
- **Query engine** — high-level questions (`port_owner`, `service_status`, `package_info`,
  `find_processes`, `process_alive`, …) plus a tiny **path language**
  (`processes[name~"^python"].pid`, `network[port>=5000]#count`).
- **Health checks** — port accepts connections, HTTP status/body, file freshness, process alive,
  service running, command exit code.
- **Agent interface** — a catalog of 17 JSON-schema tools (MCP and OpenAI formats) and a stdio
  **JSON-RPC 2.0** server implementing MCP-style `initialize`, `tools/list`, `tools/call`.
- **Secrets are masked** by default (env vars by name and by value pattern, credentials in URLs,
  `--password=`/`--token` style arguments in command lines).

## Architecture

```mermaid
flowchart LR
    subgraph Backends
      CMD["runner.run_command<br/>(no shell, timeouts)"]
      PS[psutil - optional]
      FS["filesystem · sqlite3 · importlib.metadata"]
    end
    subgraph Parsers["parsers/ (pure, sample-tested)"]
      P1["tasklist · CIM json · ps"]
      P2["netstat · ss · lsof"]
      P3["sc · Get-Service · systemctl · launchctl"]
      P4["requirements · pyproject · setup.cfg · Pipfile<br/>package.json/lock · poetry/uv/Cargo lock · go.mod · Cargo.toml"]
      P5["git porcelain v2"]
    end
    CMD --> Parsers --> C[collectors/*]
    PS --> C
    FS --> C
    C --> SNAP[(Snapshot v1 JSON)]
    SNAP --> DIFF[diff]
    SNAP --> Q["query engine<br/>Inspector + path language"]
    Q --> H[health checks]
    Q --> T[tool catalog<br/>JSON schema]
    T --> RPC[JSON-RPC 2.0 stdio server]
    SNAP & DIFF & Q & H & RPC --> CLI[CLI]
```

## Quickstart

From `tools/state-inspector` (no install needed — or `pip install -e .` for the
`irontools-state-inspector` command):

```bash
export PYTHONPATH=src            # PowerShell: $env:PYTHONPATH="src"

# a full snapshot of this machine + the sample project, saved to disk
python -m state_inspector snapshot --root examples/sample-project -o snap.json
python -m state_inspector show snap.json --collector databases

# what changed between two snapshots?
python -m state_inspector diff examples/snapshots/before.json examples/snapshots/after.json

# questions (live, or --snapshot FILE)
python -m state_inspector query port 5432 --snapshot examples/snapshots/before.json
python -m state_inspector query package pytest
python -m state_inspector query 'processes[name~"^python"].pid#count'
python -m state_inspector query sqlite examples/sample-project/data/shop.db

# dependency report (exit 1 when there are error-level issues)
python -m state_inspector deps --root examples/sample-project --declared

# health checks (exit 1 when any check fails)
python -m state_inspector health --checks examples/health-checks.json
python -m state_inspector health --port 127.0.0.1:8000 --http http://127.0.0.1:8000/health --file app.log --max-age 60

# agent interface
python -m state_inspector tools --format openai
python -m state_inspector serve --snapshot examples/snapshots/before.json < examples/rpc-session.jsonl
python examples/agent_client.py
```

## CLI reference

| Command | Purpose |
|---|---|
| `snapshot [-c system,processes,…] [--root DIR] [-o FILE] [--json] [--python EXE]` | Run collectors (default: all) and print a summary, save it, or dump JSON |
| `show FILE [--collector NAME] [--full] [--json]` | Render a saved snapshot |
| `diff OLD NEW [--json]` | Structured diff of two snapshots |
| `query EXPR \| query QUESTION ARG [--snapshot FILE] [--root DIR]` | Path expression or one of `port N`, `service NAME`, `package NAME`, `process REGEX`, `alive PID\|REGEX`, `runtime NAME`, `env NAME`, `sqlite PATH` |
| `health [--port [HOST:]N] [--http URL] [--file PATH --max-age S] [--process REGEX\|PID] [--service NAME] [--cmd "…"] [--checks FILE] [--json]` | Health checks; exit code 1 if any fails |
| `deps [--root DIR] [--python EXE] [--declared] [--installed] [--fail-on error\|warning\|never] [--json]` | Declared vs installed dependencies |
| `serve [--root DIR] [--snapshot FILE]` | JSON-RPC 2.0 server on stdio (newline-delimited) |
| `tools [--format mcp\|openai]` | Print the tool catalog |
| `collectors [--json]` | List collectors |

Common flags: `--no-psutil` (force command backends), `--no-mask` (show secrets),
`--timeout S` (per command).

### Path language

```
processes[name~"^python"].pid            regex filter (case-insensitive), then map a field
network[port>=5000][0].process           comparison filter, then index into the matches
services[status!=running].name           inequality
runtimes[path].name#count                truthiness filter + count
git.last_commit.author#first             nested fields, first value
databases.sqlite[*].tables[*].name       wildcards flatten lists
```

A leading collector name is shorthand for `collectors.<name>.data`. Modifiers: `#count`,
`#first`, `#unique`.

## Python API

```python
from state_inspector import Inspector, build_snapshot, save_snapshot, load_snapshot, diff_snapshots, run_checks

before = build_snapshot(["processes", "network", "dependencies"], root=".")
save_snapshot(before, "before.json")
# ... agent does work ...
after = build_snapshot(["processes", "network", "dependencies"], root=".")
print(diff_snapshots(before, after)["summary"])

insp = Inspector(snapshot=after)              # or Inspector() for live answers
insp.port_owner(8000)        # {"port": 8000, "in_use": True, "owners": [{"pid": ..., "process": ..., "cmdline": ...}]}
insp.package_info("django")  # {"installed": True, "version": "5.0.6", "satisfied": True, "declared": [...], "issues": [...]}
insp.service_status("postgresql")
insp.query('network[port=5432].pid')

run_checks([{"type": "port", "port": 8000}, {"type": "file", "path": "app.log", "max_age": 60}])
```

Tool calls without a server: `from state_inspector import call_tool; call_tool("port_owner", {"port": 8000})`.

## Data model

Each collector result is `{ok, data, error, warnings, backend, duration_ms}`. Records (see
`models.py`): `SystemInfo`/`DiskInfo`, `ProcessInfo`, `Listener`, `ServiceInfo`, `RuntimeInfo`,
`EnvironmentInfo`/`EnvVar`/`PathEntry`, `DatabasesInfo`/`SQLiteDatabase`/`TableInfo`/`DatabaseServer`,
`DependencyReport`/`Dependency`/`InstalledPackage`/`DependencyIssue`, `GitState`/`CommitInfo`.

Dependency issues: `missing`, `version_mismatch`, `lock_mismatch` (lock pins a version outside the
declared range), `lock_drift` (installed ≠ locked), `not_installed` (no `node_modules`),
`parse_error`. Severity is `error` for runtime deps, `warning` for dev/groups, `info` for
optional/build. PEP 508 markers are evaluated, so platform-specific requirements are skipped
correctly. Version logic (PEP 440, npm/Cargo/Poetry ranges) is implemented in stdlib.

## Interoperability with other IronTools

- **Agent Flight Recorder / IronTrace** — snapshot before and after a run and attach
  `diff_snapshots(...)` as an `observation` event, or emit each change as a `state_change` event
  (`key="network:tcp/0.0.0.0/8000"`, `before`/`after`).
- **Environment Cloner** — the cloner's manifest captures the *project*; the inspector captures
  the *machine*. Use `deps` to verify that a clone's venv satisfies the manifests before running
  experiments, and `diff` to see what an experiment started or left running.
- **Objective Verifier / Experiment Engine** — `health` and `run_checks` are ready-made
  verification predicates ("server answers on :8000", "log updated in the last minute").
- **Exception Engine** — `port_owner`, `process_alive` and `package_info` answer the usual
  first questions behind "address already in use" or "ModuleNotFoundError".

## Design notes

- **Parsers are pure functions** over captured output; every backend is covered by samples in
  `tests/samples/` for Windows, Linux and macOS, so the suite runs identically on any host.
- **Collectors take an injectable runner** (`CollectContext.runner`); tests use `FakeRunner` to
  simulate missing binaries, non-zero exits and fallbacks (`ss` → `lsof` → `netstat`,
  CIM → `tasklist`, `sc` → `Get-Service`).
- **psutil is optional** and only used for speed/precision. On Windows the inspector avoids
  psutil's O(n²) per-process `ppid()` by building one parent map.
- **Read-only** — SQLite databases are opened with `mode=ro` and `PRAGMA query_only`.
- **No shell** — commands are argv lists; Python 3.10 gets a built-in TOML subset parser when
  `tomllib` is unavailable.
