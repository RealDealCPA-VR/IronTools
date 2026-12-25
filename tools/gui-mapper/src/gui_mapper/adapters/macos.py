"""macOS Accessibility (AX): live capture with ``osascript`` (JavaScript for Automation through
System Events) and a parser for the AX JSON dump."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from typing import Any

from ..model import Bounds, Element, UITree, norm_space
from ..roles import default_actions, normalize_role
from .uia import CaptureError

#: JXA script: ``osascript -l JavaScript - <app> [maxDepth] [maxNodes]`` prints the front window as JSON.
AX_SCRIPT = r"""
function run(argv) {
  var appName = argv[0];
  var maxDepth = parseInt(argv[1] || "25", 10);
  var maxNodes = parseInt(argv[2] || "3000", 10);
  var se = Application("System Events");
  var proc = se.processes.byName(appName);
  var win = proc.windows[0];
  var count = 0;
  function attr(el, n) { try { return el.attributes.byName(n).value(); } catch (e) { return null; } }
  function dump(el, depth) {
    if (count >= maxNodes) { return null; }
    count++;
    var node = {
      AXRole: attr(el, "AXRole"), AXSubrole: attr(el, "AXSubrole"), AXRoleDescription: attr(el, "AXRoleDescription"),
      AXTitle: attr(el, "AXTitle"), AXDescription: attr(el, "AXDescription"), AXHelp: attr(el, "AXHelp"),
      AXIdentifier: attr(el, "AXIdentifier"), AXEnabled: attr(el, "AXEnabled"), AXFocused: attr(el, "AXFocused"),
      AXSelected: attr(el, "AXSelected"), AXExpanded: attr(el, "AXExpanded"), AXPosition: attr(el, "AXPosition"),
      AXSize: attr(el, "AXSize"), AXValue: null, AXActions: [], AXChildren: []
    };
    var v = attr(el, "AXValue");
    if (v !== null && typeof v !== "object") { node.AXValue = String(v); }
    try { node.AXActions = el.actions.name(); } catch (e) {}
    if (depth < maxDepth) {
      try {
        var kids = el.uiElements();
        for (var i = 0; i < kids.length; i++) { var k = dump(kids[i], depth + 1); if (k) { node.AXChildren.push(k); } }
      } catch (e) {}
    }
    return node;
  }
  return JSON.stringify({platform: "macos-ax", app: appName, truncated: count >= maxNodes, root: dump(win, 0)});
}
"""

_AX_ACTIONS = {"axpress": "click", "axconfirm": "click", "axpick": "select", "axshowmenu": "expand",
               "axincrement": "set_value", "axdecrement": "set_value", "axraise": "focus", "axcancel": "click"}


def capture_ax(app: str, max_depth: int = 25, max_nodes: int = 3000, timeout: float = 60.0) -> UITree:
    if sys.platform != "darwin":
        raise CaptureError("AX capture is only available on macOS")
    if not app:
        raise CaptureError("give an application name (--app)")
    exe = shutil.which("osascript")
    if not exe:
        raise CaptureError("osascript not found")
    try:
        proc = subprocess.run([exe, "-l", "JavaScript", "-", app, str(max_depth), str(max_nodes)], input=AX_SCRIPT,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise CaptureError(f"AX capture timed out after {timeout}s") from exc
    if proc.returncode != 0:
        raise CaptureError(proc.stderr.strip()[:500] or "osascript failed (is Accessibility access granted?)")
    try:
        doc = json.loads(proc.stdout)
    except ValueError as exc:
        raise CaptureError(f"could not parse AX output: {proc.stdout[:200]!r}") from exc
    return parse_ax(doc, source=f"ax:{app}")


def _pair(v: Any) -> tuple[float, float] | None:
    try:
        if isinstance(v, (list, tuple)) and len(v) == 2:
            x, y = float(v[0]), float(v[1])
            return (x, y) if math.isfinite(x) and math.isfinite(y) else None
        if isinstance(v, dict):
            a, b = (v.get("x", v.get("width")), v.get("y", v.get("height")))
            if a is not None and b is not None:
                x, y = float(a), float(b)
                return (x, y) if math.isfinite(x) and math.isfinite(y) else None
    except (TypeError, ValueError):
        return None
    return None


def ax_element(d: dict[str, Any], platform: str = "ax") -> Element:
    raw = str(d.get("AXRole") or "AXUnknown")
    sub = d.get("AXSubrole")
    role = normalize_role(raw, "ax", sub if isinstance(sub, str) else None)
    st: dict[str, Any] = {}
    if d.get("AXEnabled") is not None:
        st["enabled"] = bool(d["AXEnabled"])
    if d.get("AXFocused") is not None:
        st["focused"] = bool(d["AXFocused"])
    if d.get("AXSelected") is not None:
        st["selected"] = bool(d["AXSelected"])
    if d.get("AXExpanded") is not None:
        st["expanded"] = bool(d["AXExpanded"])
    value = d.get("AXValue")
    if role in ("checkbox", "radio", "switch", "tab") and value is not None:
        v = str(value).strip().lower()
        flag = True if v in ("1", "true") else "mixed" if v == "2" else False
        st["selected" if role == "tab" else "checked"] = flag
        value = None
    if (sub or "") == "AXToggle" and value is not None:
        st["pressed"] = str(value).strip().lower() in ("1", "true")
        value = None
    if role == "text" and value not in (None, "") and not (d.get("AXTitle") or d.get("AXDescription")):
        d = {**d, "AXTitle": str(value)}
        value = None
    if raw == "AXTextArea":
        st["multiline"] = True
    if (sub or "") == "AXSecureTextField" or raw == "AXSecureTextField":
        st["protected"] = True
    if role == "dialog":
        st["modal"] = (sub or "") in ("AXDialog", "AXSystemDialog") or raw == "AXSheet"
    actions: list[str] = []
    for a in d.get("AXActions") or []:
        na = _AX_ACTIONS.get(str(a).lower())
        if na == "click" and (role in ("checkbox", "switch") or (sub or "") == "AXToggle"):
            na = "toggle"
        if na == "click" and role in ("radio", "tab"):
            na = "select"
        if na and na not in actions:
            actions.append(na)
    if role in ("textbox", "searchbox") and d.get("AXEnabled", True):
        actions = ["focus", "set_text"] + [a for a in actions if a not in ("focus", "set_text")]
    if not d.get("AXActions") and not actions:
        actions = default_actions(role, st)
    pos, size = _pair(d.get("AXPosition")), _pair(d.get("AXSize"))
    bounds = Bounds(pos[0], pos[1], size[0], size[1]) if pos and size else None
    title = d.get("AXTitle") or ""
    desc = d.get("AXDescription") or ""
    name = title or desc
    attrs = {k: d[k] for k in ("AXSubrole", "AXRoleDescription") if d.get(k)}
    if d.get("AXActions"):
        attrs["ax_actions"] = list(d["AXActions"])
    return Element(
        role=role, name=norm_space(str(name)), automation_id=str(d.get("AXIdentifier") or ""), class_name="",
        value=None if value in (None, "") else str(value), bounds=bounds, states=st, actions=actions,
        children=[ax_element(c) for c in d.get("AXChildren") or [] if isinstance(c, dict)], source_role=raw,
        attrs=attrs, description=norm_space(str(d.get("AXHelp") or (desc if title and desc != title else ""))),
    )


def parse_ax(doc: dict[str, Any], source: str = "") -> UITree:
    if not isinstance(doc, dict):
        raise ValueError("AX dump must be a JSON object")
    root_raw = doc["root"] if "root" in doc else doc
    if not isinstance(root_raw, dict):
        raise ValueError("AX dump has no root element")
    root = ax_element(root_raw)
    meta = {k: doc[k] for k in ("app", "truncated", "captured") if k in doc}
    return UITree(root=root, platform="macos-ax", source=source, title=root.name, meta=meta)


def looks_like_ax(doc: Any) -> bool:
    if not isinstance(doc, dict):
        return False
    if str(doc.get("platform", "")).lower() in ("macos-ax", "ax", "macos"):
        return True
    probe = doc.get("root") or doc
    return isinstance(probe, dict) and "AXRole" in probe
