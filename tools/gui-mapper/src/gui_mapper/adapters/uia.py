"""Windows UI Automation: live capture through PowerShell + ``System.Windows.Automation`` and a
parser for the resulting JSON (also usable on dumps captured elsewhere)."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
from typing import Any

from ..model import Bounds, Element, UITree, norm_space
from ..roles import default_actions, normalize_role
from .jsontree import rebuild_flat

#: PowerShell (5.1+) script that dumps one top-level window as a flat node list with parent indices
#: (flat output sidesteps ConvertTo-Json's nesting-depth limit).
UIA_SCRIPT = r"""
param([string]$Title = "", [string]$Process = "", [int]$MaxDepth = 25, [int]$MaxNodes = 4000)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$AE = [System.Windows.Automation.AutomationElement]
$windows = $AE::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
$pids = @()
if ($Process -ne "") {
  if ($Process -match '^\d+$') { $pids = @([int]$Process) }
  else { $pids = @(Get-Process -Name $Process -ErrorAction SilentlyContinue | ForEach-Object { $_.Id }) }
  if ($pids.Count -eq 0) { [Console]::Out.Write('{"error": "process not found"}'); exit 3 }
}
$target = $null
foreach ($w in $windows) {
  try {
    $name = $w.Current.Name; $wpid = $w.Current.ProcessId
    if ($Title -eq "" -and $pids.Count -eq 0) { continue }
    if ($Title -ne "" -and ($null -eq $name -or $name.IndexOf($Title, [System.StringComparison]::OrdinalIgnoreCase) -lt 0)) { continue }
    if ($pids.Count -gt 0 -and ($pids -notcontains $wpid)) { continue }
    $target = $w; break
  } catch { }
}
if ($null -eq $target) { [Console]::Out.Write('{"error": "window not found"}'); exit 3 }
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$nodes = New-Object System.Collections.ArrayList
function Dump-Element($el, [int]$parent, [int]$depth) {
  if ($nodes.Count -ge $MaxNodes) { return }
  try { $c = $el.Current } catch { return }
  $info = [ordered]@{
    i = $nodes.Count; parent = $parent
    ControlType = $c.ControlType.ProgrammaticName; LocalizedControlType = $c.LocalizedControlType
    Name = $c.Name; AutomationId = $c.AutomationId; ClassName = $c.ClassName; FrameworkId = $c.FrameworkId
    ProcessId = $c.ProcessId; IsEnabled = $c.IsEnabled; HasKeyboardFocus = $c.HasKeyboardFocus
    IsKeyboardFocusable = $c.IsKeyboardFocusable; IsOffscreen = $c.IsOffscreen; IsPassword = $c.IsPassword
    HelpText = $c.HelpText; AccessKey = $c.AccessKey; AcceleratorKey = $c.AcceleratorKey
  }
  $r = $c.BoundingRectangle
  if (-not $r.IsEmpty -and -not [double]::IsInfinity($r.X) -and -not [double]::IsNaN($r.X) -and -not [double]::IsInfinity($r.Y) -and -not [double]::IsNaN($r.Y) -and -not [double]::IsInfinity($r.Width) -and -not [double]::IsNaN($r.Width) -and -not [double]::IsInfinity($r.Height) -and -not [double]::IsNaN($r.Height)) {
    $info.BoundingRectangle = @([double]$r.X, [double]$r.Y, [double]$r.Width, [double]$r.Height)
  }
  $pats = @()
  try { foreach ($p in $el.GetSupportedPatterns()) { $pats += ($p.ProgrammaticName -replace 'PatternIdentifiers\.Pattern$', '') } } catch { }
  $info.Patterns = $pats
  try { if ($pats -contains 'Value') { $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current; $info.Value = $vp.Value; $info.IsReadOnly = $vp.IsReadOnly } } catch { }
  try { if ($pats -contains 'Toggle') { $info.ToggleState = $el.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Current.ToggleState.ToString() } } catch { }
  try { if ($pats -contains 'ExpandCollapse') { $info.ExpandCollapseState = $el.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Current.ExpandCollapseState.ToString() } } catch { }
  try { if ($pats -contains 'SelectionItem') { $info.IsSelected = $el.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Current.IsSelected } } catch { }
  try { if ($pats -contains 'RangeValue') { $rv = $el.GetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern).Current; $info.RangeValue = [ordered]@{ Value = $rv.Value; Minimum = $rv.Minimum; Maximum = $rv.Maximum } } } catch { }
  try { if ($pats -contains 'Window') { $info.IsModal = $el.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Current.IsModal } } catch { }
  [void]$nodes.Add($info)
  $me = [int]$info.i
  if ($depth -ge $MaxDepth) { return }
  try { $child = $walker.GetFirstChild($el) } catch { return }
  while ($null -ne $child) {
    Dump-Element $child $me ($depth + 1)
    try { $child = $walker.GetNextSibling($child) } catch { break }
  }
}
Dump-Element $target -1 0
$out = [ordered]@{
  platform = 'windows-uia'; captured = (Get-Date).ToUniversalTime().ToString('o')
  query = [ordered]@{ title = $Title; process = $Process; max_depth = $MaxDepth }
  truncated = ($nodes.Count -ge $MaxNodes); nodes = $nodes
}
[Console]::Out.Write(($out | ConvertTo-Json -Depth 6 -Compress))
"""

_PATTERN_ACTIONS = {
    "Invoke": ["click"], "Toggle": ["toggle"], "ExpandCollapse": ["expand", "collapse"], "SelectionItem": ["select"],
    "RangeValue": ["set_value"], "Scroll": ["scroll"], "Value": ["set_text"],
}


class CaptureError(RuntimeError):
    pass


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def build_command(title: str = "", process: str = "", max_depth: int = 25, max_nodes: int = 4000, exe: str = "powershell") -> list[str]:
    """argv that runs :data:`UIA_SCRIPT` via ``-EncodedCommand`` (no temp files, no execution-policy change)."""
    invocation = f"& {{ {UIA_SCRIPT} }} -Title {_ps_quote(title)} -Process {_ps_quote(process)} -MaxDepth {int(max_depth)} -MaxNodes {int(max_nodes)}"
    encoded = base64.b64encode(invocation.encode("utf-16-le")).decode("ascii")
    return [exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]


def find_powershell() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


def capture_uia(title: str = "", process: str = "", max_depth: int = 25, max_nodes: int = 4000, timeout: float = 60.0) -> UITree:
    """Capture a live window's UIA tree (Windows only). Match by window-title substring and/or process name/PID."""
    if sys.platform != "win32":
        raise CaptureError("UIA capture is only available on Windows")
    if not title and not process:
        raise CaptureError("give a window title and/or a process name or PID")
    exe = find_powershell()
    if not exe:
        raise CaptureError("powershell was not found on PATH")
    try:
        proc = subprocess.run(build_command(title, process, max_depth, max_nodes, exe), capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise CaptureError(f"UIA capture timed out after {timeout}s") from exc
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    try:
        doc = json.loads(out[out.find("{"):]) if "{" in out else {}
    except ValueError as exc:
        raise CaptureError(f"could not parse UIA output: {out[:200]!r} {proc.stderr[:300]!r}") from exc
    if "error" in doc:
        raise CaptureError(str(doc["error"]))
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise CaptureError(err[:500] if err else f"UIA capture exited with status {proc.returncode}")
    if not doc:
        raise CaptureError("UIA capture produced no output")
    return parse_uia(doc, source=f"uia:{title or process}")


def _flag(v: Any) -> bool:
    return v is True or str(v).lower() == "true"


def uia_element(d: dict[str, Any], platform: str = "uia") -> Element:
    raw = str(d.get("ControlType") or d.get("ControlTypeId") or d.get("LocalizedControlType") or "Custom")
    role = normalize_role(raw, "uia")
    cls = str(d.get("ClassName") or "")
    if role == "window" and (_flag(d.get("IsModal")) or cls == "#32770"):
        role = "dialog"
    patterns_raw = [str(p) for p in d.get("Patterns") or []]
    if role == "document" and any(p.startswith("Value") for p in patterns_raw) and not _flag(d.get("IsReadOnly")):
        role = "textbox"  # editable documents (Notepad, WordPad, rich edits) behave like multi-line text boxes
    st: dict[str, Any] = {
        "enabled": _flag(True if d.get("IsEnabled") is None else d.get("IsEnabled")),
        "focused": _flag(d.get("HasKeyboardFocus")),
        "focusable": _flag(d.get("IsKeyboardFocusable")),
        "offscreen": _flag(d.get("IsOffscreen")),
    }
    toggle = d.get("ToggleState")
    if toggle is not None:
        t = str(toggle).lower()
        key = "pressed" if role == "button" else "checked"
        st[key] = True if t in ("on", "1") else "mixed" if t in ("indeterminate", "2") else False
    ec = d.get("ExpandCollapseState")
    if ec is not None and str(ec).lower() not in ("leafnode", "3"):
        st["expanded"] = str(ec).lower() in ("expanded", "partiallyexpanded", "1", "2")
    if d.get("IsSelected") is not None:
        st["selected"] = _flag(d["IsSelected"])
    if _flag(d.get("IsReadOnly")) and role in ("textbox", "combobox", "spinbutton"):
        st["readonly"] = True
    if _flag(d.get("IsPassword")):
        st["protected"] = True
    if role == "textbox" and raw.lower().endswith("document"):
        st["multiline"] = True
    if role == "dialog":
        st["modal"] = _flag(d.get("IsModal"))
    patterns = [str(p).replace("PatternIdentifiers.Pattern", "").replace("Pattern", "") for p in d.get("Patterns") or []]
    actions: list[str] = []
    for p in patterns:
        for a in _PATTERN_ACTIONS.get(p, []):
            if a == "set_text" and (st.get("readonly") or role not in ("textbox", "combobox", "searchbox", "spinbutton")):
                continue
            if a not in actions:
                actions.append(a)
    if role in ("textbox", "searchbox") and "focus" not in actions and st["focusable"]:
        actions.insert(0, "focus")
    if not patterns:
        actions = default_actions(role, st)
    value = d.get("Value")
    rv = d.get("RangeValue")
    attrs: dict[str, Any] = {}
    if isinstance(rv, dict):
        value = rv.get("Value", value)
        attrs.update({"min": rv.get("Minimum"), "max": rv.get("Maximum")})
    for k_src, k_dst in (("FrameworkId", "framework"), ("ProcessId", "pid"), ("AccessKey", "access_key"),
                         ("AcceleratorKey", "accelerator"), ("LocalizedControlType", "localized_role")):
        if d.get(k_src) not in (None, ""):
            attrs[k_dst] = d[k_src]
    if patterns:
        attrs["patterns"] = patterns
    children = d.get("Children") or d.get("children") or []
    return Element(
        role=role, name=norm_space(str(d.get("Name") or "")), automation_id=str(d.get("AutomationId") or ""),
        class_name=cls, value=None if value is None else str(value), bounds=Bounds.parse(d.get("BoundingRectangle")),
        states=st, actions=actions, children=[uia_element(c) for c in children if isinstance(c, dict)],
        source_role=raw, attrs=attrs, description=norm_space(str(d.get("HelpText") or "")),
    )


def parse_uia(doc: dict[str, Any], source: str = "") -> UITree:
    """Parse the capture script's output (flat ``nodes`` with parents) or a nested ``root``/``Children`` dump."""
    if not isinstance(doc, dict):
        raise ValueError("UIA dump must be a JSON object")
    if isinstance(doc.get("nodes"), list):
        root_raw = rebuild_flat(doc["nodes"], "Children")
    elif "root" in doc:
        root_raw = doc["root"]
    else:
        root_raw = doc
    if not isinstance(root_raw, dict):
        raise ValueError("UIA dump has no root element")
    root = uia_element(root_raw)
    meta = {k: doc[k] for k in ("captured", "query", "truncated") if k in doc}
    return UITree(root=root, platform="windows-uia", source=source, title=root.name, meta=meta)


def looks_like_uia(doc: Any) -> bool:
    if not isinstance(doc, dict):
        return False
    if str(doc.get("platform", "")).lower() in ("windows-uia", "uia", "windows"):
        return True
    probe = doc.get("root") or (doc.get("nodes") or [None])[0] or doc
    return isinstance(probe, dict) and ("ControlType" in probe or "AutomationId" in probe)
