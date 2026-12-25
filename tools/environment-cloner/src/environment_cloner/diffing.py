"""Diffs between a clone and its source / baseline / checkpoints, patch export and safe apply.

Two patch formats are produced:

* **JSON patch** (exact, binary-safe): every change carries the baseline sha256 of the file it
  expects to replace, which is how conflicts are detected when applying to a source that moved on.
* **Unified patch** (git-compatible text) for humans and ``git apply``. :func:`apply_unified`
  can also apply unified patches produced by other tools (context matching with offset search).
"""

from __future__ import annotations

import base64
import binascii
import difflib
import os
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .checkpoint import checkpoint_index, current_index
from .clone import clone_matcher
from .fileset import FileEntry, index_of, scan_tree, sha256_bytes, sha256_file
from .workspace import CloneMeta, Workspace

PATCH_SCHEMA = "irontools.environment-cloner/patch"
PATCH_VERSION = 1
MAX_TEXT_DIFF_BYTES = 2_000_000


class PatchError(ValueError):
    pass


# --------------------------------------------------------------------------- tree diffs


@dataclass
class TreeDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    mode_changed: list[str] = field(default_factory=list)
    unchanged: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed or self.modified or self.mode_changed)

    def to_dict(self) -> dict[str, Any]:
        return {"added": self.added, "removed": self.removed, "modified": self.modified,
                "mode_changed": self.mode_changed, "unchanged": self.unchanged}


def diff_indexes(old: dict[str, FileEntry], new: dict[str, FileEntry]) -> TreeDiff:
    d = TreeDiff()
    for p in sorted(set(old) | set(new)):
        if p not in old:
            d.added.append(p)
        elif p not in new:
            d.removed.append(p)
        elif old[p].sha256 != new[p].sha256:
            d.modified.append(p)
        elif old[p].mode != new[p].mode:
            d.mode_changed.append(p)
        else:
            d.unchanged += 1
    return d


def is_binary(data: bytes) -> bool:
    if b"\x00" in data[:8192]:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def unified_text(path: str, old: bytes | None, new: bytes | None, context: int = 3) -> str:
    """Git-style unified diff for one file (``None`` content means absent)."""
    a_label = "/dev/null" if old is None else f"a/{path}"
    b_label = "/dev/null" if new is None else f"b/{path}"
    header = [f"diff --git a/{path} b/{path}"]
    if old is None:
        header.append("new file mode 100644")
    elif new is None:
        header.append("deleted file mode 100644")
    if (old is not None and is_binary(old)) or (new is not None and is_binary(new)):
        header.append(f"Binary files {a_label} and {b_label} differ")
        return "\n".join(header) + "\n"
    if (old and len(old) > MAX_TEXT_DIFF_BYTES) or (new and len(new) > MAX_TEXT_DIFF_BYTES):
        header.append(f"# {path}: file too large for a text diff")
        return "\n".join(header) + "\n"
    old_lines = (old or b"").decode("utf-8").splitlines(keepends=True)
    new_lines = (new or b"").decode("utf-8").splitlines(keepends=True)
    body = []
    for line in difflib.unified_diff(old_lines, new_lines, a_label, b_label, n=context):
        if not line.endswith("\n"):
            line += "\n\\ No newline at end of file\n"
        body.append(line)
    if not body:
        return ""
    return "\n".join(header) + "\n" + "".join(body)


def diff_stat(text: str) -> tuple[int, int]:
    plus = minus = 0
    for line in text.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            plus += 1
        elif line.startswith("-") and not line.startswith("---"):
            minus += 1
    return plus, minus


# --------------------------------------------------------------------------- sides


@dataclass
class Side:
    """One side of a comparison: a file index plus a way to read content by path."""

    label: str
    index: dict[str, FileEntry]
    read: Callable[[str], bytes]


def dir_side(label: str, root: Path, index: dict[str, FileEntry]) -> Side:
    return Side(label, index, lambda p: (root / p).read_bytes())


