"""Interaction recordings → screen fingerprints → navigation graph (state machine).

A session is a sequence of ``(screen, action)`` steps: the action was performed on the screen and
led to the next step's screen. Screens with the same fingerprint are the same node.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adapters.html import html_to_tree
from .loader import load_tree, tree_from_doc
from .model import UITree
from .roles import is_interactive

SESSION_SCHEMA = "irontools.gui-mapper/session"
GRAPH_SCHEMA = "irontools.gui-mapper/graph"
_STRUCTURAL = frozenset({"heading", "dialog", "form", "tablist", "tab", "window", "navigation", "menubar", "alert"})


# --------------------------------------------------------------------------- fingerprints


def screen_tokens(tree: UITree) -> set[str]:
    """Structural signature of a screen: role+name of controls and landmarks; values, states and
    geometry are ignored so typing into a field does not create a new screen."""
    toks = {"title:" + re.sub(r"\d+", "#", tree.title or tree.root.name)}
    for el in tree.iter():
        if is_interactive(el.role) or el.role in _STRUCTURAL:
            if el.role == "option":
                continue
            name = re.sub(r"\d+", "#", el.name)  # counters and dates should not split screens
            toks.add(f"{el.role}:{name}")
    return toks


def fingerprint(tree: UITree) -> str:
    return hashlib.sha256("\n".join(sorted(screen_tokens(tree))).encode()).hexdigest()[:12]


def screen_name(tree: UITree) -> str:
    dialogs = [el for el in tree.iter() if el.role == "dialog" and el.name
               and el.states.get("open", True) is not False and not el.states.get("offscreen") and el is not tree.root]
    modal = next((d for d in dialogs if d.states.get("modal")), None)
    if modal is not None:
        return modal.name
    if tree.title:
        return tree.title
    heading = next((el for el in tree.iter() if el.role == "heading" and el.name), None)
    return heading.name if heading else (tree.root.name or tree.root.role)


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 1.0


# --------------------------------------------------------------------------- sessions


@dataclass
class Step:
    screen: UITree
    action: dict[str, Any] | None = None


def _load_screen(spec: Any, base: Path) -> UITree:
    if isinstance(spec, str):
        return load_tree(base / spec)
    if not isinstance(spec, dict):
        raise ValueError(f"bad screen spec: {spec!r}")
    if "file" in spec:
        return load_tree(base / spec["file"], spec.get("format", "auto"))
    if "html" in spec:
        return html_to_tree(spec["html"], source=spec.get("source", "inline"))
    return tree_from_doc(spec.get("tree", spec))


def load_session(path: str | os.PathLike[str]) -> list[Step]:
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError(f"{p}: empty session file")
    try:
        head = json.loads(lines[0])
    except ValueError:
        head = None
    if isinstance(head, dict) and "type" in head and "run_id" in head:
        events: list[dict[str, Any]] = []
        for i, ln in enumerate(lines):
            try:
                ev = json.loads(ln)
            except ValueError as exc:
                if i == len(lines) - 1:
                    break  # tolerate crash-truncated trailing IronTrace line
                raise ValueError(f"{p}: malformed IronTrace JSON at line {i + 1}: {exc}") from exc
            if isinstance(ev, dict):
                events.append(ev)
        return session_from_irontrace(events, p.parent)
    doc = json.loads(text)
    return session_from_doc(doc, p.parent)


def session_from_doc(doc: dict[str, Any], base: str | os.PathLike[str] = ".") -> list[Step]:
    if not isinstance(doc, dict):
        raise ValueError("session document must be a JSON object")
    steps = doc.get("steps")
    if not isinstance(steps, list):
        raise ValueError("session document needs a 'steps' list")
    b = Path(base)
    out: list[Step] = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict) or "screen" not in s:
            raise ValueError(f"session step {i} must be an object with 'screen'")
        action = s.get("action")
        if action is not None and not isinstance(action, dict):
            raise ValueError(f"session step {i} 'action' must be an object or null")
        out.append(Step(_load_screen(s["screen"], b), action))
    return out


def session_from_irontrace(events: list[dict[str, Any]], base: str | os.PathLike[str] = ".") -> list[Step]:
    """IronTrace: ``observation`` events with source gui/ui/screen carry screens; ``tool_call``
    events whose tool starts with ``gui.`` are the actions between them."""
    b = Path(base)
    steps: list[Step] = []
    pending: dict[str, Any] | None = None
    valid = [e for e in events if isinstance(e, dict)]
    for ev in sorted(valid, key=lambda e: e.get("seq") if isinstance(e.get("seq"), (int, float)) else 0):
        data = ev.get("data")
        if not isinstance(data, dict):
            continue
        if ev.get("type") == "observation" and str(data.get("source", "")).lower() in ("gui", "ui", "screen"):
            if steps and pending is not None:
                steps[-1].action = pending
            pending = None
            steps.append(Step(_load_screen(data.get("content"), b)))
        elif ev.get("type") == "tool_call" and str(data.get("tool", "")).startswith("gui."):
            raw_args = data.get("args")
            args = raw_args if isinstance(raw_args, dict) else {}
            pending = {"kind": data["tool"][4:], "selector": args.get("selector", ""),
                       **{k: v for k, v in args.items() if k != "selector"}}
    return steps


# --------------------------------------------------------------------------- graph


def action_label(action: dict[str, Any]) -> str:
    if action.get("label"):
        return str(action["label"])
    kind = action.get("kind") or action.get("type") or action.get("name") or "act"
    sel = action.get("selector", "")
    extra = next((action[k] for k in ("value", "text", "option") if k in action), None)
    return f"{kind} {sel}" + (f" = {extra!r}" if extra is not None else "")


@dataclass
class NavGraph:
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    edges: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    start: str | None = None

    def node_for(self, ref: str) -> str:
        if not ref:
            raise KeyError("empty screen reference")
        if ref in self.nodes:
            return ref
        low = ref.lower()
        hits = [nid for nid, n in self.nodes.items() if n["name"].lower() == low or n["fingerprint"].startswith(low)]
        if not hits:
            hits = [nid for nid, n in self.nodes.items() if low in n["name"].lower()]
        if len(hits) != 1:
            raise KeyError(f"{'no' if not hits else 'ambiguous'} screen matches {ref!r}")
        return hits[0]

    def successors(self, nid: str) -> list[dict[str, Any]]:
        return [e for (a, _, _), e in self.edges.items() if a == nid]

    def shortest_path(self, src: str, dst: str) -> list[dict[str, Any]] | None:
        s, d = self.node_for(src), self.node_for(dst)
        if s == d:
            return []
        prev: dict[str, dict[str, Any]] = {}
        seen = {s}
        q = deque([s])
        while q:
            cur = q.popleft()
            for e in sorted(self.successors(cur), key=lambda e: (-e["count"], e["action"])):
                nxt = e["to"]
                if nxt in seen:
                    continue
                seen.add(nxt)
                prev[nxt] = e
                if nxt == d:
                    path = []
                    while nxt != s:
                        edge = prev[nxt]
                        path.append(edge)
                        nxt = edge["from"]
                    return list(reversed(path))
                q.append(nxt)
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"schema": GRAPH_SCHEMA, "version": 1, "start": self.start, "nodes": list(self.nodes.values()),
                "edges": sorted(self.edges.values(), key=lambda e: (e["from"], e["to"], e["action"]))}

    def to_mermaid(self) -> str:
        lines = ["flowchart LR"]
        for nid, n in self.nodes.items():
            label = " ".join(n["name"].split()).replace('"', "'")
            lines.append(f'    {nid}["{label}"]')
        for e in sorted(self.edges.values(), key=lambda e: (e["from"], e["to"], e["action"])):
            label = " ".join(e["action"].split()).replace('"', "'").replace("|", "/")
            if len(label) > 48:
                label = label[:45] + "..."
            count = f" x{e['count']}" if e["count"] > 1 else ""
            lines.append(f'    {e["from"]} -->|"{label}{count}"| {e["to"]}')
        if self.start:
            lines.append(f"    style {self.start} stroke-width:3px")
        return "\n".join(lines)


def build_graph(steps: list[Step], merge_threshold: float = 1.0) -> NavGraph:
    """Build the navigation graph. With ``merge_threshold < 1`` screens whose token sets have a
    Jaccard similarity at or above the threshold are merged into one node."""
    g = NavGraph()
    token_sets: dict[str, set[str]] = {}
    names: dict[str, int] = {}
    ids: list[str] = []
    for step in steps:
        fp = fingerprint(step.screen)
        toks = screen_tokens(step.screen)
        nid = next((n for n, node in g.nodes.items() if node["fingerprint"] == fp), None)
        if nid is None and merge_threshold < 1.0:
            nid = next((n for n, t in token_sets.items() if jaccard(t, toks) >= merge_threshold), None)
        if nid is None:
            nid = f"s{len(g.nodes)}"
            name = screen_name(step.screen)
            names[name] = names.get(name, 0) + 1
            if names[name] > 1:
                name = f"{name} ({names[name]})"
            g.nodes[nid] = {"id": nid, "name": name, "fingerprint": fp, "visits": 0, "controls": sum(1 for el in step.screen.iter() if is_interactive(el.role))}
            token_sets[nid] = toks
        g.nodes[nid]["visits"] += 1
        ids.append(nid)
    g.start = ids[0] if ids else None
    for i, step in enumerate(steps[:-1]):
        if not step.action:
            continue
        label = action_label(step.action)
        key = (ids[i], ids[i + 1], label)
        e = g.edges.get(key)
        if e is None:
            e = g.edges[key] = {"from": ids[i], "to": ids[i + 1], "action": label, "count": 0,
                                "kind": step.action.get("kind"), "selector": step.action.get("selector")}
        e["count"] += 1
    return g


def render_graph(g: NavGraph) -> str:
    out = [f"{len(g.nodes)} screens, {len(g.edges)} transitions (start: {g.start})"]
    for nid, n in g.nodes.items():
        out.append(f"  {nid}  {n['name']}  [{n['fingerprint']}] visits={n['visits']} controls={n['controls']}")
        for e in g.successors(nid):
            out.append(f"      --{e['action']}--> {e['to']}" + (f" (x{e['count']})" if e["count"] > 1 else ""))
    return "\n".join(out)
