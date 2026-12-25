"""Running commands inside clones, with a persistent run log."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .clone import venv_bin
from .locking import FileLock
from .masking import mask_mapping
from .workspace import Workspace

TAIL_BYTES = 4000


class RunError(RuntimeError):
    pass


@dataclass
class RunRecord:
    run_id: str
    clone: str
    argv: list[str]
    cwd: str
    env_overrides: dict[str, str] = field(default_factory=dict)
    started: float = 0.0
    duration_s: float = 0.0
    exit_code: int | None = None
    timed_out: bool = False
    dry_run: bool = False
    error: str | None = None
    stdout_tail: str = ""
    stderr_tail: str = ""
    stdout_path: str | None = None
    stderr_path: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.error is None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["ok"] = self.ok
        return d


def _tail(data: bytes) -> str:
    text = data.decode("utf-8", errors="replace")
    return text[-TAIL_BYTES:]


def build_env(
    ws: Workspace,
    clone_id: str,
    overrides: Mapping[str, str] | None,
    venv: str | None,
    inherit: bool = True,
    pip_cache_dir: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ) if inherit else {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE", "COMSPEC")}
    tree = ws.tree_dir(clone_id)
    env["IRONTOOLS_CLONE_ID"] = clone_id
    env["IRONTOOLS_CLONE_ROOT"] = str(tree)
    if pip_cache_dir:
        env["PIP_CACHE_DIR"] = pip_cache_dir
    if venv:
        vb = str(venv_bin(Path(venv)))
        env["VIRTUAL_ENV"] = venv
        key = next((k for k in env if k.upper() == "PATH"), "PATH")
        env[key] = vb + os.pathsep + env.get(key, "")
        for k in [x for x in env if x.upper() == "PYTHONHOME"]:
            env.pop(k, None)
    for k, v in (overrides or {}).items():
        if os.name == "nt":
            for existing in [x for x in env if x.upper() == k.upper() and x != k]:
                env.pop(existing, None)
        env[k] = v
    return env


def resolve_executable(argv0: str, env: Mapping[str, str], cwd: Path) -> str:
    """Resolve argv[0] against the *child's* PATH (Windows ignores the child env when searching)."""
    if os.path.dirname(argv0):
        cand = Path(argv0)
        return str(cand if cand.is_absolute() else (cwd / cand))
    path = next((v for k, v in env.items() if k.upper() == "PATH"), None)
    found = shutil.which(argv0, path=path)
    return found or argv0


def _next_run_id(cdir: Path) -> str:
    runs = cdir / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    nums = [int(m.group(1)) for p in runs.glob("run-*.json") if (m := re.match(r"run-(\d+)$", p.stem))]
    rid = f"run-{(max(nums) + 1) if nums else 1:04d}"
    (runs / f"{rid}.json").write_text("{}", encoding="utf-8")  # reserve the id
    return rid


def run_in_clone(
    ws: Workspace,
    ref: str,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    timeout: float | None = 600.0,
    dry_run: bool = False,
    stdin_text: str | None = None,
    inherit_env: bool = True,
    subdir: str | None = None,
) -> RunRecord:
    """Run *argv* with ``cwd`` = the clone tree. Never uses a shell. Every run is logged."""
    if not argv:
        raise RunError("empty command")
    if timeout is not None and timeout <= 0:
        raise RunError("timeout must be positive")
    meta = ws.resolve(ref)
    cdir = ws.clone_dir(meta.id)
    cwd = ws.tree_dir(meta.id)
    if subdir:
        cwd = (cwd / subdir).resolve()
        if ws.tree_dir(meta.id).resolve() not in (cwd, *cwd.parents):
            raise RunError("subdir escapes the clone")
        if not cwd.is_dir():
            raise RunError(f"subdir does not exist: {subdir}")
    pip_cache = meta.pip_cache_dir if meta.share_pip_cache else None
    child_env = build_env(ws, meta.id, env, meta.venv, inherit_env, pip_cache_dir=pip_cache)
    with FileLock(cdir / "clone.lock"):
        run_id = _next_run_id(cdir)
    rec = RunRecord(run_id=run_id, clone=meta.id, argv=[str(a) for a in argv], cwd=str(cwd),
                    env_overrides=mask_mapping(dict(env or {})), started=round(time.time(), 3), dry_run=dry_run)
    if not dry_run:
        exe = resolve_executable(str(argv[0]), child_env, cwd)
        full = [exe, *[str(a) for a in argv[1:]]]
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        t0 = time.perf_counter()
        try:
            proc = subprocess.Popen(full, cwd=cwd, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL, **kwargs)
        except OSError as exc:
            rec.error = f"{type(exc).__name__}: {exc}"
            out = err = b""
        else:
            try:
                out, err = proc.communicate(input=stdin_text.encode() if stdin_text is not None else None, timeout=timeout)
                rec.exit_code = proc.returncode
            except subprocess.TimeoutExpired:
                rec.timed_out = True
                _kill(proc)
                try:
                    out, err = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, err = b"", b""
                rec.exit_code = proc.returncode
        rec.duration_s = round(time.perf_counter() - t0, 3)
        runs = cdir / "runs"
        (runs / f"{run_id}.out").write_bytes(out)
        (runs / f"{run_id}.err").write_bytes(err)
        rec.stdout_path, rec.stderr_path = str(runs / f"{run_id}.out"), str(runs / f"{run_id}.err")
        rec.stdout_tail, rec.stderr_tail = _tail(out), _tail(err)
    data = rec.to_dict()
    (cdir / "runs" / f"{run_id}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    with FileLock(cdir / "clone.lock"):
        with open(cdir / "runs.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({k: v for k, v in data.items() if k not in ("stdout_tail", "stderr_tail")}) + "\n")
    return rec


def _kill(proc: subprocess.Popen) -> None:
    try:
        if sys.platform != "win32":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            if proc.poll() is None:
                proc.kill()
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


def list_runs(ws: Workspace, ref: str) -> list[dict[str, Any]]:
    meta = ws.resolve(ref)
    p = ws.clone_dir(meta.id) / "runs.jsonl"
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def read_run_output(ws: Workspace, ref: str, run_id: str) -> tuple[str, str]:
    meta = ws.resolve(ref)
    if not re.fullmatch(r"run-\d+", run_id):
        raise RunError(f"invalid run id {run_id!r}")
    runs = ws.clone_dir(meta.id) / "runs"
    out = (runs / f"{run_id}.out").read_bytes().decode("utf-8", errors="replace") if (runs / f"{run_id}.out").exists() else ""
    err = (runs / f"{run_id}.err").read_bytes().decode("utf-8", errors="replace") if (runs / f"{run_id}.err").exists() else ""
    return out, err
