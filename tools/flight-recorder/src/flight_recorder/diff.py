"""Aligned diff of two runs.

Events are first collapsed into *steps* (a ``tool_call`` and its ``tool_result`` become
one step), each step gets a signature (``tool:read_file``, ``llm:gpt``, ``state:total``,
...), and the two signature sequences are aligned with :class:`difflib.SequenceMatcher`.
Aligned steps are compared field by field, ignoring volatile values (timestamps,
latencies, call/span ids). Run-level differences (inputs, status, outcome, totals) are
reported separately.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any

from .trace import Event, Run, short


@dataclass
class Step:
    sig: str
    kind: str
    seq: int
    label: str
    fields: dict[str, Any]


@dataclass
class FieldChange:
    path: str
    a: Any
    b: Any

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "a": self.a, "b": self.b}


@dataclass
class DiffEntry:
    op: str  # same | changed | added | removed
    sig: str
    a_seq: int | None
    b_seq: int | None
    label: str
    changes: list[FieldChange] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "sig": self.sig,
            "a_seq": self.a_seq,
            "b_seq": self.b_seq,
            "label": self.label,
            "changes": [c.to_dict() for c in self.changes],
        }


@dataclass
class RunDiff:
    a_run_id: str
    b_run_id: str
    entries: list[DiffEntry]
    run_changes: list[FieldChange]
    a_status: str
    b_status: str

    @property
    def identical(self) -> bool:
        return not self.run_changes and all(e.op == "same" for e in self.entries)

    @property
    def counts(self) -> dict[str, int]:
        out = {"same": 0, "changed": 0, "added": 0, "removed": 0}
        for e in self.entries:
            out[e.op] += 1
        return out

    @property
    def first_difference(self) -> DiffEntry | None:
        for e in self.entries:
            if e.op != "same":
                return e
        return None

    def to_dict(self) -> dict[str, Any]:
        first = self.first_difference
        return {
            "a": self.a_run_id,
            "b": self.b_run_id,
            "identical": self.identical,
            "counts": self.counts,
            "status": {"a": self.a_status, "b": self.b_status},
            "run_changes": [c.to_dict() for c in self.run_changes],
            "first_difference": first.to_dict() if first else None,
            "entries": [e.to_dict() for e in self.entries],
        }

    def render(self, *, show_same: bool = False, color: bool = False) -> str:
        def paint(text: str, code: str) -> str:
            return f"\x1b[{code}m{text}\x1b[0m" if color else text

        c = self.counts
        lines = [
            f"diff {self.a_run_id} -> {self.b_run_id}: "
            + ("identical" if self.identical else
               f"{c['changed']} changed, {c['added']} added, {c['removed']} removed, {c['same']} same"),
        ]
        if self.run_changes:
            lines.append("run:")
            for ch in self.run_changes:
                lines.append(paint(f"  ~ {ch.path}: {short(ch.a, 50)} -> {short(ch.b, 50)}", "33"))
        lines.append("steps:")
        for e in self.entries:
            a = "-" if e.a_seq is None else str(e.a_seq)
            b = "-" if e.b_seq is None else str(e.b_seq)
            pos = f"[{a:>3}|{b:>3}]"
            if e.op == "same":
                if show_same:
                    lines.append(f"  {pos}   {e.label}")
                continue
            if e.op == "added":
                lines.append(paint(f"  {pos} + {e.label}", "32"))
            elif e.op == "removed":
                lines.append(paint(f"  {pos} - {e.label}", "31"))
            else:
                lines.append(paint(f"  {pos} ~ {e.label}", "33"))
                for ch in e.changes:
                    lines.append(f"           {ch.path}: {short(ch.a, 50)} -> {short(ch.b, 50)}")
        if not any(e.op != "same" for e in self.entries):
            lines.append("  (no step differences)")
        return "\n".join(lines)


def to_steps(run: Run) -> list[Step]:
    """Collapse a run's events into comparable steps."""
    results = run.results_by_call_id()
    steps: list[Step] = []
    for ev in run.events:
        d = ev.data
        t = ev.type
        if t == "tool_call":
            res = results.get(str(d.get("call_id")))
            rd = res.data if res is not None else {}
            fields = {"args": d.get("args"), "ok": rd.get("ok"), "output": rd.get("output")}
            if rd.get("error"):
                fields["error"] = rd.get("error")
            steps.append(Step(f"tool:{d.get('tool')}", "tool", ev.seq,
                              f"tool {d.get('tool')}({short(d.get('args'), 40)})", fields))
        elif t == "llm_call":
            steps.append(Step(f"llm:{d.get('model')}", "llm", ev.seq,
                              f"llm {d.get('model')} {short(d.get('prompt'), 40)}",
                              {"prompt": d.get("prompt"), "response": d.get("response"),
                               "tokens_in": d.get("tokens_in"), "tokens_out": d.get("tokens_out")}))
        elif t == "decision":
            steps.append(Step("decision", "decision", ev.seq, f"decision {short(d.get('thought'), 50)}",
                              {"thought": d.get("thought"), "options": d.get("options"), "chosen": d.get("chosen")}))
        elif t == "state_change":
            steps.append(Step(f"state:{d.get('key')}", "state", ev.seq,
                              f"state {d.get('key')} = {short(d.get('after'), 40)}",
                              {"before": d.get("before"), "after": d.get("after")}))
        elif t == "observation":
            steps.append(Step(f"obs:{d.get('source')}", "observation", ev.seq,
                              f"observation {d.get('source')}: {short(d.get('content'), 40)}",
                              {"content": d.get("content")}))
        elif t == "error":
            steps.append(Step(f"error:{d.get('kind')}", "error", ev.seq,
                              f"error {d.get('kind')}: {short(d.get('message'), 50)}",
                              {"message": d.get("message")}))
        elif t == "span_start":
            steps.append(Step(f"span:{d.get('name')}", "span", ev.seq, f"span {d.get('name')}",
                              {"attrs": d.get("attrs")}))
    return steps