def blob_side(label: str, ws: Workspace, index: dict[str, FileEntry]) -> Side:
    return Side(label, index, lambda p: ws.store.get_bytes(index[p].sha256))


def resolve_side(ws: Workspace, meta: CloneMeta, against: str) -> Side:
    """``source`` = live source dir, ``base`` = baseline at clone time, else a checkpoint id."""
    if against == "source":
        src = Path(meta.source)
        if not src.is_dir():
            raise PatchError(f"source {src} no longer exists")
        idx = index_of(scan_tree(src, clone_matcher(src, meta.excludes)))
        return dir_side("source", src, idx)
    cp = "base" if against in ("base", "baseline") else against
    if cp == "base" and not (ws.checkpoints_dir(meta.id) / "base.json").exists():
        cp = "fork-point"
    return blob_side(cp, ws, checkpoint_index(ws, meta.id, cp))


def diff_clone(ws: Workspace, ref: str, against: str = "base", include_text: bool = True, context: int = 3) -> dict[str, Any]:
    """Compare a clone's current tree with *against* (``base``, ``source`` or a checkpoint id)."""
    meta = ws.resolve(ref)
    old = resolve_side(ws, meta, against)
    tree = ws.tree_dir(meta.id)
    new = dir_side("clone", tree, current_index(ws, meta))
    td = diff_indexes(old.index, new.index)
    files = []
    texts: list[str] = []
    for p in td.added + td.removed + td.modified:
        o = old.read(p) if p in old.index else None
        n = new.read(p) if p in new.index else None
        text = unified_text(p, o, n, context)
        plus, minus = diff_stat(text)
        status = "added" if p in td.added else "removed" if p in td.removed else "modified"
        files.append({"path": p, "status": status, "insertions": plus, "deletions": minus,
                      "binary": "Binary files" in text})
        if include_text and text:
            texts.append(text)
    files.sort(key=lambda f: f["path"])
    return {"clone": meta.id, "against": old.label, **td.to_dict(), "files": files,
            "insertions": sum(f["insertions"] for f in files), "deletions": sum(f["deletions"] for f in files),
            "patch": "".join(texts) if include_text else None}


