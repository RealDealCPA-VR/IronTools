"""Human-readable renderers."""

from __future__ import annotations

from typing import Any

from .model import Element, UITree
from .roles import GROUPING_ROLES, is_interactive

_STATE_FLAGS = ("checked", "selected", "expanded", "pressed", "focused", "required", "readonly", "invalid", "modal", "multiline", "protected")


def describe(el: Element) -> str:
    out = el.role
    if el.name:
        out += f' "{el.name}"'
    if el.automation_id:
        out += f" #{el.automation_id}"
    if el.value not in (None, ""):
        out += f" = {el.value!r}"
    flags = []
    if not el.enabled:
        flags.append("disabled")
    if el.states.get("offscreen"):
        flags.append("offscreen")
    for k in _STATE_FLAGS:
        v = el.states.get(k)
        if v is True:
            flags.append(k)
        elif v not in (None, False):
            flags.append(f"{k}={v}")
    if "level" in el.states:
        flags.append(f"level={el.states['level']}")
    if flags:
        out += " [" + ", ".join(flags) + "]"
    if el.bounds is not None:
        b = el.bounds
        out += f" @({b.x:g},{b.y:g} {b.width:g}x{b.height:g})"
    return out


def _keep(el: Element) -> bool:
    return is_interactive(el.role) or el.role in GROUPING_ROLES or el.role in ("heading", "dialog", "tablist", "list", "listbox", "table")


def render_tree(tree: UITree, max_depth: int | None = None, interactive_only: bool = False, show_paths: bool = False) -> str:
    lines: list[str] = []

    def visit(el: Element, depth: int, path: tuple[int, ...]) -> None:
        shown = not interactive_only or _keep(el) or depth == 0
        if shown:
            prefix = ("/" + "/".join(map(str, path)) + "  ") if show_paths else ""
            lines.append(prefix + "  " * depth + describe(el))
        if max_depth is not None and depth >= max_depth:
            if shown and el.children:
                rem = sum(1 for x in el.iter() if x is not el and (not interactive_only or _keep(x)))
                if rem:
                    lines.append("  " * (depth + 1) + f"… {rem} more")
            return
        for i, c in enumerate(el.children):
            visit(c, depth + 1 if shown else depth, path + (i,))

    visit(tree.root, 0, ())
    return "\n".join(lines)


def tree_stats(tree: UITree) -> dict[str, Any]:
    roles: dict[str, int] = {}
    for el in tree.iter():
        roles[el.role] = roles.get(el.role, 0) + 1
    return {"elements": sum(roles.values()), "interactive": sum(v for k, v in roles.items() if is_interactive(k)),
            "roles": dict(sorted(roles.items(), key=lambda kv: (-kv[1], kv[0])))}
