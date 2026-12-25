"""Linux AT-SPI: live capture through the optional ``pyatspi`` module and a parser for the JSON dump.

Dump format (one node)::

    {"role": "push button", "name": "Save", "description": "", "states": ["enabled", "sensitive", "showing"],
     "actions": ["click"], "extents": [x, y, w, h], "attributes": {"id": "save"}, "text": "...",
     "value": {"current": 3, "min": 0, "max": 10}, "children": [...]}
"""

from __future__ import annotations

import sys
from typing import Any

from ..model import Bounds, Element, UITree, norm_space
from ..roles import default_actions, normalize_role
from .uia import CaptureError

_ACTIONS = {"click": "click", "press": "click", "activate": "click", "jump": "click", "toggle": "toggle",
            "expand or contract": "expand", "expand": "expand", "collapse": "collapse", "select": "select", "open": "expand"}


def capture_atspi(app: str, max_depth: int = 25, max_nodes: int = 4000) -> UITree:  # pragma: no cover - needs a Linux desktop
    if not sys.platform.startswith("linux"):
        raise CaptureError("AT-SPI capture is only available on Linux")
    if not app:
        raise CaptureError("give an application name (--app)")
    try:
        import pyatspi  # type: ignore[import-not-found]
    except ImportError as exc:
        raise CaptureError("pyatspi is not installed (apt install python3-pyatspi)") from exc
    desktop = pyatspi.Registry.getDesktop(0)
    target = None
    for i in range(desktop.childCount):
        a = desktop.getChildAtIndex(i)
        if a is not None and app.lower() in (a.name or "").lower():
            target = a
            break
    if target is None:
        raise CaptureError(f"no accessible application named {app!r}")
    count = 0

    def dump(acc: Any, depth: int) -> dict[str, Any] | None:
        nonlocal count
        if acc is None or count >= max_nodes:
            return None
        count += 1
        node: dict[str, Any] = {"role": acc.getRoleName(), "name": acc.name or "", "description": acc.description or ""}
        try:
            node["states"] = [pyatspi.stateToString(s) for s in acc.getState().getStates()]
        except Exception:
            node["states"] = []
        try:
            act = acc.queryAction()
            node["actions"] = [act.getName(i) for i in range(act.nActions)]
        except Exception:
            node["actions"] = []
        try:
            ext = acc.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
            node["extents"] = [ext.x, ext.y, ext.width, ext.height]
        except Exception:
            pass
        try:
            node["attributes"] = dict(a.split(":", 1) for a in acc.getAttributes() if ":" in a)
        except Exception:
            pass
        try:
            t = acc.queryText()
            node["text"] = t.getText(0, -1)
        except Exception:
            pass
        try:
            v = acc.queryValue()
            node["value"] = {"current": v.currentValue, "min": v.minimumValue, "max": v.maximumValue}
        except Exception:
            pass
        kids = []
        if depth < max_depth:
            for i in range(acc.childCount):
                k = dump(acc.getChildAtIndex(i), depth + 1)
                if k:
                    kids.append(k)
        node["children"] = kids
        return node

    doc = {"platform": "linux-atspi", "app": app, "root": dump(target, 0), "truncated": count >= max_nodes}
    return parse_atspi(doc, source=f"atspi:{app}")


def atspi_element(d: dict[str, Any], platform: str = "atspi") -> Element:
    raw = str(d.get("role") or "unknown")
    states_raw = {str(s).lower().replace("_", " ") for s in d.get("states") or []}
    role = normalize_role(raw, "atspi")
    if role == "textbox" and raw.lower() == "text" and "editable" not in states_raw:
        role = "text"
    st: dict[str, Any] = {
        "enabled": bool({"enabled", "sensitive"} & states_raw) or not states_raw,
        "focused": "focused" in states_raw,
        "focusable": "focusable" in states_raw,
        "offscreen": bool(states_raw) and "showing" not in states_raw and "visible" not in states_raw,
    }
    if raw.lower() == "toggle button":
        st["pressed"] = "pressed" in states_raw or "checked" in states_raw
    elif role in ("checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio") or "checkable" in states_raw:
        st["checked"] = "mixed" if "indeterminate" in states_raw else ("checked" in states_raw)
    if "selectable" in states_raw or "selected" in states_raw:
        st["selected"] = "selected" in states_raw
    if "expandable" in states_raw:
        st["expanded"] = "expanded" in states_raw
    for flag, key in (("multi line", "multiline"), ("required", "required"), ("invalid entry", "invalid"),
                      ("modal", "modal"), ("read only", "readonly"), ("multiselectable", "multiselectable")):
        if flag in states_raw:
            st[key] = True
    if raw.lower() == "password text":
        st["protected"] = True
    actions: list[str] = []
    for a in d.get("actions") or []:
        na = _ACTIONS.get(str(a).lower())
        if na == "click" and role in ("checkbox", "switch") or na == "click" and raw.lower() == "toggle button":
            na = "toggle"
        if na == "click" and role in ("radio", "tab", "option", "listitem"):
            na = "select"
        if na == "click" and role == "combobox":
            na = "expand"  # pressing a combo box opens its popup
        if na and na not in actions:
            actions.append(na)
        if na == "expand" and "collapse" not in actions:
            actions.append("collapse")
    if role in ("textbox", "searchbox") and "editable" in states_raw:
        actions = ["focus", "set_text"] + [a for a in actions if a not in ("focus", "set_text")]
    if not d.get("actions") and not actions:
        actions = default_actions(role, st)
    attrs_raw = d.get("attributes") if isinstance(d.get("attributes"), dict) else {}
    value: Any = None
    val = d.get("value")
    attrs: dict[str, Any] = {}
    if isinstance(val, dict):
        value = val.get("current")
        attrs.update({"min": val.get("min"), "max": val.get("max")})
    elif val is not None:
        value = val
    if value is None and role in ("textbox", "searchbox", "combobox") and d.get("text") is not None:
        value = d["text"]
    name = d.get("name") or ""
    if not name and role == "text" and d.get("text"):
        name = d["text"]
    ident = attrs_raw.get("id") or attrs_raw.get("accessible-id") or attrs_raw.get("automation-id") or d.get("accessible_id") or ""
    for k, v in attrs_raw.items():
        if k not in ("id", "accessible-id", "automation-id"):
            attrs[k] = v
    return Element(
        role=role, name=norm_space(str(name)), automation_id=str(ident), class_name=str(attrs_raw.get("class", attrs_raw.get("toolkit", ""))),
        value=None if value is None else str(value), bounds=Bounds.parse(d.get("extents") or d.get("bounds")), states=st,
        actions=actions, children=[atspi_element(c) for c in d.get("children") or [] if isinstance(c, dict)],
        source_role=raw, attrs=attrs, description=norm_space(str(d.get("description") or "")),
    )


def parse_atspi(doc: dict[str, Any], source: str = "") -> UITree:
    if not isinstance(doc, dict):
        raise ValueError("AT-SPI dump must be a JSON object")
    root_raw = doc["root"] if "root" in doc else doc
    if not isinstance(root_raw, dict):
        raise ValueError("AT-SPI dump has no root element")
    root = atspi_element(root_raw)
    meta = {k: doc[k] for k in ("app", "truncated", "captured") if k in doc}
    return UITree(root=root, platform="linux-atspi", source=source, title=root.name, meta=meta)


def looks_like_atspi(doc: Any) -> bool:
    return isinstance(doc, dict) and str(doc.get("platform", "")).lower() in ("linux-atspi", "atspi", "at-spi", "linux")
