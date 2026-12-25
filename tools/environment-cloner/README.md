# Environment Cloner

> Disposable, checkpointable sandbox copies of a project, so an agent can experiment freely,
> run anything, roll back in one call, and hand back only a reviewed patch.

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/runtime%20deps-stdlib%20only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Letting an agent loose on a real working tree is risky. It might delete the wrong file,
half-apply a refactor, or leave `node_modules` and build junk behind. It might also edit a file the
human changed five minutes ago. The Environment Cloner puts a sandbox between the agent and the
project:

- **Manifests**: a versioned JSON description of an environment. It records the Python
  version and implementation, every installed distribution, an allowlist of env vars (secrets
  masked), git HEAD/branch/dirty state, OS info, and the file tree with sizes, modes and sha256.
  Two manifests from different machines give you a **drift report** ("works on my machine",
  explained).
- **Clones**: an isolated copy of the project in a managed workspace. It honours `.gitignore`
  through a full gitignore engine with nested files, negation, anchoring, `**`, character classes
  and `.git/info/exclude`, plus default excludes such as `.git/`, `.venv/`, `node_modules/` and
  `__pycache__/`. Files are cloned using Copy-on-Write (`reflink` via Linux `FICLONE` ioctl,
  macOS `clonefile(2)`) when supported, falling back cleanly to isolated byte copy (`auto` /
  `reflink`), or explicit `copy` / `hardlink`. The actual strategy used (`clone_strategy`) is
  recorded in clone metadata. A clone can get its own `venv`, share a workspace `PIP_CACHE_DIR`
  wheel cache (`share_pip_cache=True`), or reuse a read-only base venv via `.pth`, and carries
  metadata: id, source, created time, **TTL** and labels.
- **Runs**: commands run inside a clone as argv lists, never through a shell. Each run gets
  cwd = the clone, env overrides, a timeout that kills the process group, and captured
  stdout/stderr. Every run is logged to `runs.jsonl`.
- **Checkpoints**: snapshots stored in a **content-addressed store**, so identical content is
  kept once across all clones. You can restore to any checkpoint, and the clone's starting point
  is always the `base` checkpoint.
- **Diff / patch / apply**: a clone can be diffed against its baseline, the live source or any
  checkpoint (added/removed/modified, git-style unified diffs, binary aware). Changes export as a
  unified patch or an exact binary-safe JSON patch. **Apply them back safely**:
  - it is a dry run by default
  - it detects conflicts when the source has changed since the clone was made
  - it is all-or-nothing
  - it is idempotent ("already applied")
  - it writes an **undo patch**
- **Forks**: clone a clone N times in parallel to try alternative fixes side by side. Every
  fork remembers its fork point and still diffs against the original source.
- **Lifecycle**: `list` (filter by label), `inspect`, `destroy`, `gc` and `du`. `gc` removes
  expired TTLs, orphaned dirs, stale registry entries and unreferenced blobs (with a grace period).
  A cross-process **file lock** keeps the registry safe under concurrent agents.
- **Containers**: generate a `Dockerfile`, `.dockerignore` and `.devcontainer/devcontainer.json`
  from a manifest. Requirements, pyproject or a pinned lock of the exact installed versions can
  drive the install, Node is added when there is a `package.json`, and secrets are never copied
  into `ENV`.

## Architecture

```mermaid
flowchart LR
    SRC[(source project)] -->|gitignore engine| SCAN[fileset scan<br/>sha256 + mode]
    SCAN --> MAN[manifest.json]
    MAN -->|drift| DRIFT[drift report]
    MAN --> DOCKER[Dockerfile / devcontainer]
    SCAN -->|copy / hardlink| CLONE[clone tree]
    SCAN -->|baseline blobs| CAS[(content-addressed store)]
    CLONE --> RUN[run: argv, env, timeout] --> LOG[runs.jsonl + .out/.err]
    CLONE --> CP[checkpoints] --> CAS
    CAS --> RESTORE[restore]
    CLONE --> DIFF[diff vs base / source / checkpoint] --> PATCH[unified or JSON patch]
    PATCH -->|dry-run, conflict check, undo| SRC
    CLONE --> FORK[fork x N]
    REG[(registry.json + file lock)] --- CLONE
    GC[gc / du / destroy] --- REG
```

