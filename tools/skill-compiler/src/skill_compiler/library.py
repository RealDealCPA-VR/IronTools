"""Skill library: published, versioned, tested skill packages with an ``index.json``."""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .codegen import read_fixtures, read_program, write_package
from .gate import GateResult, run_tests
from .program import LoopSpec, Program, StepSpec, validate_skill_name
from .values import describe, same

INDEX = "index.json"


def parse_version(v: str) -> tuple[int, int, int]:
    try:
        a, b, c = (int(x) for x in v.split("."))
        return a, b, c
    except ValueError:
        return 0, 0, 0


def bump(version: str, level: str) -> str:
    a, b, c = parse_version(version)
    if level == "major":
        return f"{a + 1}.0.0"
    if level == "minor":
        return f"{a}.{b + 1}.0"
    return f"{a}.{b}.{c + 1}"


def _step_sigs(p: Program) -> list[str]:
    out: list[str] = []
    for s in p.steps:
        if isinstance(s, LoopSpec):
            out.append(f"for-each[{','.join(b.tool for b in s.body)}]" + ("?" if s.optional else ""))
        else:
            out.append(s.tool + ("?" if s.optional else ""))
    return out


def _return_keys(p: Program) -> set[str]:
    r = p.returns or {}
    if "object" in r:
        return set(r["object"])
    return set()


def diff_programs(old: Program, new: Program) -> tuple[str | None, list[str]]:
    """Return (bump level or None if equivalent, human-readable changes)."""
    changes: list[str] = []
    level_rank = {"patch": 0, "minor": 1, "major": 2}
    level = -1

    def need(lv: str) -> None:
        nonlocal level
        level = max(level, level_rank[lv])

    op = {p.name: p for p in old.parameters}
    np_ = {p.name: p for p in new.parameters}
    for name in sorted(set(op) - set(np_)):
        changes.append(f"parameter removed: {name}")
        need("major")
    for name in sorted(set(np_) - set(op)):
        if np_[name].required:
            changes.append(f"new required parameter: {name}")
            need("major")
        else:
            changes.append(f"new optional parameter: {name}")
            need("minor")
    for name in sorted(set(op) & set(np_)):
        a, b = op[name], np_[name]
        if a.schema.get("type") != b.schema.get("type"):
            changes.append(f"parameter {name} type {a.schema.get('type')} -> {b.schema.get('type')}")
            need("major")
        if a.required != b.required:
            changes.append(f"parameter {name} is now {'required' if b.required else 'optional'}")
            need("major" if b.required else "minor")
    so, sn = _step_sigs(old), _step_sigs(new)
    if so != sn:
        changes.append(f"procedure changed: {' > '.join(so)}  =>  {' > '.join(sn)}")
        need("minor")
    ro, rn = _return_keys(old), _return_keys(new)
    if ro - rn:
        changes.append(f"return fields removed: {', '.join(sorted(ro - rn))}")
        need("major")
    if rn - ro:
        changes.append(f"return fields added: {', '.join(sorted(rn - ro))}")
        need("minor")
    if so == sn:
        for sa, sb in zip(old.steps, new.steps):
            if sa.optional and sb.optional and not same(sa.condition, sb.condition):
                changes.append(f"{sb.var} condition: {describe(sa.condition)} -> {describe(sb.condition)}")
                need("patch")
            if isinstance(sa, LoopSpec) and isinstance(sb, LoopSpec) and not same(sa.over, sb.over):
                changes.append(f"{sb.var} loop over: {describe(sa.over)} -> {describe(sb.over)}")
                need("patch")
        for (a, _), (b, _) in zip(old.walk(), new.walk()):
            if isinstance(a, StepSpec) and isinstance(b, StepSpec) and not same(a.args, b.args):
                for k in sorted(set(a.args) | set(b.args)):
                    if not same(a.args.get(k), b.args.get(k)):
                        changes.append(f"{b.var} {b.tool}.{k}: {describe(a.args.get(k))} -> {describe(b.args.get(k))}")
                need("patch")
    if not same(old.returns, new.returns) and not (ro ^ rn):
        changes.append(f"return value: {describe(old.returns)} -> {describe(new.returns)}")
        need("patch")
    added_traces = sorted(set(new.source_traces) - set(old.source_traces))
    if added_traces:
        changes.append(f"new source traces: {', '.join(added_traces)}")
        need("patch")
    removed_traces = sorted(set(old.source_traces) - set(new.source_traces))
    if removed_traces:
        changes.append(f"source traces removed: {', '.join(removed_traces)}")
        need("patch")
    if old.description != new.description:
        changes.append("description changed")
        need("patch")
    return ({0: "patch", 1: "minor", 2: "major"}.get(level), changes)


