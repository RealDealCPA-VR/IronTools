"""Generic JSON tree import.

Any nested JSON whose nodes look like UI elements can be imported. For each node the first
key found in each alias list below is used, so dumps from most tools import without a
custom adapter:

========== =====================================================================================
field      aliases (first match wins)
========== =====================================================================================
role       role, type, controlType, control_type, ControlType, kind, tag, className (last resort)
name       name, label, title, text, accessibleName, Name, contentDescription
id         automation_id, automationId, AutomationId, testId, test_id, data-testid, resource_id,
           resource-id, identifier, id
class      class_name, className, ClassName, class
value      value, Value, currentValue
bounds     bounds, rect, frame, boundingBox, bbox, BoundingRectangle ([x,y,w,h], {x,y,width,height},
           {left,top,right,bottom} or "x,y,w,h")
states     states (object or list of names), state; plus booleans enabled/isEnabled/disabled,
           focused, checked, selected, expanded, visible/hidden/offscreen, required, readonly
actions    actions, Actions, patterns
children   children, Children, items, nodes, elements, subviews
========== =====================================================================================

The document may be a node, ``{"root": node}``, ``{"tree": node}``, ``{"window": node}`` or a list
of nodes (wrapped in an ``application`` element). Flat lists of nodes with ``parent`` indices
(``{"nodes": [{"i": 0, "parent": -1, ...}]}``) are rebuilt into a tree first.
"""

from __future__ import annotations

from typing import Any, Callable

from ..model import Bounds, Element, UITree, norm_space
from ..roles import default_actions, normalize_role

ROLE_KEYS = ("role", "type", "controlType", "control_type", "ControlType", "kind", "tag")
NAME_KEYS = ("name", "label", "title", "text", "accessibleName", "Name", "contentDescription")
ID_KEYS = ("automation_id", "automationId", "AutomationId", "testId", "test_id", "data-testid", "resource_id",
           "resource-id", "identifier", "id")
CLASS_KEYS = ("class_name", "className", "ClassName", "class")
VALUE_KEYS = ("value", "Value", "currentValue")
BOUNDS_KEYS = ("bounds", "rect", "frame", "boundingBox", "bbox", "BoundingRectangle")
ACTION_KEYS = ("actions", "Actions", "patterns")
CHILD_KEYS = ("children", "Children", "items", "nodes", "elements", "subviews")
DESC_KEYS = ("description", "help", "helpText", "HelpText", "tooltip")

_STATE_ALIASES = {
    "enabled": "enabled", "isenabled": "enabled", "sensitive": "enabled", "focused": "focused", "hasfocus": "focused",
    "haskeyboardfocus": "focused", "focusable": "focusable", "checked": "checked", "ischecked": "checked",
    "selected": "selected", "isselected": "selected", "expanded": "expanded", "isexpanded": "expanded",
    "pressed": "pressed", "offscreen": "offscreen", "isoffscreen": "offscreen", "required": "required",
    "readonly": "readonly", "read only": "readonly", "isreadonly": "readonly", "invalid": "invalid", "modal": "modal",
    "multiline": "multiline", "multi line": "multiline", "multiselectable": "multiselectable", "editable": "editable",
    "protected": "protected", "ispassword": "protected",
}

_STATE_EXTRA = frozenset({"disabled", "visible", "isvisible", "displayed", "hidden"})

_ACTION_ALIASES = {
    "click": "click", "press": "click", "invoke": "click", "activate": "click", "tap": "click", "axpress": "click",
    "toggle": "toggle", "check": "toggle", "select": "select", "focus": "focus", "set_text": "set_text",
    "settext": "set_text", "type": "set_text", "set_value": "set_value", "setvalue": "set_value", "expand": "expand",
    "collapse": "collapse", "scroll": "scroll", "value": "set_text", "rangevalue": "set_value",
    "selectionitem": "select", "expandcollapse": "expand", "longclick": "click", "long_click": "click",
}


