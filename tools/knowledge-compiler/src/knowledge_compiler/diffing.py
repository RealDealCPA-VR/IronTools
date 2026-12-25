"""Detect which compiled procedures/tools changed between two compilations."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from .model import Bundle, Procedure, ToolSpec, _semantic, stable_hash

PROC_FIELDS = ("title", "description", "parameters", "preconditions", "warnings", "risk")
TOOL_FIELDS = ("description", "parameters", "risk", "http", "cli", "kind")


@dataclass
class Change:
    name: str
    kind: str  # procedure | http | cli
    status: str  # added | removed | changed | renamed
    fields: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    old_hash: str = ""
    new_hash: str = ""
    renamed_from: str | None = None


@dataclass
class BundleDiff:
    changes: list[Change] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.changes)

    def affected_tools(self) -> list[str]:
        return [c.name for c in self.changes if c.status != "removed"]

    def to_dict(self) -> dict[str, Any]:
        return {"changed": self.changed, "changes": [asdict(c) for c in self.changes], "unchanged": self.unchanged,
                "summary": self.summary_counts()}

    def summary_counts(self) -> dict[str, int]:
        out = {"added": 0, "removed": 0, "changed": 0, "renamed": 0, "unchanged": len(self.unchanged)}
        for c in self.changes:
            out[c.status] += 1
        return out

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def format_text(self) -> str:
        lines = []
        sym = {"added": "+", "removed": "-", "changed": "~", "renamed": ">"}
        for c in self.changes:
            line = f"{sym[c.status]} {c.name} [{c.kind}] {c.status}"
            if c.renamed_from:
                line += f" (from {c.renamed_from})"
            if c.fields:
                line += ": " + ", ".join(c.fields)
            lines.append(line)
            for s in c.steps:
                lines.append(f"    {s}")
        cnt = self.summary_counts()
        lines.append(", ".join(f"{v} {k}" for k, v in cnt.items()))
        return "\n".join(lines)


def _step_changes(old: Procedure, new: Procedure) -> list[str]:
    out = []
    n = max(len(old.steps), len(new.steps))
    for i in range(n):
        a = old.steps[i] if i < len(old.steps) else None
        b = new.steps[i] if i < len(new.steps) else None
        if a is None and b is not None:
            out.append(f"step {b.index} added: {b.text[:60]}")
        elif b is None and a is not None:
            out.append(f"step {a.index} removed: {a.text[:60]}")
        elif a is not None and b is not None:
            parts = []
            if [_semantic(c.to_dict()) for c in a.commands] != [_semantic(c.to_dict()) for c in b.commands]:
                parts.append("commands")
            if [_semantic(e.to_dict()) for e in a.all_expectations()] != [_semantic(e.to_dict()) for e in b.all_expectations()]:
                parts.append("expectations")
            if a.text != b.text:
                parts.append("text")
            if a.risk != b.risk:
                parts.append(f"risk {a.risk}->{b.risk}")
            if a.captures != b.captures:
                parts.append("captures")
            if parts:
                out.append(f"step {b.index} changed: {', '.join(parts)}")
    return out


def _field_changes(a: dict, b: dict, names: tuple[str, ...]) -> list[str]:
    return [f for f in names if _semantic(a.get(f)) != _semantic(b.get(f))]


def _content_hash(obj: Procedure | ToolSpec) -> str:
    """Hash without identity fields (name/id/title/section path) for rename detection."""
    d = _semantic(obj.to_dict())
    for k in ("id", "name", "title", "section_path", "procedure_id"):
        d.pop(k, None)
    return stable_hash(d)


def diff_bundles(old: Bundle, new: Bundle) -> BundleDiff:
    d = BundleDiff()
    old_tools = {t.name: t for t in old.tools}
    new_tools = {t.name: t for t in new.tools}
    old_procs = {p.id: p for p in old.procedures}
    new_procs = {p.id: p for p in new.procedures}
    removed = [n for n in old_tools if n not in new_tools]
    added = [n for n in new_tools if n not in old_tools]
    # renames: identical content hash under a different name
    old_by_hash = {}
    for n in removed:
        t = old_tools[n]
        old_by_hash.setdefault((t.kind, _content_hash(old_procs[n] if n in old_procs else t)), n)
    renamed: dict[str, str] = {}
    for n in added:
        t = new_tools[n]
        src = old_by_hash.get((t.kind, _content_hash(new_procs[n] if n in new_procs else t)))
        if src and src not in renamed.values():
            renamed[n] = src
    for name in sorted(set(old_tools) | set(new_tools)):
        if name in renamed.values():
            continue
        a = old_tools.get(name)
        b = new_tools.get(name)
        if name in renamed:
            src = renamed[name]
            d.changes.append(Change(name, b.kind, "renamed", old_hash=old_tools[src].hash, new_hash=b.hash, renamed_from=src))
            continue
        if a is None and b is not None:
            d.changes.append(Change(name, b.kind, "added", new_hash=b.hash))
            continue
        if b is None and a is not None:
            d.changes.append(Change(name, a.kind, "removed", old_hash=a.hash))
            continue
        assert a is not None and b is not None
        if b.kind == "procedure" and name in old_procs and name in new_procs:
            pa, pb = old_procs[name], new_procs[name]
            if pa.hash == pb.hash:
                d.unchanged.append(name)
                continue
            fields_ = _field_changes(pa.to_dict(), pb.to_dict(), PROC_FIELDS)
            steps = _step_changes(pa, pb)
            if steps:
                fields_.append("steps")
            d.changes.append(Change(name, "procedure", "changed", fields_, steps, pa.hash, pb.hash))
        else:
            if a.hash == b.hash:
                d.unchanged.append(name)
                continue
            d.changes.append(Change(name, b.kind, "changed", _field_changes(a.to_dict(), b.to_dict(), TOOL_FIELDS),
                                    [], a.hash, b.hash))
    return d


def lock_data(bundle: Bundle) -> dict[str, Any]:
    """Compact name -> hash map suitable for committing next to docs."""
    procs = {p.id: p.hash for p in bundle.procedures}
    return {"format": "knowledge-compiler/lock", "version": 1,
            "tools": {t.name: {"kind": t.kind, "hash": procs.get(t.name, t.hash)} for t in bundle.tools}}


def diff_lock(lock: dict[str, Any], new: Bundle) -> BundleDiff:
    d = BundleDiff()
    procs = {p.id: p.hash for p in new.procedures}
    old = lock.get("tools", {})
    newmap = {t.name: (t.kind, procs.get(t.name, t.hash)) for t in new.tools}
    for name in sorted(set(old) | set(newmap)):
        if name not in newmap:
            d.changes.append(Change(name, old[name]["kind"], "removed", old_hash=old[name]["hash"]))
        elif name not in old:
            d.changes.append(Change(name, newmap[name][0], "added", new_hash=newmap[name][1]))
        elif old[name]["hash"] != newmap[name][1]:
            d.changes.append(Change(name, newmap[name][0], "changed", ["content"], [], old[name]["hash"], newmap[name][1]))
        else:
            d.unchanged.append(name)
    return d
