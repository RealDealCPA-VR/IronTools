# Environment Cloner — Build-out Plan

## Goal

Let autonomous agents **experiment without fear**: capture what a project environment looks
like, spin up disposable, isolated replicas of the project in a managed workspace, run commands
inside them, checkpoint and roll back their file state, compare what changed, and — only when an
experiment worked — carry the change back to the real project safely (dry-run by default,
conflict detection if the source moved on).

## Users

- **Agents** trying risky refactors, dependency upgrades, or "what happens if I run this
  migration" — in N parallel forks.
- **Agent harnesses / Experiment Engine** that need reproducible sandboxes and patches.
- **Developers** who want a "works on my machine" manifest and drift report between machines.

## Scope

In scope:

- **Capture**: manifest of a project environment — Python version/implementation, installed
  distributions, allow-listed env vars (secrets masked), file tree with sizes + sha256,
  `.gitignore`-aware exclusion (own gitignore engine, nested `.gitignore` files), git HEAD/dirty
  state, OS info. Manifests are JSON and comparable across machines (**drift report**).
- **Clone**: sandbox copy in a managed workspace, honouring excludes; `copy` / `hardlink`
  strategies with automatic fallback; optional `--venv` (stdlib `venv`) with optional
  requirements install; metadata (id, source, created, TTL, labels).
- **Run**: commands inside a clone (argv list, cwd = clone, env overrides, timeout, captured
  output, exit code), every run logged (JSONL) with output files.
- **Checkpoints**: content-addressed store (sha256, dedup across clones), checkpoint/restore/list.
- **Diff/patch/apply**: clone vs source / baseline / checkpoint with unified diffs; export a
  git-style unified patch and an exact JSON patch; apply back to the source with dry-run default
  and conflict detection; unified-diff applier for third-party patches.
- **Lifecycle**: list, inspect, destroy, gc of expired clones (TTL) and unreferenced blobs, disk
  usage; registry guarded by a cross-platform file lock.
- **Fork**: clone a clone, N forks at once (thread pool).
- **Container specs**: Dockerfile, `.dockerignore` and `devcontainer.json` from a manifest.
- **CLI**: capture, drift, clone, fork, run, runs, checkpoint, checkpoints, restore, diff, patch,
  apply, list, inspect, destroy, gc, du, dockerfile.

Out of scope (Future work): OS-level isolation (containers/namespaces), copy-on-write reflinks,
remote workspaces.

## Architecture

```mermaid
flowchart TB
    SRC[(source project)] --> IGN[gitignore engine<br/>nested .gitignore + defaults]
    IGN --> SCAN[fileset scan<br/>size + sha256 + mode]
    SCAN --> MAN[manifest capture<br/>python, dists, env, git, os]
    MAN --> DRIFT[drift report]
    MAN --> DOCK[Dockerfile / devcontainer]
    SCAN --> CLONE[clone: copy / hardlink + fallback]
    CLONE --> WS[(workspace<br/>registry.json + lock<br/>objects/ CAS<br/>clones/&lt;id&gt;/tree)]
    WS --> RUN[run: subprocess, env, timeout<br/>runs.jsonl]
    WS --> CP[checkpoint / restore<br/>content-addressed blobs]
    WS --> FORK[fork xN]
    WS --> DIFF[diff vs source / base / checkpoint]
    DIFF --> PATCH[unified patch + JSON patch]
    PATCH --> APPLY[apply to source<br/>dry-run, conflict detection]
    WS --> LIFE[list / inspect / destroy / gc / du]
```

### Modules (`src/environment_cloner/`)

| Module | Responsibility |
|---|---|
| `gitignore.py` | gitignore pattern compiler (`*`, `**`, `?`, `[]`, `!`, anchoring, dir-only) and nested matcher |
| `fileset.py` | walk a tree with a matcher → `FileEntry(path, size, sha256, mode)`; hashing helpers |
| `masking.py` | secret detection for env capture and run logs |
| `manifest.py` | capture manifest, save/load, drift report, text rendering |
| `store.py` | content-addressed blob store (sha256, fan-out dirs, atomic writes, gc) |
| `locking.py` | cross-platform inter-process lock (OS byte-range lock via `msvcrt.locking` / `fcntl.flock`, released by the OS if the holder dies; per-path thread RLock; timeout) |
| `workspace.py` | workspace layout, registry (locked), clone metadata, TTL parsing |
| `clone.py` | create clone / fork (copy/hardlink strategy, baseline, venv) |
| `runner.py` | run commands inside clones, run log |
| `checkpoint.py` | checkpoint, list, restore |
| `diffing.py` | tree diffs, unified diff text, patch export (unified + JSON), apply with conflicts, unified-diff applier |
| `lifecycle.py` | list, inspect, destroy, gc, disk usage |
| `containers.py` | Dockerfile, .dockerignore, devcontainer.json generation |
| `cli.py` | argparse CLI |

## Data formats

**Manifest** (`irontools.environment-cloner/manifest`, version 1):