@dataclass
class PublishResult:
    name: str
    status: str  # published | unchanged | rejected
    version: str | None = None
    previous: str | None = None
    bump: str | None = None
    changes: list[str] = field(default_factory=list)
    gate: GateResult | None = None
    path: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "version": self.version,
            "previous": self.previous,
            "bump": self.bump,
            "changes": self.changes,
            "gate": self.gate.to_dict() if self.gate else None,
            "path": self.path,
            "reason": self.reason,
        }


class Library:
    """A directory of published skills: ``<root>/<name>/<version>/`` plus ``index.json``."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    @property
    def index_path(self) -> Path:
        return self.root / INDEX

    def load_index(self) -> dict[str, Any]:
        if not self.index_path.exists():
            return {"skills": {}}
        return json.loads(self.index_path.read_text(encoding="utf-8"))

    def save_index(self, index: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                   newline="\n")

    def entries(self) -> list[dict[str, Any]]:
        idx = self.load_index()["skills"]
        out = []
        for name in sorted(idx):
            e = idx[name]
            versions = e.get("versions") or []
            latest = next((v for v in versions if v["version"] == e.get("latest")), versions[-1] if versions else {})
            out.append({"name": name, "latest": e.get("latest"), "versions": [v["version"] for v in versions],
                        "description": e.get("description", ""), "quality": latest.get("quality"),
                        "path": latest.get("path")})
        return out

    def path_of(self, name: str, version: str | None = None) -> Path:
        idx = self.load_index()["skills"]
        if name not in idx:
            raise KeyError(f"no skill {name!r} in library {self.root}")
        ver = version or idx[name]["latest"]
        if ver not in [v["version"] for v in idx[name]["versions"]]:
            raise KeyError(f"skill {name!r} has no version {ver}")
        validate_skill_name(name)
        validate_skill_name(ver)
        return self.root / name / ver

    def publish(self, pkg_dir: str | Path, *, force: bool = False, run_gate: bool = True,
                timeout: float = 120.0) -> PublishResult:
        """Gate the package, pick the next semantic version and copy it into the library."""
        pkg = Path(pkg_dir)
        program = read_program(pkg)
        validate_skill_name(program.name)
        fixtures = read_fixtures(pkg)
        result = PublishResult(name=program.name, status="rejected")
        if run_gate:
            gate = run_tests(pkg, timeout=timeout)
            result.gate = gate
            if not gate.ok:
                result.reason = f"generated tests did not pass ({gate.summary()})"
                return result
        index = self.load_index()
        entry = index["skills"].get(program.name)
        if entry is None:
            version, level, changes, previous = "1.0.0", None, ["initial version"], None
        else:
            previous = entry["latest"]
            old = read_program(self.root / program.name / previous)
            level, changes = diff_programs(old, program)
            if level is None and not force:
                result.status = "unchanged"
                result.version = previous
                result.previous = previous
                result.reason = "program is identical to the latest published version"
                return result
            level = level or "patch"
            version = bump(previous, level)
        program.version = version
        dest = self.root / program.name / version
        if dest.exists():
            shutil.rmtree(dest)
        write_package(program, fixtures, dest)
        if run_gate:  # re-check the versioned copy (version strings are baked into the code)
            regate = run_tests(dest, timeout=timeout)
            if not regate.ok:
                shutil.rmtree(dest)
                result.reason = f"published copy failed its tests ({regate.summary()})"
                result.gate = regate
                return result
        record = {
            "version": version,
            "path": f"{program.name}/{version}",
            "quality": program.quality.get("score"),
            "grade": program.quality.get("grade"),
            "bump": level,
            "changes": changes,
            "source_traces": program.source_traces,
        }
        if entry is None:
            entry = {"description": program.description, "versions": []}
            index["skills"][program.name] = entry
        entry["versions"].append(record)
        entry["latest"] = version
        entry["description"] = program.description
        self.save_index(index)
        result.status = "published"
        result.version = version
        result.previous = previous
        result.bump = level
        result.changes = changes
        result.path = str(dest)
        return result