def first(d: dict[str, Any], keys: tuple[str, ...], default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return default


def normalize_action(name: str) -> str | None:
    key = str(name).strip()
    key = key.replace("PatternIdentifiers.Pattern", "").replace("Pattern", "")
    return _ACTION_ALIASES.get(key.lower().replace(" ", "_"), _ACTION_ALIASES.get(key.lower().replace(" ", "")))


def states_from(d: dict[str, Any]) -> dict[str, Any]:
    st: dict[str, Any] = {}
    raw = d.get("states", d.get("state"))
    if isinstance(raw, dict):
        for k, v in raw.items():
            st[_STATE_ALIASES.get(str(k).lower(), str(k))] = v
    elif isinstance(raw, (list, tuple)):
        for k in raw:
            st[_STATE_ALIASES.get(str(k).lower(), str(k))] = True
    for k, v in d.items():
        lk = k.lower()
        if isinstance(v, bool) and lk in _STATE_ALIASES:
            st[_STATE_ALIASES[lk]] = v
        elif lk == "disabled" and isinstance(v, bool):
            st["enabled"] = not v
        elif lk in ("visible", "isvisible", "displayed") and isinstance(v, bool):
            st["offscreen"] = not v
        elif lk == "hidden" and isinstance(v, bool):
            st["offscreen"] = v
    return st


def rebuild_flat(nodes: list[dict[str, Any]], child_key: str = "children") -> dict[str, Any] | None:
    """Turn ``[{i, parent, ...}]`` into a nested tree (handles any node order and guards against cycles)."""
    ordered: list[tuple[Any, dict[str, Any]]] = []
    by_index: dict[Any, dict[str, Any]] = {}
    for pos, n in enumerate(nodes):
        if not isinstance(n, dict):
            continue
        node = dict(n)
        node[child_key] = []
        idx = node.get("i", pos)
        if idx not in by_index:
            by_index[idx] = node
            ordered.append((idx, node))
    parent_of: dict[Any, Any] = {}
    root = None
    for idx, node in ordered:
        parent = node.get("parent", -1)
        if parent in (-1, None) or parent not in by_index or parent == idx:
            if root is None:
                root = node
            continue
        cur = parent
        cycle = False
        while cur in parent_of:
            cur = parent_of[cur]
            if cur == idx:
                cycle = True
                break
        if cycle:
            if root is None:
                root = node
            continue
        parent_of[idx] = parent
        by_index[parent][child_key].append(node)
    return root


def generic_element(d: dict[str, Any], platform: str = "generic") -> Element:
    raw_role = first(d, ROLE_KEYS)
    if raw_role is None and first(d, CLASS_KEYS):
        raw_role = str(first(d, CLASS_KEYS)).rsplit(".", 1)[-1]
    role = normalize_role(raw_role, platform) if raw_role is not None else "unknown"
    st = states_from(d)
    actions: list[str] = []
    for a in first(d, ACTION_KEYS, []) or []:
        na = normalize_action(a)
        if na and na not in actions:
            actions.append(na)
    if not actions:
        actions = default_actions(role, st)
    ident = first(d, ID_KEYS, "")
    value = first(d, VALUE_KEYS)
    children_raw = first(d, CHILD_KEYS, []) or []
    known = set(ROLE_KEYS + NAME_KEYS + ID_KEYS + CLASS_KEYS + VALUE_KEYS + BOUNDS_KEYS + ACTION_KEYS + CHILD_KEYS + DESC_KEYS)
    attrs = {k: v for k, v in d.items() if k not in known and k not in ("states", "state", "i", "parent")
             and isinstance(v, (str, int, float, bool)) and k.lower() not in _STATE_ALIASES and k.lower() not in _STATE_EXTRA}
    if isinstance(d.get("attrs"), dict):
        attrs.update(d["attrs"])
    return Element(
        role=role,
        name=norm_space(str(first(d, NAME_KEYS, ""))),
        automation_id=str(ident),
        class_name=str(first(d, CLASS_KEYS, "")),
        value=None if value is None else str(value),
        bounds=Bounds.parse(first(d, BOUNDS_KEYS)),
        states=st,
        actions=actions,
        children=[generic_element(c, platform) for c in children_raw if isinstance(c, dict)],
        source_role="" if raw_role is None else str(raw_role),
        attrs=attrs,
        description=norm_space(str(first(d, DESC_KEYS, ""))),
    )


def unwrap(doc: Any) -> tuple[Any, str]:
    """Find the root node in a document and the platform hint."""
    platform = ""
    if isinstance(doc, dict):
        platform = str(doc.get("platform") or "")
        if isinstance(doc.get("nodes"), list) and doc["nodes"] and isinstance(doc["nodes"][0], dict) and "parent" in doc["nodes"][0]:
            return rebuild_flat(doc["nodes"], "children"), platform
        for k in ("root", "tree", "window", "ui", "hierarchy"):
            if isinstance(doc.get(k), dict):
                return doc[k], platform
            if isinstance(doc.get(k), list):
                return {"role": "application", "children": doc[k]}, platform
    if isinstance(doc, list):
        return {"role": "application", "children": doc}, platform
    return doc, platform


def json_to_tree(doc: Any, source: str = "", platform: str | None = None,
                 element_fn: Callable[[dict[str, Any], str], Element] | None = None) -> UITree:
    node, hint = unwrap(doc)
    if not isinstance(node, dict):
        raise ValueError("JSON document does not contain a UI node object")
    plat = platform or hint or "generic"
    root = (element_fn or generic_element)(node, plat)
    title = ""
    if isinstance(doc, dict):
        title = str(doc.get("title") or "")
    return UITree(root=root, platform=plat or "generic", source=source, title=title or root.name,
                  meta={k: v for k, v in (doc.items() if isinstance(doc, dict) else []) if k in ("captured", "query", "app", "truncated")})