```json
{"schema": "...", "version": 1, "created": 1766600000.0, "source": "/abs/project",
 "os": {"system": "Linux", "release": "6.8", "machine": "x86_64", "hostname": "box"},
 "python": {"version": "3.12.1", "implementation": "CPython", "executable": "...", "is_venv": true},
 "distributions": [{"name": "requests", "version": "2.31.0"}],
 "env": {"LANG": "C.UTF-8", "API_TOKEN": "****(40 chars)"},
 "git": {"is_repo": true, "head": "abc...", "branch": "main", "dirty": false},
 "excludes": {"defaults": [".git/", "__pycache__/"], "gitignore": true, "extra": []},
 "files": [{"path": "src/app.py", "size": 120, "sha256": "...", "mode": 420}],
 "totals": {"files": 12, "bytes": 3456}}
```

**Clone metadata** (`clones/<id>/meta.json`): id, name, source, created, expires, ttl, labels,
strategy, parent, venv, excludes, file_count, bytes.

**Checkpoint** (`clones/<id>/checkpoints/<cp>.json`): id, message, created, files
`{path: {sha256, size, mode}}`. The clone baseline is checkpoint `base`.

**JSON patch** (`irontools.environment-cloner/patch`, version 1): clone id, source, base
fingerprints and per-file changes `{path, op: add|modify|delete, old_sha256, new_sha256,
content_b64}` — exact and binary-safe. The unified patch is git-compatible text.

## CLI surface

```
irontools-environment-cloner capture SRC [-o manifest.json] [--env-allow PAT] [--no-files]
irontools-environment-cloner drift A.json B.json [--json]
irontools-environment-cloner clone SRC [--name N] [--ttl 2h] [--label k=v] [--strategy copy|hardlink] [--venv [--install]]
irontools-environment-cloner fork ID [-n 3]
irontools-environment-cloner run ID [--env K=V] [--timeout S] [--dry-run] -- CMD ARGS...
irontools-environment-cloner runs ID
irontools-environment-cloner checkpoint ID [-m MSG] | checkpoints ID | restore ID CP
irontools-environment-cloner diff ID [--against source|base|CP] [--stat]
irontools-environment-cloner patch ID [-o x.patch] [--format unified|json]
irontools-environment-cloner apply ID|PATCH [--to DIR] [--yes] [--force]
irontools-environment-cloner list | inspect ID | destroy ID | gc [--dry-run] | du
irontools-environment-cloner dockerfile manifest.json|DIR [-o DIR] [--devcontainer] [--pin]
irontools-environment-cloner check-ignore SRC PATH...   # explain the exclusion rules
```

Global: `--workspace DIR` (or `IRONTOOLS_CLONER_HOME`), `--json`.

## Phases

### Phase 1 — core model
- [x] package skeleton, pyproject, `__main__`, conftest
- [x] gitignore engine (patterns, negation, anchoring, dir-only, `**`, char classes, nested files)
- [x] fileset scanning with sha256 and modes
- [x] content-addressed store and file lock
- [x] workspace + locked registry + metadata + TTL parsing

### Phase 2 — engines
- [x] manifest capture (python, distributions, env allowlist + masking, git, OS, files)
- [x] drift report between manifests
- [x] clone with copy/hardlink strategies and fallback; baseline blobs; optional venv
- [x] run commands in clones with env overrides, timeout, logging
- [x] checkpoints (create/list/restore) with dedup
- [x] diff vs source / baseline / checkpoint with unified diffs
- [x] patch export (unified + JSON) and safe apply with conflict detection
- [x] unified diff applier
- [x] fork (N parallel)
- [x] lifecycle: list, inspect, destroy, gc (TTL + orphan blobs), disk usage
- [x] Dockerfile / .dockerignore / devcontainer.json generation

### Phase 3 — CLI / outputs
- [x] all subcommands with `--json`
- [x] human-readable renderers (tables, diff stat)

### Phase 4 — tests / examples / docs
- [x] gitignore conformance tests
- [x] manifest/drift tests
- [x] clone/run/checkpoint/restore/diff/patch/apply/fork/lifecycle tests on temp dirs
- [x] concurrency test for registry lock
- [x] CLI end-to-end tests via subprocess
- [x] examples: sample project + walkthrough script + two manifests for drift
- [x] README

## Test strategy

All tests run against temporary directories (`tmp_path`) and a temporary workspace — never the
user's real workspace. Commands run inside clones use `sys.executable`. Venv creation is tested
without pip (`with_pip=False`) and without installing anything (no network). Concurrency is tested
by registering clones from multiple threads and processes simultaneously.

## Risks

| Risk | Mitigation |
|---|---|
| Hardlinks let in-place writes leak into the source | `copy` is the default; `hardlink` is opt-in, can be restricted to globs, and is documented |
| Applying a patch over a moved source | each change carries the baseline sha; mismatches are conflicts; dry-run default |
| Concurrent agents corrupting the registry | OS-level file lock (no stale-lock breaking, which raced on Windows); atomic writes (temp + replace) |
| Windows read-only files / long paths on destroy | `rmtree` with chmod-retry error handler |
| Huge trees | gitignore + default excludes, content dedup in the store |

## Future work

- Copy-on-write reflinks (`FICLONE` on Linux/btrfs/xfs, `clonefile` on macOS) via ctypes.
- OS-level isolation: run clones in containers using the generated Dockerfile.
- Three-way merge on apply conflicts instead of refusing.
- Remote/shared workspaces.
- `--install` (pip install into the clone venv) is implemented but not exercised by the test
  suite because it needs the network; tests only create venvs `--no-pip`.
