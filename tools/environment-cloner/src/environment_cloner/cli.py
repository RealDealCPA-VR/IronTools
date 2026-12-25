"""Command line interface: ``irontools-environment-cloner`` / ``python -m environment_cloner``."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .checkpoint import CheckpointError, create_checkpoint, list_checkpoints, restore_checkpoint
from .clone import CloneError, create_clone, fork_clone
from .containers import write_container_files
from .diffing import PatchError, apply_patch, apply_unified, diff_clone, make_patch, render_stat
from .gitignore import DEFAULT_EXCLUDES, IgnoreMatcher
from .lifecycle import destroy_clone, disk_usage, gc, inspect_clone, list_clones
from .locking import LockTimeout
from .manifest import ManifestError, capture_manifest, drift, load_manifest, render_drift, save_manifest
from .masking import DEFAULT_ENV_ALLOW
from .runner import RunError, list_runs, read_run_output, run_in_clone
from .store import BlobNotFound
from .workspace import CloneNotFound, Workspace, write_json_atomic


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str)


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _kv(items: list[str] | None) -> dict[str, str]:
    out = {}
    for it in items or []:
        if "=" not in it:
            raise ValueError(f"expected KEY=VALUE, got {it!r}")
        k, v = it.split("=", 1)
        out[k] = v
    return out


def _ws(args: argparse.Namespace) -> Workspace:
    return Workspace(args.workspace)


def _out(args: argparse.Namespace, data: Any, text: str) -> None:
    print(_dump(data) if getattr(args, "json", False) else text)


# --------------------------------------------------------------------------- commands


def cmd_capture(args: argparse.Namespace) -> int:
    allow = list(DEFAULT_ENV_ALLOW) + (args.env_allow or [])
    doc = capture_manifest(args.source, include_files=not args.no_files, env_allow=allow, python=args.python,
                           use_gitignore=not args.no_gitignore, extra_excludes=args.exclude or [], mask_secrets=not args.no_mask)
    if args.output:
        save_manifest(doc, args.output)
    if args.json or not args.output:
        print(_dump(doc))
    else:
        py = doc["python"]
        print(f"captured {doc['source']}: {doc['totals']['files']} files ({_fmt_bytes(doc['totals']['bytes'])}), "
              f"python {py.get('version')} with {len(doc['distributions'])} distributions, {len(doc['env'])} env vars -> {args.output}")
    return 0


def cmd_drift(args: argparse.Namespace) -> int:
    rep = drift(load_manifest(args.a), load_manifest(args.b), ignore_files=args.ignore_files)
    _out(args, rep, render_drift(rep))
    return 0 if rep["identical"] or not args.fail else 1


def cmd_clone(args: argparse.Namespace) -> int:
    meta = create_clone(
        args.source,
        _ws(args),
        name=args.name,
        ttl=args.ttl,
        labels=_kv(args.label),
        strategy=args.strategy,
        link_mode=args.link_mode,
        link_globs=args.link or [],
        use_gitignore=not args.no_gitignore,
        extra_excludes=args.exclude or [],
        venv=args.venv,
        venv_with_pip=not args.no_pip,
        install=args.install,
        requirements=args.requirements,
        share_pip_cache=not args.no_pip_cache,
        reuse_venv=args.reuse_venv,
    )
    d = meta.to_dict()
    d["tree"] = str(_ws(args).tree_dir(meta.id))
    _out(
        args,
        d,
        f"{meta.id}\n  tree: {d['tree']}\n  files: {meta.file_count} ({_fmt_bytes(meta.bytes)}), "
        f"strategy={meta.clone_strategy}, linked {meta.linked_files}, copied {meta.copied_files}"
        + (f", reflinked {meta.reflinked_files}" if meta.reflinked_files else "")
        + (f"\n  expires in {args.ttl}" if meta.expires else "")
        + (f"\n  venv: {meta.venv}" if meta.venv else ""),
    )
    return 0


def cmd_fork(args: argparse.Namespace) -> int:
    metas = fork_clone(_ws(args), args.clone, args.count, name=args.name, ttl=args.ttl, labels=_kv(args.label))
    _out(args, [m.to_dict() for m in metas], "\n".join(m.id for m in metas))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    argv = list(args.cmd)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print("error: no command given (use: run ID -- CMD ARGS...)", file=sys.stderr)
        return 2
    rec = run_in_clone(_ws(args), args.clone, argv, env=_kv(args.env), timeout=args.timeout, dry_run=args.dry_run, subdir=args.cwd)
    if args.json:
        print(_dump(rec.to_dict()))
    else:
        if rec.dry_run:
            print(f"[dry-run] would run {argv} in {rec.cwd}")
            return 0
        if rec.stdout_tail:
            sys.stdout.write(rec.stdout_tail if rec.stdout_tail.endswith("\n") else rec.stdout_tail + "\n")
        if rec.stderr_tail:
            sys.stderr.write(rec.stderr_tail if rec.stderr_tail.endswith("\n") else rec.stderr_tail + "\n")
        status = "TIMEOUT" if rec.timed_out else (rec.error or f"exit {rec.exit_code}")
        print(f"[{rec.run_id}] {status} in {rec.duration_s}s", file=sys.stderr)
    if rec.dry_run:
        return 0
    if rec.timed_out:
        return 124
    if rec.error:
        return 127
    return rec.exit_code or 0


def cmd_runs(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if args.run:
        out, err = read_run_output(ws, args.clone, args.run)
        _out(args, {"stdout": out, "stderr": err}, out + (("\n--- stderr ---\n" + err) if err else ""))
        return 0
    runs = list_runs(ws, args.clone)
    text = "\n".join(f"{r['run_id']}  {'ok ' if r.get('ok') else 'ERR'}  exit={r.get('exit_code')}  {r.get('duration_s')}s  {' '.join(r['argv'])[:80]}"
                     for r in runs) or "(no runs)"
    _out(args, runs, text)
    return 0


def cmd_checkpoint(args: argparse.Namespace) -> int:
    cp = create_checkpoint(_ws(args), args.clone, args.message or "", args.id)
    _out(args, cp, f"{cp['id']}: {cp['file_count']} files, {cp['new_blobs']} new blob(s) ({_fmt_bytes(cp['new_bytes'])} stored)")
    return 0


def cmd_checkpoints(args: argparse.Namespace) -> int:
    cps = list_checkpoints(_ws(args), args.clone)
    text = "\n".join(f"{c['id']:<12} {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(c['created']))}  {c['file_count']:>5} files  {c.get('message', '')}"
                     for c in cps)
    _out(args, cps, text)
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    res = restore_checkpoint(_ws(args), args.clone, args.checkpoint, dry_run=args.dry_run)
    verb = "would restore" if args.dry_run else "restored"
    _out(args, res, f"{verb} {res['clone']} to {res['checkpoint']}: {len(res['written'])} written, {len(res['deleted'])} deleted")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    d = diff_clone(_ws(args), args.clone, args.against, include_text=not args.stat, context=args.context)
    if args.json:
        print(_dump(d))
    elif args.stat:
        print(render_stat(d))
    else:
        sys.stdout.write(d["patch"] or "")
        print(render_stat(d), file=sys.stderr)
    return 0


def cmd_patch(args: argparse.Namespace) -> int:
    p = make_patch(_ws(args), args.clone, args.against)
    content = _dump(p) if (args.format == "json" or args.json) else p["unified"]
    if args.output:
        Path(args.output).write_text(content if content.endswith("\n") or not content else content + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {len(p['changes'])} change(s) to {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(content + ("" if content.endswith("\n") or not content else "\n"))
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    ws = _ws(args)
    dry = not args.yes
    p = Path(args.patch_or_clone)
    if p.is_file():
        text = p.read_text(encoding="utf-8-sig")
        if not args.to:
            print("error: --to DIR is required when applying a patch file", file=sys.stderr)
            return 2
        if text.lstrip().startswith("{"):
            res = apply_patch(json.loads(text), args.to, dry_run=dry, force=args.force)
        else:
            res = apply_unified(text, args.to, dry_run=dry)
    else:
        meta = ws.resolve(args.patch_or_clone)
        patch = make_patch(ws, meta.id, args.against)
        res = apply_patch(patch, args.to or meta.source, dry_run=dry, force=args.force)
    undo = res.pop("undo", None)
    if undo and not dry:
        up = ws.root / "applied" / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}-undo.json"
        write_json_atomic(up, undo)
        res["undo_patch"] = str(up)
    if args.json:
        print(_dump(res))
    else:
        files = res.get("would_apply") or res.get("applied") or res.get("files") or []
        print(("[dry-run] would apply" if dry else "applied") + f" {len(files)} change(s) to {res['target']}")
        for f in files:
            print(f"  {f}")
        for c in res.get("conflicts", []) + res.get("errors", []):
            print(f"  CONFLICT {c['path']}: {c['reason']}")
        if res.get("already_applied"):
            print(f"  already applied: {', '.join(res['already_applied'])}")
        if res.get("undo_patch"):
            print(f"  undo with: apply {res['undo_patch']} --to {res['target']} --yes")
        if dry and res["ok"]:
            print("  (re-run with --yes to write)")
    return 0 if res["ok"] else 1


def cmd_list(args: argparse.Namespace) -> int:
    rows = list_clones(_ws(args), _kv(args.label) or None)
    lines = [f"{r['id']:<36} {r['name'][:20]:<20} age {r['age']:<6} {('expires ' + r['expires_in']) if r['expires_in'] else 'no ttl':<16} {r['files']:>5} files  {r['source']}"
             for r in rows]
    _out(args, rows, "\n".join(lines) or "(no clones)")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    info = inspect_clone(_ws(args), args.clone)
    if args.json:
        print(_dump(info))
    else:
        ch = info.get("changes_since_base", {})
        print(f"{info['id']} ({info['name']}) from {info['source']}")
        print(f"  tree: {info['tree']}  [{_fmt_bytes(info['disk']['tree'])}{', venv ' + _fmt_bytes(info['disk']['venv']) if info['venv'] else ''}]")
        print(f"  created {info['age']} ago, {'expires in ' + info['expires_in'] if info['expires_in'] else 'no ttl'}, "
              f"strategy {info['strategy']} ({info['clone_strategy']})"
              + (f", parent {info['parent']}" if info['parent'] else ""))
        print(f"  labels: {info['labels'] or '-'}")
        print(f"  checkpoints: {', '.join(c['id'] for c in info['checkpoints'])}")
        print(f"  runs: {info['runs']['count']}" + (f" (last: {' '.join(info['runs']['last']['argv'])[:60]} -> exit {info['runs']['last']['exit_code']})" if info['runs']['last'] else ""))
        if "error" not in ch:
            print(f"  changes since base: +{len(ch['added'])} ~{len(ch['modified'])} -{len(ch['removed'])} files (+{ch['insertions']} -{ch['deletions']} lines)")
    return 0


def cmd_destroy(args: argparse.Namespace) -> int:
    ws = _ws(args)
    results = [destroy_clone(ws, c) for c in args.clones]
    _out(args, results, "\n".join(f"destroyed {r['destroyed']} ({_fmt_bytes(r['freed_bytes'])})" for r in results))
    return 0


def cmd_gc(args: argparse.Namespace) -> int:
    rep = gc(_ws(args), dry_run=args.dry_run, blob_grace=args.grace)
    verb = "would remove" if args.dry_run else "removed"
    _out(args, rep, f"{verb}: {len(rep['expired'])} expired clone(s), {len(rep['orphans'])} orphan dir(s), "
                    f"{len(rep['stale_registry'])} stale registry entr(ies), {rep['blobs_removed']} blob(s); {_fmt_bytes(rep['bytes_freed'])}")
    return 0


def cmd_du(args: argparse.Namespace) -> int:
    du = disk_usage(_ws(args))
    lines = [f"{_fmt_bytes(c['bytes']):>10}  {c['id']}" for c in du["clones"]]
    lines.append(f"{_fmt_bytes(du['store_bytes']):>10}  (object store)")
    if du.get("pip_cache_bytes", 0) > 0:
        lines.append(f"{_fmt_bytes(du['pip_cache_bytes']):>10}  (pip cache)")
    lines.append(f"{_fmt_bytes(du['total_bytes']):>10}  total in {du['workspace']}")
    _out(args, du, "\n".join(lines))
    return 0


def cmd_dockerfile(args: argparse.Namespace) -> int:
    src = Path(args.manifest)
    manifest = load_manifest(src) if src.is_file() else capture_manifest(src)
    written = write_container_files(manifest, args.output, devcontainer=args.devcontainer, pin_installed=args.pin, base_image=args.base_image)
    if args.json:
        print(_dump([str(p) for p in written]))
    elif args.print:
        print((Path(args.output) / "Dockerfile").read_text(encoding="utf-8"))
    else:
        print("\n".join(f"wrote {p}" for p in written))
    return 0


def cmd_check_ignore(args: argparse.Namespace) -> int:
    m = IgnoreMatcher(Path(args.source), use_gitignore=not args.no_gitignore, defaults=DEFAULT_EXCLUDES, extra=tuple(args.exclude or ()))
    res = []
    for p in args.paths:
        res.append({"path": p, "ignored": m.is_ignored(p), "reason": m.explain(p)})
    _out(args, res, "\n".join(f"{'IGNORED' if r['ignored'] else 'kept   '}  {r['path']}  ({r['reason']})" for r in res))
    return 0 if all(r["ignored"] for r in res) else 1


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace", help="workspace directory (default: $IRONTOOLS_CLONER_HOME or ~/.irontools/clones)")
    common.add_argument("--json", action="store_true", help="machine-readable JSON output")

    p = argparse.ArgumentParser(prog="irontools-environment-cloner", description="Disposable, checkpointable replicas of project environments.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, help_: str, func) -> argparse.ArgumentParser:  # type: ignore[no-untyped-def]
        sp = sub.add_parser(name, help=help_, parents=[common])
        sp.set_defaults(func=func)
        return sp

    def excl(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--exclude", action="append", help="extra gitignore-style exclude pattern (repeatable)")
        sp.add_argument("--no-gitignore", action="store_true", help="do not honour .gitignore files")

    sp = add("capture", "capture an environment manifest", cmd_capture)
    sp.add_argument("source", nargs="?", default=".")
    sp.add_argument("-o", "--output")
    sp.add_argument("--env-allow", action="append", help="extra env var glob to capture (repeatable)")
    sp.add_argument("--python", help="interpreter to describe (default: project venv or current)")
    sp.add_argument("--no-files", action="store_true")
    sp.add_argument("--no-mask", action="store_true")
    excl(sp)

    sp = add("drift", "compare two manifests", cmd_drift)
    sp.add_argument("a")
    sp.add_argument("b")
    sp.add_argument("--ignore-files", action="store_true")
    sp.add_argument("--fail", action="store_true", help="exit 1 when there is drift")

    sp = add("clone", "create a sandbox copy of a project", cmd_clone)
    sp.add_argument("source", nargs="?", default=".")
    sp.add_argument("--name")
    sp.add_argument("--ttl", help="time to live, e.g. 30m, 2h, 7d")
    sp.add_argument("--label", action="append", help="KEY=VALUE (repeatable)")
    sp.add_argument("--link-mode", choices=["auto", "copy", "hardlink", "reflink"], default=None,
                    help="file cloning mode (auto prefers CoW reflink/clonefile with copy fallback)")
    sp.add_argument("--strategy", choices=["copy", "hardlink", "auto", "reflink"], default=None,
                    help="alias for --link-mode")
    sp.add_argument("--link", action="append", help="with --link-mode hardlink: only link files matching this glob")
    sp.add_argument("--venv", action="store_true", help="create a virtualenv for the clone")
    sp.add_argument("--reuse-venv", help="reuse an existing base virtualenv read-only via .pth")
    sp.add_argument("--no-pip", action="store_true", help="create the venv without pip")
    sp.add_argument("--no-pip-cache", action="store_true", help="disable shared workspace PIP_CACHE_DIR")
    sp.add_argument("--install", action="store_true", help="pip install -r requirements into the venv (uses the network)")
    sp.add_argument("--requirements", help="requirements file relative to the project (default requirements.txt)")
    excl(sp)

    sp = add("fork", "clone a clone (N parallel forks)", cmd_fork)
    sp.add_argument("clone")
    sp.add_argument("-n", "--count", type=int, default=1)
    sp.add_argument("--name")
    sp.add_argument("--ttl")
    sp.add_argument("--label", action="append")

    sp = add("run", "run a command inside a clone", cmd_run)
    sp.add_argument("clone")
    sp.add_argument("--env", action="append", help="KEY=VALUE override (repeatable)")
    sp.add_argument("--timeout", type=float, default=600.0)
    sp.add_argument("--cwd", help="subdirectory of the clone to run in")
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("cmd", nargs="*", help="command and arguments (put them after --)")

    sp = add("runs", "show the run log (or one run's output)", cmd_runs)
    sp.add_argument("clone")
    sp.add_argument("run", nargs="?")

    sp = add("checkpoint", "checkpoint a clone's files", cmd_checkpoint)
    sp.add_argument("clone")
    sp.add_argument("-m", "--message")
    sp.add_argument("--id", help="explicit checkpoint id")

    sp = add("checkpoints", "list checkpoints", cmd_checkpoints)
    sp.add_argument("clone")

    sp = add("restore", "restore a clone to a checkpoint", cmd_restore)
    sp.add_argument("clone")
    sp.add_argument("checkpoint")
    sp.add_argument("--dry-run", action="store_true")

    sp = add("diff", "diff a clone against base/source/checkpoint", cmd_diff)
    sp.add_argument("clone")
    sp.add_argument("--against", default="base", help="base (default), source, or a checkpoint id")
    sp.add_argument("--stat", action="store_true")
    sp.add_argument("-U", "--context", type=int, default=3)

    sp = add("patch", "export the clone's changes as a patch", cmd_patch)
    sp.add_argument("clone")
    sp.add_argument("--against", default="base")
    sp.add_argument("--format", choices=["unified", "json"], default="unified")
    sp.add_argument("-o", "--output")

    sp = add("apply", "apply a clone's changes (or a patch file) to the source / a directory", cmd_apply)
    sp.add_argument("patch_or_clone")
    sp.add_argument("--to", help="target directory (default: the clone's source)")
    sp.add_argument("--against", default="base")
    sp.add_argument("--yes", action="store_true", help="actually write (default is a dry run)")
    sp.add_argument("--force", action="store_true", help="overwrite conflicting files")

    sp = add("list", "list clones", cmd_list)
    sp.add_argument("--label", action="append")

    sp = add("inspect", "show details of a clone", cmd_inspect)
    sp.add_argument("clone")

    sp = add("destroy", "delete clones", cmd_destroy)
    sp.add_argument("clones", nargs="+")

    sp = add("gc", "remove expired clones and unreferenced blobs", cmd_gc)
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--grace", type=float, default=600.0, help="seconds an unreferenced blob/orphan must age before removal")

    add("du", "disk usage of the workspace", cmd_du)

    sp = add("dockerfile", "generate Dockerfile (+ devcontainer) from a manifest or project dir", cmd_dockerfile)
    sp.add_argument("manifest", help="manifest JSON file or project directory")
    sp.add_argument("-o", "--output", default=".")
    sp.add_argument("--devcontainer", action="store_true")
    sp.add_argument("--pin", action="store_true", help="pin the exact installed distributions")
    sp.add_argument("--base-image")
    sp.add_argument("--print", action="store_true", help="print the Dockerfile")

    sp = add("check-ignore", "explain whether paths are excluded", cmd_check_ignore)
    sp.add_argument("source")
    sp.add_argument("paths", nargs="+")
    excl(sp)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    # Split off everything after the first "--" ourselves: on Python 3.10 argparse binds an
    # empty list to the `cmd` positional (nargs="*") before it reaches "--", then rejects the
    # command as unrecognized arguments.
    tail: list[str] | None = None
    if "--" in argv:
        i = argv.index("--")
        argv, tail = argv[:i], argv[i + 1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    if tail is not None:
        if not hasattr(args, "cmd"):
            parser.error(f"unrecognized arguments: -- {' '.join(tail)}")
        args.cmd = list(args.cmd or []) + tail
    try:
        return int(args.func(args) or 0)
    except (CloneNotFound, CheckpointError, BlobNotFound) as exc:
        print(f"error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 2
    except (CloneError, ManifestError, PatchError, RunError, LockTimeout, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