Workspace layout (default `~/.irontools/clones`, or `$IRONTOOLS_CLONER_HOME`, or `--workspace`):

```
registry.json  registry.lock  objects/ab/cdef…  applied/<ts>-undo.json
clones/<id>/meta.json  tree/  venv/  checkpoints/{base,cp-0001,…}.json  runs/  runs.jsonl
```

## Quickstart

Run these from `tools/environment-cloner`. Set `PYTHONPATH=src`, or `pip install -e .` and use
`irontools-environment-cloner`.

```bash
export PYTHONPATH=src WS=/tmp/ec-demo        # PowerShell: $env:PYTHONPATH="src"; $WS="$env:TEMP\ec-demo"

# the whole story in one script (temporary workspace, sample project is never modified)
python examples/walkthrough.py

# drift between a developer laptop and CI
python -m environment_cloner drift examples/manifests/laptop.json examples/manifests/ci.json

# clone the sample project, run its tests inside the clone
python -m environment_cloner clone examples/sample-project --workspace $WS --name demo --ttl 2h --label task=demo
python -m environment_cloner run demo --workspace $WS -- python -m unittest tests.stock_checks
python -m environment_cloner checkpoint demo --workspace $WS -m "green"

# change something in the clone, then review it
python -m environment_cloner run demo --workspace $WS -- python -c "open('NOTES.md','w').write('todo\n')"
python -m environment_cloner diff demo --workspace $WS
python -m environment_cloner apply demo --workspace $WS            # dry run: what would change in the source
python -m environment_cloner restore demo cp-0001 --workspace $WS  # or throw the change away

python -m environment_cloner fork demo -n 3 --workspace $WS
python -m environment_cloner list --workspace $WS
python -m environment_cloner dockerfile examples/sample-project -o $WS/docker --devcontainer
python -m environment_cloner destroy demo --workspace $WS && python -m environment_cloner gc --workspace $WS
```

Clone references can be the full id, a unique id prefix, or a unique clone name.

## CLI reference

Every subcommand accepts `--workspace DIR` and `--json`.

| command | purpose |
|---|---|
| `capture [SRC] [-o FILE] [--env-allow GLOB] [--python EXE] [--no-files] [--no-mask] [--exclude PAT] [--no-gitignore]` | write a manifest (prints JSON when there is no `-o`) |
| `drift A.json B.json [--ignore-files] [--fail]` | compare manifests; `--fail` exits 1 on drift |
| `clone [SRC] [--name] [--ttl 30m/2h/7d] [--label k=v] [--link-mode auto/copy/hardlink/reflink] [--link GLOB] [--venv [--reuse-venv DIR] [--no-pip] [--no-pip-cache] [--install] [--requirements F]] [--exclude PAT] [--no-gitignore]` | create a clone |
| `fork ID [-n N] [--name] [--ttl] [--label k=v]` | N parallel copies of a clone (labels inherited, `fork_of` added) |
| `run ID [--env K=V] [--timeout S] [--cwd SUBDIR] [--dry-run] -- CMD ARGS…` | run inside the clone. Exit code is passed through; 124 = timeout, 127 = not found |
| `runs ID [RUN]` | run log, or one run's captured output |
| `checkpoint ID [-m MSG] [--id NAME]` / `checkpoints ID` / `restore ID CP [--dry-run]` | checkpoints |
| `diff ID [--against base/source/CP] [--stat] [-U N]` | unified diff (stat on stderr) |
| `patch ID [--against …] [--format unified/json] [-o FILE]` | export changes |
| `apply ID-or-PATCHFILE [--to DIR] [--against …] [--yes] [--force]` | apply to the source (or `--to`). **Dry run unless `--yes`**. Exits 1 on conflicts; saves an undo patch |
| `list [--label k=v]` / `inspect ID` / `destroy ID…` / `du` | lifecycle |
| `gc [--dry-run] [--grace SECONDS]` | expired clones, orphan dirs, stale registry entries, unreferenced blobs |
| `dockerfile MANIFEST-or-DIR [-o DIR] [--devcontainer] [--pin] [--base-image IMG] [--print]` | container files |
| `check-ignore SRC PATH…` | explain which rule excludes a path (exit 0 if all are ignored) |

