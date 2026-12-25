"""For-each loop detection.

A loop is a block of steps that repeats once per element of a list that the run already
had (a run input or an earlier tool output), where the first step of iteration *k*
mentions element *k*. Traces with two or more iterations are detected directly; their
body signatures are then used to fold traces with one or zero iterations of the same
loop, so all traces end up with the same structure before alignment.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator, Union

from .extract import RawStep
from .values import is_trivial


@dataclass
class StepNode:
    step: RawStep

    @property
    def sig(self) -> str:
        return self.step.tool


@dataclass
class LoopNode:
    items: list[Any]
    iterations: list[list[RawStep]]
    body_sig: tuple[str, ...]
    source_tool: str | None = None  # tool whose output was iterated (None = run inputs)
    source_seq: int | None = None

    @property
    def sig(self) -> str:
        return "loop(" + ",".join(self.body_sig) + ")"


Node = Union[StepNode, LoopNode]


@dataclass
class ListSource:
    items: list[Any]
    tool: str | None
    seq: int | None
    order: int  # higher = more recent


def _leaves(value: Any, depth: int = 0) -> Iterator[Any]:
    if isinstance(value, dict):
        if depth < 3:
            for v in value.values():
                yield from _leaves(v, depth + 1)
    elif isinstance(value, list):
        if depth < 3:
            for v in value[:50]:
                yield from _leaves(v, depth + 1)
    else:
        yield value


def element_keys(elem: Any) -> list[Any]:
    """Distinctive scalars identifying a list element."""
    keys: list[Any] = []
    for leaf in ([elem] if not isinstance(elem, (dict, list)) else _leaves(elem)):
        if is_trivial(leaf):
            continue
        if isinstance(leaf, str) and len(leaf) < 2:
            continue
        keys.append(leaf)
    return keys


def mentions(step: RawStep, elem: Any) -> bool:
    keys = element_keys(elem)
    if not keys:
        return False
    for leaf in _leaves(step.args):
        for k in keys:
            if isinstance(k, str):
                if isinstance(leaf, str) and k in leaf:
                    return True
            elif not isinstance(leaf, bool) and leaf == k:
                return True
            elif isinstance(leaf, str) and len(str(k)) >= 2 and str(k) in leaf:
                return True
    return False


def _lists_in(value: Any, depth: int = 0) -> Iterator[list[Any]]:
    if isinstance(value, list):
        yield value
    if depth < 2:
        if isinstance(value, dict):
            for v in value.values():
                yield from _lists_in(v, depth + 1)


def list_sources(steps: list[RawStep], upto: int, inputs: dict[str, Any]) -> list[ListSource]:
    """Lists visible before ``steps[upto]``, most recent first."""
    out: list[ListSource] = []
    for lst in _lists_in(inputs):
        out.append(ListSource(lst, None, None, -1))
    for i, st in enumerate(steps[:upto]):
        for lst in _lists_in(st.output):
            out.append(ListSource(lst, st.tool, st.seq, i))
    out.sort(key=lambda s: -s.order)
    return out


def _verify(steps: list[RawStep], i: int, b: int, items: list[Any]) -> bool:
    n = len(items)
    if i + n * b > len(steps):
        return False
    body = [s.tool for s in steps[i:i + b]]
    for k in range(n):
        block = steps[i + k * b: i + (k + 1) * b]
        if [s.tool for s in block] != body or not mentions(block[0], items[k]):
            return False
    return True


def detect_loops(steps: list[RawStep], inputs: dict[str, Any],
                 known_bodies: dict[tuple[str, ...], str | None] | None = None) -> list[Node]:
    """Group ``steps`` into plain steps and for-each loops.

    ``known_bodies`` maps body signatures learned from other traces to the tool whose
    output they iterate; it enables folding of 1- and 0-iteration loops.
    """
    known = known_bodies or {}
    nodes: list[Node] = []
    i = 0
    while i < len(steps):
        best: tuple[int, int, ListSource] | None = None  # (covered, b, source)
        for src in list_sources(steps, i, inputs):
            items = src.items
            n = len(items)
            if n >= 2 and mentions(steps[i], items[0]):
                for b in range(1, (len(steps) - i) // n + 1):
                    nxt = steps[i + b] if i + b < len(steps) else None
                    if nxt is None:
                        break
                    if nxt.tool == steps[i].tool and mentions(nxt, items[1]) and _verify(steps, i, b, items):
                        if best is None or n * b > best[0]:
                            best = (n * b, b, src)
                        break
            elif n == 1 and known and mentions(steps[i], items[0]):
                for body, src_tool in known.items():
                    b = len(body)
                    if tuple(s.tool for s in steps[i:i + b]) == body and src_tool == src.tool:
                        if best is None or b > best[0]:
                            best = (b, b, src)
        if best is not None:
            covered, b, src = best
            n = len(src.items)
            iterations = [steps[i + k * b: i + (k + 1) * b] for k in range(n)]
            nodes.append(LoopNode(list(src.items), iterations, tuple(s.tool for s in iterations[0]),
                                  src.tool, src.seq))
            i += covered
        else:
            nodes.append(StepNode(steps[i]))
            i += 1
    if known:
        nodes = _fold_empty(nodes, known, inputs)
    return nodes


def _fold_empty(nodes: list[Node], known: dict[tuple[str, ...], str | None],
                inputs: dict[str, Any] | None = None) -> list[Node]:
    """Insert zero-iteration loops after steps (or inputs) that produced an empty list."""
    present = {n.body_sig for n in nodes if isinstance(n, LoopNode)}
    out: list[Node] = []
    if inputs and any(lst == [] for lst in _lists_in(inputs)):
        for body, src_tool in known.items():
            if body not in present and src_tool is None:
                out.append(LoopNode([], [], body, None, None))
                present.add(body)
    for node in nodes:
        out.append(node)
        if not isinstance(node, StepNode):
            continue
        for body, src_tool in known.items():
            if body in present or src_tool != node.step.tool:
                continue
            empty = next((lst for lst in _lists_in(node.step.output) if lst == []), None)
            if empty is not None:
                out.append(LoopNode([], [], body, src_tool, node.step.seq))
                present.add(body)
    return out


def learn_bodies(all_nodes: list[list[Node]]) -> dict[tuple[str, ...], str | None]:
    bodies: dict[tuple[str, ...], str | None] = {}
    for nodes in all_nodes:
        for n in nodes:
            if isinstance(n, LoopNode) and n.body_sig not in bodies:
                bodies[n.body_sig] = n.source_tool
    return bodies
