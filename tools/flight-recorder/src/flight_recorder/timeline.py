"""Span tree construction and terminal timeline rendering."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .trace import Event, Run, short

SPAN_TYPES = ("span_start", "tool_call", "llm_call")


@dataclass
class Node:
    kind: str  # run | span | tool | llm | decision | state | observation | error | end | event
    label: str
    seq: int
    offset_ms: float
    duration_ms: float | None = None
    ok: bool | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    span_id: str | None = None
    children: list["Node"] = field(default_factory=list)

    def walk(self, depth: int = 0):
        yield depth, self
        for c in self.children:
            yield from c.walk(depth + 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "seq": self.seq,
            "offset_ms": self.offset_ms,
            "duration_ms": self.duration_ms,
            "ok": self.ok,
            "detail": self.detail,
            "span_id": self.span_id,
            "children": [c.to_dict() for c in self.children],
        }


def _offset(run: Run, ev: Event) -> float:
    return round((ev.ts - run.started) * 1000.0, 3)


def build_tree(run: Run) -> Node:
    """Turn a run into a tree of nodes using ``span_id``/``parent_id``."""
    root = Node("run", run.goal or run.run_id, 0, 0.0, run.duration_ms,
                None if run.end is None else run.status == "success",
                {"run_id": run.run_id, "agent": run.agent, "status": run.status, "inputs": run.inputs})
    by_span: dict[str, Node] = {}
    by_call: dict[str, Node] = {}

    # pass 1: nodes that open spans
    span_nodes: dict[int, Node] = {}
    for ev in run.events:
        d = ev.data
        node: Node | None = None
        if ev.type == "span_start":
            attrs = d.get("attrs") if isinstance(d.get("attrs"), dict) else {}
            label = str(d.get("name", "span"))
            if attrs:
                parts = []
                for k, v in attrs.items():
                    if isinstance(v, str) and len(v) <= 24 and "\n" not in v and "\r" not in v:
                        parts.append(f"{k}={v}")
                    else:
                        parts.append(f"{k}={short(v, 24)}")
                label += " " + " ".join(parts)
            node = Node("span", label, ev.seq, _offset(run, ev), detail={"attrs": attrs} if attrs else {})
        elif ev.type == "tool_call":
            node = Node("tool", f"{d.get('tool')}({short(d.get('args'), 48)})", ev.seq, _offset(run, ev),
                        detail={"tool": d.get("tool"), "args": d.get("args")})
            if d.get("call_id") is not None:
                by_call[str(d.get("call_id"))] = node
        elif ev.type == "llm_call":
            lat = float(d.get("latency_ms", 0.0) or 0.0)
            node = Node("llm", f"{d.get('model')} {short(d.get('prompt'), 40)}", ev.seq,
                        max(0.0, round(_offset(run, ev) - lat, 3)), lat, True,
                        {"model": d.get("model"), "prompt": d.get("prompt"), "response": d.get("response"),
                         "tokens_in": d.get("tokens_in"), "tokens_out": d.get("tokens_out")})
        if node is not None:
            node.span_id = ev.span_id
            span_nodes[ev.seq] = node
            if ev.span_id:
                by_span[ev.span_id] = node

    parent_of_node: dict[int, Node] = {}

    def creates_cycle(parent: Node, child: Node) -> bool:
        cur: Node | None = parent
        seen: set[int] = set()
        while cur is not None:
            if cur is child:
                return True
            if id(cur) in seen:
                return True
            seen.add(id(cur))
            cur = parent_of_node.get(id(cur))
        return False

    def parent_of(ev: Event, child: Node | None = None) -> Node:
        if ev.parent_id and ev.parent_id in by_span:
            cand = by_span[ev.parent_id]
            if child is None or not creates_cycle(cand, child):
                return cand
        return root

    # pass 2: attach in order
    for ev in run.events:
        d = ev.data
        if ev.seq in span_nodes:
            node = span_nodes[ev.seq]
            p = parent_of(ev, node)
            parent_of_node[id(node)] = p
            p.children.append(node)
            continue
        if ev.type == "span_end":
            node = by_span.get(ev.span_id or "")
            if node is not None:
                dur = d.get("duration_ms")
                node.duration_ms = float(dur) if isinstance(dur, (int, float)) else round(
                    _offset(run, ev) - node.offset_ms, 3)
                node.ok = bool(d.get("ok", True))
                if d.get("error"):
                    node.detail["error"] = d.get("error")
            continue
        if ev.type == "tool_result":
            cid = d.get("call_id")
            node = by_call.get(str(cid)) if cid is not None else None
            if node is not None:
                node.duration_ms = float(d.get("latency_ms", 0.0) or 0.0)
                node.ok = bool(d.get("ok", True))
                node.detail["output"] = d.get("output")
                if d.get("error"):
                    node.detail["error"] = d.get("error")
            continue
        if ev.type in ("run_start",):
            continue
        if ev.type == "run_end":
            root.children.append(Node("end", f"run_end {d.get('status')}", ev.seq, _offset(run, ev),
                                      ok=d.get("status") == "success",
                                      detail={"outcome": d.get("outcome"), "summary": d.get("summary")}))
            continue
        # leaves
        if ev.type == "decision":
            label = str(d.get("thought", ""))
            if d.get("chosen"):
                label += f" -> {d.get('chosen')}"
            leaf = Node("decision", label, ev.seq, _offset(run, ev), detail=dict(d))
        elif ev.type == "state_change":
            leaf = Node("state", f"{d.get('key')}: {short(d.get('before'), 30)} -> {short(d.get('after'), 30)}",
                        ev.seq, _offset(run, ev), detail=dict(d))
        elif ev.type == "observation":
            leaf = Node("observation", f"{d.get('source')}: {short(d.get('content'), 50)}", ev.seq,
                        _offset(run, ev), detail=dict(d))
        elif ev.type == "error":
            leaf = Node("error", f"{d.get('kind')}: {d.get('message')}", ev.seq, _offset(run, ev), ok=False,
                        detail={k: v for k, v in d.items() if k != "traceback"})
        else:
            leaf = Node("event", ev.type, ev.seq, _offset(run, ev), detail=dict(d))
        # an error emitted with a tool's span_id belongs inside that tool
        target = by_span.get(ev.span_id or "") if ev.type == "error" else None
        (target or parent_of(ev)).children.append(leaf)

    def sort(n: Node) -> None:
        n.children.sort(key=lambda c: c.seq)
        for c in n.children:
            sort(c)

    sort(root)
    return root


UNICODE = {"tee": "├─ ", "last": "└─ ", "pipe": "│  ", "blank": "   ", "ok": "✓", "err": "✗", "arrow": "→"}
ASCII = {"tee": "|- ", "last": "`- ", "pipe": "|  ", "blank": "   ", "ok": "ok", "err": "ERR", "arrow": "->"}

KIND_TAG = {
    "span": "span", "tool": "tool", "llm": "llm", "decision": "decide", "state": "state",
    "observation": "observe", "error": "ERROR", "end": "end", "event": "event",
}


def _fmt_ms(ms: float | None) -> str:
    if ms is None:
        return ""
    if ms >= 1000:
        return f"{ms / 1000:.2f}s"
    return f"{ms:.1f}ms"


def render_timeline(
    run: Run,
    *,
    charset: str = "unicode",
    show_outputs: bool = True,
    max_depth: int | None = None,
    color: bool = False,
    width: int = 60,
) -> str:
    """Render the run as an indented tree with offsets and durations."""
    g = UNICODE if charset == "unicode" else ASCII
    root = build_tree(run)

    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    status = root.detail["status"]
    head = (f"run {run.run_id}  {run.goal!r}  agent={run.agent}  "
            f"[{paint(status, '32' if status == 'success' else '31')}]  {_fmt_ms(run.duration_ms)}")
    lines = [head]
    if run.truncated:
        lines.append(paint("(trace is truncated: no run_end — the agent may have crashed)", "31"))

    def line_for(n: Node) -> str:
        tag = KIND_TAG.get(n.kind, n.kind)
        parts = [f"+{_fmt_ms(n.offset_ms):>8}", f"{tag:<7}", n.label]
        if n.ok is not None and n.kind in ("tool", "span", "llm", "end"):
            parts.append(paint(g["ok"], "32") if n.ok else paint(g["err"], "31"))
        if n.duration_ms is not None and n.kind in ("tool", "span", "llm"):
            parts.append(f"({_fmt_ms(n.duration_ms)})")
        if show_outputs:
            if n.kind == "tool":
                if n.detail.get("error"):
                    parts.append(f"{g['arrow']} {paint(str(n.detail['error']), '31')}")
                elif "output" in n.detail:
                    parts.append(f"{g['arrow']} {short(n.detail.get('output'), width)}")
            elif n.kind == "llm":
                parts.append(f"{g['arrow']} {short(n.detail.get('response'), width)}"
                             f" [{n.detail.get('tokens_in')}/{n.detail.get('tokens_out')} tok]")
            elif n.kind == "end":
                if n.detail.get("outcome") is not None:
                    parts.append(f"outcome={short(n.detail.get('outcome'), width)}")
                if n.detail.get("summary"):
                    parts.append(f"({n.detail['summary']})")
        text = "  ".join(p for p in parts if p)
        if n.kind == "error":
            text = paint(text, "31")
        return text

    def rec(node: Node, prefix: str, depth: int) -> None:
        kids = node.children
        for i, child in enumerate(kids):
            last = i == len(kids) - 1
            lines.append(prefix + (g["last"] if last else g["tee"]) + line_for(child))
            if child.children:
                if max_depth is not None and depth + 1 >= max_depth:
                    lines.append(prefix + (g["blank"] if last else g["pipe"]) + g["last"]
                                 + f"... {sum(1 for _ in child.walk()) - 1} nested")
                else:
                    rec(child, prefix + (g["blank"] if last else g["pipe"]), depth + 1)

    rec(root, "", 0)
    return "\n".join(lines)