def field_changes(a: Any, b: Any, path: str = "") -> list[FieldChange]:
    """Recursive structural diff returning leaf-level changes."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[FieldChange] = []
        for k in sorted(set(a) | set(b), key=str):
            sub = f"{path}.{k}" if path else str(k)
            if k not in a:
                out.append(FieldChange(sub, None, b[k]))
            elif k not in b:
                out.append(FieldChange(sub, a[k], None))
            else:
                out.extend(field_changes(a[k], b[k], sub))
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out.extend(field_changes(x, y, f"{path}[{i}]"))
        return out
    if isinstance(a, bool) != isinstance(b, bool):
        return [FieldChange(path or "value", a, b)]
    if a == b:
        return []
    return [FieldChange(path or "value", a, b)]


def _run_level(a: Run, b: Run) -> list[FieldChange]:
    changes: list[FieldChange] = []
    if a.goal != b.goal:
        changes.append(FieldChange("goal", a.goal, b.goal))
    if a.agent != b.agent:
        changes.append(FieldChange("agent", a.agent, b.agent))
    changes.extend(field_changes(a.inputs, b.inputs, "inputs"))
    if a.status != b.status:
        changes.append(FieldChange("status", a.status, b.status))
    changes.extend(field_changes(a.outcome, b.outcome, "outcome"))
    sa = a.end.data.get("summary") if a.end else None
    sb = b.end.data.get("summary") if b.end else None
    if sa != sb:
        changes.append(FieldChange("summary", sa, sb))
    return changes


def diff_runs(a: Run, b: Run) -> RunDiff:
    """Align and compare two runs."""
    sa, sb = to_steps(a), to_steps(b)
    sm = difflib.SequenceMatcher(None, [s.sig for s in sa], [s.sig for s in sb], autojunk=False)
    entries: list[DiffEntry] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for x, y in zip(sa[i1:i2], sb[j1:j2]):
                ch = field_changes(x.fields, y.fields)
                entries.append(DiffEntry("changed" if ch else "same", x.sig, x.seq, y.seq,
                                         y.label if ch else x.label, ch))
        else:
            # differing signatures: report the old steps as removed and the new ones as added
            for x in sa[i1:i2]:
                entries.append(DiffEntry("removed", x.sig, x.seq, None, x.label))
            for y in sb[j1:j2]:
                entries.append(DiffEntry("added", y.sig, None, y.seq, y.label))
    return RunDiff(a.run_id, b.run_id, entries, _run_level(a, b), a.status, b.status)


def step_signatures(run: Run) -> list[str]:
    return [s.sig for s in to_steps(run)]


def events_equivalent(a: Event, b: Event) -> bool:
    """True when two events agree on type and payload (ignoring volatile fields)."""
    volatile = {"latency_ms", "call_id"}
    da = {k: v for k, v in a.data.items() if k not in volatile}
    db = {k: v for k, v in b.data.items() if k not in volatile}
    return a.type == b.type and da == db