def render_stat(d: dict[str, Any]) -> str:
    lines = []
    for f in d["files"]:
        mark = {"added": "A", "removed": "D", "modified": "M"}[f["status"]]
        detail = "binary" if f["binary"] else f"+{f['insertions']} -{f['deletions']}"
        lines.append(f" {mark} {f['path']}  ({detail})")
    for p in d.get("mode_changed", []):
        lines.append(f" m {p}  (mode)")
    lines.append(f" {len(d['files'])} file(s) changed vs {d['against']}, +{d['insertions']} -{d['deletions']}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- JSON patches


def make_patch(ws: Workspace, ref: str, against: str = "base") -> dict[str, Any]:
    """Build an exact JSON patch transforming *against* into the clone's current tree."""
    meta = ws.resolve(ref)
    old = resolve_side(ws, meta, against)
    tree = ws.tree_dir(meta.id)
    new_idx = current_index(ws, meta)
    td = diff_indexes(old.index, new_idx)
    changes = []
    for p in td.added:
        data = (tree / p).read_bytes()
        changes.append({"path": p, "op": "add", "old_sha256": None, "new_sha256": sha256_bytes(data),
                        "mode": new_idx[p].mode, "content_b64": base64.b64encode(data).decode("ascii")})
    for p in td.modified + td.mode_changed:
        data = (tree / p).read_bytes()
        changes.append({"path": p, "op": "modify", "old_sha256": old.index[p].sha256, "new_sha256": sha256_bytes(data),
                        "mode": new_idx[p].mode, "content_b64": base64.b64encode(data).decode("ascii")})
    for p in td.removed:
        changes.append({"path": p, "op": "delete", "old_sha256": old.index[p].sha256, "new_sha256": None})
    changes.sort(key=lambda c: c["path"])
    # unified text for humans (needs the old content, available now)
    texts = []
    for c in changes:
        o = old.read(c["path"]) if c["op"] != "add" else None
        n = base64.b64decode(c["content_b64"]) if c["op"] != "delete" else None
        texts.append(unified_text(c["path"], o, n))
    return {
        "schema": PATCH_SCHEMA,
        "version": PATCH_VERSION,
        "created": round(time.time(), 3),
        "clone": meta.id,
        "source": meta.source,
        "against": old.label,
        "changes": changes,
        "unified": "".join(texts),
    }


def validate_patch(doc: Any) -> None:
    if not isinstance(doc, dict) or doc.get("schema") != PATCH_SCHEMA:
        raise PatchError("not an environment-cloner JSON patch")
    changes = doc.get("changes", [])
    if not isinstance(changes, list):
        raise PatchError("patch 'changes' must be a list")
    for c in changes:
        if not isinstance(c, dict) or c.get("op") not in ("add", "modify", "delete") or not isinstance(c.get("path"), str):
            raise PatchError(f"bad change entry: {c!r}")
        _safe_rel(c["path"])
        if c["op"] in ("add", "modify"):
            b64 = c.get("content_b64")
            if not isinstance(b64, str):
                raise PatchError(f"missing content_b64 for {c['op']} {c['path']!r}")
            try:
                base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise PatchError(f"invalid base64 content for {c['path']!r}: {exc}") from exc


def _safe_rel(path: str) -> str:
    if not path or "\x00" in path:
        raise PatchError(f"unsafe path in patch: {path!r}")
    p = path.replace("\\", "/")
    if p.startswith("/") or p.endswith("/") or re.match(r"^[A-Za-z]:", p):
        raise PatchError(f"unsafe path in patch: {path!r}")
    raw_parts = p.split("/")
    if any(part == ".." for part in raw_parts):
        raise PatchError(f"unsafe path in patch: {path!r}")
    parts = [part for part in raw_parts if part and part != "."]
    if not parts:
        raise PatchError(f"unsafe path in patch: {path!r}")
    return "/".join(parts)


def _file_sha(path: Path) -> str | None:
    return sha256_file(path) if path.is_file() else None


def _atomic_write(path: Path, data: bytes, mode: int | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(2)}.apply-tmp")
    try:
        tmp.write_bytes(data)
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                try:
                    os.chmod(path, 0o666)
                except OSError:
                    pass
                time.sleep(0.01 * (attempt + 1))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def apply_patch(patch: dict[str, Any], target: str | os.PathLike[str], dry_run: bool = True, force: bool = False) -> dict[str, Any]:
    """Apply a JSON patch to *target* with conflict detection.

    A change conflicts when the target file is neither in the expected *old* state nor already in
    the *new* state. With conflicts and without ``force`` nothing is written. Returns a report
    including an ``undo`` patch that restores the previous content of every touched file.
    """
    validate_patch(patch)
    root = Path(target).resolve()
    plan: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    already: list[str] = []
    for c in patch["changes"]:
        rel = _safe_rel(c["path"])
        f = root / rel
        cur = _file_sha(f)
        op = c["op"]
        if op == "add":
            if cur is None:
                plan.append(c)
            elif cur == c["new_sha256"]:
                already.append(rel)
            else:
                conflicts.append({"path": rel, "op": op, "reason": "file already exists with different content"})
        elif op == "modify":
            if cur == c["new_sha256"] and (c["old_sha256"] != c["new_sha256"] or c.get("mode") is None
                                           or (f.stat().st_mode & 0o777) == c["mode"]):
                already.append(rel)
            elif cur == c["old_sha256"]:
                plan.append(c)
            elif cur is None:
                conflicts.append({"path": rel, "op": op, "reason": "file was deleted in the target"})
            else:
                conflicts.append({"path": rel, "op": op, "reason": "file changed in the target since the clone was made"})
        else:  # delete
            if cur is None:
                already.append(rel)
            elif cur == c["old_sha256"]:
                plan.append(c)
            else:
                conflicts.append({"path": rel, "op": op, "reason": "file changed in the target; refusing to delete"})
    if force:
        plan += [c for c in patch["changes"] if _safe_rel(c["path"]) in {x["path"] for x in conflicts}]
    blocked = bool(conflicts) and not force
    undo_changes = []
    applied: list[str] = []
    if not dry_run and not blocked:
        for c in plan:
            rel = _safe_rel(c["path"])
            f = root / rel
            if f.is_file():
                prev = f.read_bytes()
                undo_changes.append({"path": rel, "op": "modify" if c["op"] != "delete" else "add",
                                     "old_sha256": c.get("new_sha256"), "new_sha256": sha256_bytes(prev),
                                     "mode": f.stat().st_mode & 0o777, "content_b64": base64.b64encode(prev).decode("ascii")})
                if c["op"] == "delete":
                    undo_changes[-1]["old_sha256"] = None
            else:
                undo_changes.append({"path": rel, "op": "delete", "old_sha256": c.get("new_sha256"), "new_sha256": None})
            if c["op"] == "delete":
                try:
                    f.chmod(0o666)
                except OSError:
                    pass
                f.unlink(missing_ok=True)
            else:
                _atomic_write(f, base64.b64decode(c["content_b64"]), c.get("mode"))
            applied.append(rel)
    return {
        "target": str(root),
        "dry_run": dry_run,
        "ok": not blocked,
        "would_apply" if dry_run else "applied": [c["path"] for c in plan] if dry_run else applied,
        "already_applied": already,
        "conflicts": conflicts,
        "undo": {"schema": PATCH_SCHEMA, "version": PATCH_VERSION, "created": round(time.time(), 3), "clone": patch.get("clone"),
                 "source": str(root), "against": "undo", "changes": undo_changes, "unified": ""} if undo_changes else None,
    }


# --------------------------------------------------------------------------- unified diff applier


@dataclass
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    lines: list[str]  # with leading ' ', '-', '+'
    new_no_newline: bool = False  # "\ No newline at end of file" after a new-side line


@dataclass
class FilePatch:
    old_path: str | None
    new_path: str | None
    hunks: list[Hunk] = field(default_factory=list)
    binary: bool = False


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _strip_prefix(p: str) -> str | None:
    p = p.split("\t", 1)[0].strip()
    if p == "/dev/null":
        return None
    if p.startswith(("a/", "b/")):
        p = p[2:]
    return p


def parse_unified(text: str) -> list[FilePatch]:
    """Parse a (git or plain) unified diff into file patches."""
    files: list[FilePatch] = []
    lines = text.splitlines()
    i = 0
    cur: FilePatch | None = None
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git "):
            cur = None
            i += 1
            continue
        if line.startswith("Binary files "):
            m = re.match(r"Binary files (.+) and (.+) differ$", line)
            if m:
                files.append(FilePatch(_strip_prefix(m.group(1)), _strip_prefix(m.group(2)), binary=True))
            i += 1
            continue
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            cur = FilePatch(_strip_prefix(line[4:]), _strip_prefix(lines[i + 1][4:]))
            files.append(cur)
            i += 2
            continue
        m = _HUNK_RE.match(line)
        if m and cur is not None:
            old_len = int(m.group(2)) if m.group(2) is not None else 1
            new_len = int(m.group(4)) if m.group(4) is not None else 1
            h = Hunk(int(m.group(1)), old_len, int(m.group(3)), new_len, [])
            i += 1
            old_seen = new_seen = 0
            while i < len(lines):
                hl = lines[i]
                if hl.startswith("\\"):
                    if h.lines and h.lines[-1][:1] in " +":
                        h.new_no_newline = True
                    i += 1
                    continue
                if old_seen >= h.old_len and new_seen >= h.new_len:
                    break
                tag = hl[:1] or " "
                if tag not in " +-":
                    break
                h.lines.append(tag + hl[1:])
                if tag in " -":
                    old_seen += 1
                if tag in " +":
                    new_seen += 1
                i += 1
            cur.hunks.append(h)
            continue
        i += 1
    return files


def _apply_hunks(old_lines: list[str], hunks: list[Hunk], old_no_newline: bool = False) -> tuple[list[str] | None, str | None, bool]:
    """Apply hunks to lines (without line endings). Returns (new_lines, error, ends_without_newline)."""
    out: list[str] = []
    pos = 0  # index into old_lines
    offset = 0
    no_newline_end = False
    for h in hunks:
        old_part = [ln[1:] for ln in h.lines if ln[:1] in " -"]
        new_part = [ln[1:] for ln in h.lines if ln[:1] in " +"]
        if h.new_no_newline:
            no_newline_end = True
        expected = max(h.old_start - 1 + offset, 0) if h.old_len else max(h.old_start + offset, 0)
        found = None
        if old_lines[expected : expected + len(old_part)] == old_part and expected >= pos:
            found = expected
        else:
            for delta in range(1, len(old_lines) + 1):
                for cand in (expected - delta, expected + delta):
                    if pos <= cand <= len(old_lines) - len(old_part) and old_lines[cand : cand + len(old_part)] == old_part:
                        found = cand
                        break
                if found is not None:
                    break
        if found is None:
            return None, f"hunk @@ -{h.old_start},{h.old_len} @@ does not apply", False
        out.extend(old_lines[pos:found])
        out.extend(new_part)
        pos = found + len(old_part)
        offset = found - (h.old_start - 1 if h.old_len else h.old_start)
    if pos < len(old_lines) and old_no_newline:
        no_newline_end = True
    out.extend(old_lines[pos:])
    return out, None, no_newline_end


def apply_unified(text: str, target: str | os.PathLike[str], dry_run: bool = True) -> dict[str, Any]:
    """Apply a unified diff to *target*. All-or-nothing: on any failure nothing is written."""
    root = Path(target).resolve()
    results: dict[str, bytes | None] = {}
    errors: list[dict[str, str]] = []
    for fp in parse_unified(text):
        path = fp.new_path or fp.old_path
        if path is None:
            continue
        rel = _safe_rel(path)
        if fp.binary:
            errors.append({"path": rel, "reason": "binary patches need the JSON patch format"})
            continue
        f = root / _safe_rel(fp.old_path or rel)
        if fp.new_path is None:  # deletion
            if not f.is_file():
                errors.append({"path": rel, "reason": "file to delete does not exist"})
                continue
            if fp.hunks:
                try:
                    old_text = f.read_bytes().decode("utf-8")
                except UnicodeDecodeError:
                    errors.append({"path": rel, "reason": "file is not UTF-8 text"})
                    continue
                new_lines, err, _ = _apply_hunks(old_text.splitlines(), fp.hunks)
                if err or new_lines:
                    errors.append({"path": rel, "reason": err or "file content does not match deletion patch"})
                    continue
            results[_safe_rel(fp.old_path or rel)] = None
            continue
        if fp.old_path is None:
            if (root / rel).exists():
                errors.append({"path": rel, "reason": "file to create already exists"})
                continue
            old_text = ""
        else:
            if not f.is_file():
                errors.append({"path": rel, "reason": "file to patch does not exist"})
                continue
            try:
                old_text = f.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                errors.append({"path": rel, "reason": "file is not UTF-8 text"})
                continue
        eol = "\r\n" if "\r\n" in old_text else "\n"
        old_no_nl = bool(old_text) and not old_text.endswith(("\n", "\r"))
        new_lines, err, no_nl = _apply_hunks(old_text.splitlines(), fp.hunks, old_no_newline=old_no_nl)
        if err:
            errors.append({"path": rel, "reason": err})
            continue
        assert new_lines is not None
        body = eol.join(new_lines)
        if new_lines and not no_nl:
            body += eol
        results[rel] = body.encode("utf-8")
    ok = not errors
    if ok and not dry_run:
        for rel, data in results.items():
            f = root / rel
            if data is None:
                try:
                    f.chmod(0o666)
                except OSError:
                    pass
                f.unlink(missing_ok=True)
            else:
                _atomic_write(f, data, None)
    return {"target": str(root), "dry_run": dry_run, "ok": ok, "files": sorted(results), "errors": errors}