## Python API

```python
from environment_cloner import (Workspace, create_clone, run_in_clone, create_checkpoint,
                                restore_checkpoint, diff_clone, make_patch, apply_patch, fork_clone, gc)

ws = Workspace("/tmp/agent-ws")
clone = create_clone("path/to/project", ws, name="fix-bug-42", ttl="2h", labels={"task": "42"})
rec = run_in_clone(ws, clone.id, ["python", "-m", "pytest", "-q"], timeout=300, env={"CI": "1"})
print(rec.exit_code, rec.stdout_tail)

create_checkpoint(ws, clone.id, "before refactor")
# ... let the agent edit files under ws.tree_dir(clone.id) ...
d = diff_clone(ws, clone.id)                 # {"added": [...], "modified": [...], "patch": "diff --git ..."}
patch = make_patch(ws, clone.id)             # exact, binary-safe JSON patch
res = apply_patch(patch, "path/to/project")  # dry run: res["would_apply"], res["conflicts"]
if res["ok"]:
    res = apply_patch(patch, "path/to/project", dry_run=False)   # res["undo"] reverts it

variants = fork_clone(ws, clone.id, n=3)     # try 3 approaches in parallel
gc(ws)                                       # clean up expired clones and unreferenced blobs
```

Other entry points: `capture_manifest`, `drift`, `save_manifest`/`load_manifest`,
`generate_dockerfile`, `generate_devcontainer`, `write_container_files`, `apply_unified`,
`list_runs`, `list_checkpoints`, `list_clones`, `inspect_clone`, `destroy_clone`, `disk_usage`
and `IgnoreMatcher` (a reusable gitignore engine).

## Interop with other IronTools

- **State Inspector**: snapshot the machine before and after `run` to see which ports, processes
  and dependencies a command changed. Manifests and snapshots are complementary: a manifest
  describes a *project environment*, a snapshot describes a *machine*.
- **IronTrace**: every run record (`argv`, `exit_code`, `duration_s`, `timed_out`, masked env
  overrides) maps directly onto `tool_call`/`tool_result` events, and `runs.jsonl` can be turned
  into a trace.
- Patches are plain git-style unified diffs, so any review tool (or `git apply`) can consume them.

## Design notes

- **Stdlib only.** Hashing (`hashlib`), venvs (`venv`), diffs (`difflib`), locking (OS byte-range
  locks via `msvcrt.locking` / `fcntl.flock`, released by the OS if a holder dies, plus a per-path
  thread lock) and gitignore matching (own engine, regex
  translation) all come from the standard library.
- **Safety first.** Commands never go through a shell. Timeouts kill the whole process group.
  `apply` is a dry run unless `--yes`. Patch paths are validated: no absolute paths, drive letters
  or `..`. Applies are all-or-nothing and write files atomically. Secrets are masked in manifests
  and run logs.
- **Conflict detection** compares the target's current sha256 with the baseline sha256 recorded
  at clone time. A file that changed on both sides is a conflict, not a silent overwrite. A file
  that already has the new content counts as already applied.
- **Dedup.** Baselines and checkpoints store each unique blob once in `objects/`. `gc` only
  removes blobs that no clone references, and only after a grace period, so a concurrent
  checkpoint is never broken.
- **Hardlinks** are opt-in (`--strategy hardlink`, optionally limited with `--link GLOB`). A
  hardlinked file shares bytes with the source, so in-place writes would affect it. Use them for
  large read-only data. The tool falls back to copying when linking fails (for example across
  devices).
- **Line endings** are preserved when applying unified patches to CRLF files.
- Known limits: there is no OS-level isolation (use the generated Dockerfile for that), and
  conflicts are reported, not three-way merged.
