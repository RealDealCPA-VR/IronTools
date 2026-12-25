from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
import time
import uuid

import pytest

from gui_mapper.adapters.atspi import capture_atspi, parse_atspi
from gui_mapper.adapters.jsontree import json_to_tree, normalize_action, rebuild_flat, states_from
from gui_mapper.adapters.macos import capture_ax, parse_ax
from gui_mapper.adapters.uia import UIA_SCRIPT, CaptureError, build_command, capture_uia, parse_uia
from gui_mapper.loader import detect_format, load_tree, tree_from_doc


def by_name(tree):
    return {e.name: e for e in tree.iter() if e.name}


# ----------------------------------------------------------------------------- UIA


def test_uia_flat_capture_sample(load_example):
    t = load_example("desktop/notepad-uia.json")
    assert t.platform == "windows-uia" and t.title == "notes.txt - Notepad"
    assert t.meta["query"]["title"] == "Notepad"
    n = by_name(t)
    editor = n["Text Editor"]
    assert editor.role == "textbox" and editor.states["multiline"] and editor.states["focused"]
    assert editor.source_role == "ControlType.Document" and editor.automation_id == "15"
    assert editor.value.startswith("Buy milk") and "set_text" in editor.actions
    assert n["File"].role == "menuitem" and n["File"].states["expanded"] is False and n["File"].attrs["access_key"] == "Alt+f"
    dialog = next(e for e in t.iter() if e.role == "dialog")
    assert dialog.name == "Notepad" and dialog.states["modal"] is True and dialog.class_name == "#32770"
    assert [c.name for c in dialog.children if c.role == "button"] == ["Save", "Don't Save", "Cancel"]
    assert n["Close"].bounds.width == 46 and n["Close"].actions == ["click"]
    sb = next(e for e in t.iter() if e.role == "scrollbar")
    assert sb.value == "0" and sb.attrs["max"] == 100 and sb.actions == ["set_value"]
    titlebar = next(e for e in t.iter() if e.role == "titlebar")
    assert "set_text" not in titlebar.actions  # read-only value pattern


def test_uia_nested_sample(load_example):
    t = load_example("desktop/calculator-uia.json")
    n = by_name(t)
    assert n["Clear all memory"].states["enabled"] is False
    assert n["Number pad"].role == "group" and len(n["Number pad"].children) == 10
    combo = n["Angle unit"]
    assert combo.role == "combobox" and combo.states["offscreen"] and combo.states["expanded"] is False
    assert [c.states.get("selected") for c in combo.children] == [True, False, False]
    assert combo.actions == ["expand", "collapse"]


def test_uia_toggle_states():
    doc = {"platform": "windows-uia", "root": {"ControlType": "ControlType.Window", "Name": "W", "Children": [
        {"ControlType": "ControlType.CheckBox", "Name": "c", "ToggleState": "On", "Patterns": ["Toggle"]},
        {"ControlType": "ControlType.CheckBox", "Name": "m", "ToggleState": "Indeterminate", "Patterns": ["TogglePatternIdentifiers.Pattern"]},
        {"ControlType": "ControlType.Button", "Name": "b", "ToggleState": "Off", "Patterns": ["Toggle", "Invoke"]},
        {"ControlType": "ControlType.Edit", "Name": "pw", "IsPassword": True, "Patterns": ["Value"], "IsReadOnly": False},
        {"ControlType": "ControlType.Slider", "Name": "vol", "Patterns": ["RangeValue"], "RangeValue": {"Value": 5, "Minimum": 0, "Maximum": 10}},
    ]}}
    n = by_name(parse_uia(doc))
    assert n["c"].states["checked"] is True and n["c"].actions == ["toggle"]
    assert n["m"].states["checked"] == "mixed"
    assert n["b"].states["pressed"] is False and n["b"].actions == ["toggle", "click"]
    assert n["pw"].states["protected"] is True and n["pw"].actions == ["set_text"]
    assert n["vol"].value == "5" and n["vol"].attrs["min"] == 0


def test_uia_build_command_encodes_script_and_quotes_args():
    argv = build_command(title="It's mine", process="notepad", max_depth=3, max_nodes=10, exe="powershell")
    assert argv[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand"]
    decoded = base64.b64decode(argv[4]).decode("utf-16-le")
    assert UIA_SCRIPT.strip() in decoded
    assert "-Title 'It''s mine' -Process 'notepad' -MaxDepth 3 -MaxNodes 10" in decoded
    assert "process not found" in UIA_SCRIPT and "OrdinalIgnoreCase" in UIA_SCRIPT


def test_adapter_edge_cases_and_malformed_roots():
    # UIA IsEnabled=null defaults to enabled
    t_uia = parse_uia({"platform": "windows-uia", "root": {"ControlType": "ControlType.Button", "Name": "OK", "IsEnabled": None}})
    assert t_uia.root.enabled is True
    # AX boolean AXValue=True on checkbox and toggle; invalid dict coords ignored
    t_ax = parse_ax({"platform": "macos-ax", "root": {"AXRole": "AXWindow", "AXTitle": "W", "AXChildren": [
        {"AXRole": "AXCheckBox", "AXTitle": "CB", "AXValue": True, "AXPosition": {"x": "bad", "y": 1}, "AXSize": [10, 10]},
        {"AXRole": "AXCheckBox", "AXSubrole": "AXToggle", "AXTitle": "TG", "AXValue": True},
    ]}})
    assert t_ax.root.children[0].states["checked"] is True and t_ax.root.children[0].bounds is None
    assert t_ax.root.children[1].states["pressed"] is True
    # AT-SPI toggle button does not emit spurious checked state; editable textbox deduplicates actions
    t_at = parse_atspi({"platform": "linux-atspi", "root": {"role": "frame", "name": "F", "children": [
        {"role": "toggle button", "name": "Pin", "states": ["enabled", "showing", "checkable"], "actions": ["click"]},
        {"role": "text", "name": "Ed", "states": ["enabled", "showing", "editable"], "actions": ["focus"], "attributes": "bad"},
    ]}})
    assert "pressed" in t_at.root.children[0].states and "checked" not in t_at.root.children[0].states
    assert t_at.root.children[1].actions == ["focus", "set_text"]
    # Explicit null roots and non-dict inputs raise ValueError
    for fn in (parse_uia, parse_ax, parse_atspi):
        with pytest.raises(ValueError):
            fn({"root": None})
        with pytest.raises(ValueError):
            fn([])  # type: ignore[arg-type]
    # Generic JSON protected alias & tree_from_doc html format
    g = json_to_tree({"role": "textbox", "name": "PIN", "isPassword": True})
    assert g.root.states["protected"] is True
    assert tree_from_doc("<button>Hi</button>", "html").root.children[0].name == "Hi"
    assert tree_from_doc({"html": "<button>Yo</button>"}, "html").root.children[0].name == "Yo"


def test_capture_argument_and_platform_errors():
    if sys.platform != "win32":
        with pytest.raises(CaptureError):
            capture_uia(title="x")
    else:
        with pytest.raises(CaptureError):
            capture_uia()
    if sys.platform != "darwin":
        with pytest.raises(CaptureError):
            capture_ax("TextEdit")
    if not sys.platform.startswith("linux"):
        with pytest.raises(CaptureError):
            capture_atspi("gedit")


def _tk_available() -> bool:
    try:
        import tkinter  # noqa: F401
    except ImportError:
        return False
    return True


@pytest.mark.skipif(sys.platform != "win32", reason="live UI Automation capture needs Windows")
@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="PowerShell not available")
@pytest.mark.skipif(not _tk_available(), reason="tkinter not available to open a test window")
def test_live_uia_capture_of_own_window():
    title = f"gui-mapper-live-{uuid.uuid4().hex[:8]}"
    code = ("import tkinter as tk; r = tk.Tk(); r.title(%r); tk.Button(r, text='OK').pack(); tk.Entry(r).pack(); "
            "r.after(30000, r.destroy); r.mainloop()") % title
    proc = subprocess.Popen([sys.executable, "-c", code])
    try:
        tree = None
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                tree = capture_uia(title=title, timeout=30)
                break
            except CaptureError as exc:
                if "not found" not in str(exc):
                    raise
                time.sleep(0.5)
        assert tree is not None, "test window never appeared"
        assert tree.root.role == "window" and tree.root.name == title
        assert tree.platform == "windows-uia" and tree.root.bounds is not None and tree.count() >= 2
        assert tree.meta["query"]["title"] == title
        with pytest.raises(CaptureError):
            capture_uia(title=title + "-does-not-exist", timeout=30)
    finally:
        proc.kill()
        proc.wait(timeout=10)


# ----------------------------------------------------------------------------- macOS AX


def test_ax_sample(load_example):
    t = load_example("desktop/textedit-ax.json")
    assert t.platform == "macos-ax" and t.meta["app"] == "TextEdit"
    n = by_name(t)
    assert n["Font family"].role == "combobox" and n["Font family"].value == "Helvetica"
    assert n["Bold"].role == "button" and n["Bold"].states["pressed"] is False and n["Italic"].states["pressed"] is True
    assert n["Bold"].actions == ["toggle"]
    assert [r.states["checked"] for r in n["Alignment"].children] == [True, False, False]
    assert all(r.actions == ["select"] for r in n["Alignment"].children)
    sheet = next(e for e in t.iter() if e.role == "dialog")
    assert sheet.states["modal"] is True and n["Save As:"].role == "text"
    editor = next(e for e in t.iter() if e.automation_id == "First Text View")
    assert editor.role == "textbox" and editor.states["multiline"] and editor.actions[:2] == ["focus", "set_text"]
    close = next(e for e in t.iter() if e.automation_id == "_XCUI:CloseWindow")
    assert close.name == "close button" and close.bounds.x == 207


def test_ax_secure_and_search_fields():
    doc = {"platform": "macos-ax", "root": {"AXRole": "AXWindow", "AXTitle": "Login", "AXChildren": [
        {"AXRole": "AXTextField", "AXSubrole": "AXSecureTextField", "AXDescription": "Password", "AXEnabled": True},
        {"AXRole": "AXTextField", "AXSubrole": "AXSearchField", "AXDescription": "Search"},
        {"AXRole": "AXCheckBox", "AXTitle": "Remember", "AXValue": "1", "AXActions": ["AXPress"]},
    ]}}
    n = by_name(parse_ax(doc))
    assert n["Password"].states["protected"] and n["Search"].role == "searchbox"
    assert n["Remember"].states["checked"] is True and n["Remember"].actions == ["toggle"] and n["Remember"].value is None


# ----------------------------------------------------------------------------- AT-SPI


def test_atspi_sample(load_example):
    t = load_example("desktop/gedit-atspi.json")
    assert t.platform == "linux-atspi"
    n = by_name(t)
    assert n["Open"].automation_id == "open-button" and n["Open"].actions == ["click"]
    newtab = next(e for e in t.iter() if e.automation_id == "new-tab-button")
    assert newtab.name == "" and newtab.description == "New tab"
    assert n["Main Menu"].role == "button" and n["Main Menu"].states["pressed"] is False and n["Main Menu"].actions == ["toggle"]
    view = next(e for e in t.iter() if e.automation_id == "view")
    assert view.role == "textbox" and view.value == "Buy milk\nCall Ada" and view.states["multiline"] and view.states["focused"]
    assert n["notes.txt"].role in ("tab", "text")
    tabs = [e for e in t.iter() if e.role == "tab"]
    assert [x.states["selected"] for x in tabs] == [True, False] and tabs[0].actions == ["select"]
    combo = n["Tab Width: 8"]
    assert combo.states["expanded"] is False and combo.actions == ["expand", "collapse"]
    assert all(item.states["offscreen"] for item in combo.children[0].children)
    assert n["Use Spaces"].states["checked"] is False and n["Use Spaces"].actions == ["toggle"]


def test_atspi_states_and_text_role():
    doc = {"platform": "linux-atspi", "root": {"role": "frame", "name": "F", "states": ["enabled", "showing"], "children": [
        {"role": "text", "name": "", "states": ["enabled", "showing"], "text": "static words"},
        {"role": "password text", "name": "pw", "states": ["enabled", "showing", "editable", "required"]},
        {"role": "check box", "name": "c", "states": ["enabled", "showing", "checkable", "indeterminate"], "actions": ["toggle"]},
        {"role": "slider", "name": "s", "states": ["enabled", "showing"], "value": {"current": 4, "min": 0, "max": 9}},
        {"role": "push button", "name": "hidden", "states": ["enabled"], "actions": ["click"]},
    ]}}
    n = by_name(parse_atspi(doc))
    assert n["static words"].role == "text"
    assert n["pw"].role == "textbox" and n["pw"].states["protected"] and n["pw"].states["required"]
    assert n["c"].states["checked"] == "mixed"
    assert n["s"].value == "4" and n["s"].attrs["max"] == 9
    assert n["hidden"].states["offscreen"] is True


# ----------------------------------------------------------------------------- generic JSON


def test_generic_aliases(load_example):
    t = load_example("desktop/kiosk-generic.json")
    assert t.title == "Kiosk check-in" and t.platform == "generic"
    n = by_name(t)
    assert n["Booking reference"].role == "textbox" and n["Booking reference"].automation_id == "booking-ref"
    assert n["Booking reference"].states["required"] is True and n["Booking reference"].bounds.width == 400
    assert n["Print boarding pass"].role == "switch" and n["Print boarding pass"].states["checked"] is True
    assert n["Help"].states["enabled"] is True and n["Find booking"].actions == ["click"]


def test_generic_variants():
    flat = {"nodes": [{"i": 0, "parent": -1, "role": "window", "name": "W"}, {"i": 1, "parent": 0, "role": "button", "name": "B"},
                      {"i": 2, "parent": 1, "role": "image", "name": "I"}]}
    t = json_to_tree(flat)
    assert t.root.children[0].children[0].name == "I"
    lst = json_to_tree([{"role": "button", "name": "A"}, {"role": "link", "label": "L"}])
    assert lst.root.role == "application" and [c.role for c in lst.root.children] == ["button", "link"]
    t = json_to_tree({"tree": {"controlType": "Edit", "title": "E", "disabled": True, "visible": False, "state": ["focused"],
                               "actions": ["Invoke", "SetValue", "bogus"], "items": [{"kind": "ListItem", "text": "x"}],
                               "attrs": {"extra": 1}, "custom": "kept"}})
    r = t.root
    assert r.role == "textbox" and r.name == "E" and r.states["enabled"] is False and r.states["offscreen"] is True
    assert r.states["focused"] is True and r.actions == ["click", "set_value"] and r.children[0].role == "listitem"
    assert r.attrs == {"custom": "kept", "extra": 1}
    cls_only = json_to_tree({"className": "android.widget.Button", "text": "Go"})
    assert cls_only.root.role == "button"
    with pytest.raises(ValueError):
        json_to_tree("nope")


def test_jsontree_helpers():
    assert normalize_action("InvokePatternIdentifiers.Pattern") == "click"
    assert normalize_action("expand or contract") is None or normalize_action("Expand") == "expand"
    assert states_from({"states": {"IsEnabled": False, "custom": 1}, "hidden": True}) == {"enabled": False, "custom": 1, "offscreen": True}
    assert rebuild_flat([{"parent": -1}, {"parent": 0}], "kids")["kids"][0]["parent"] == 0
    # out-of-order nodes and cycles are handled safely
    rebuilt = rebuild_flat([{"i": 1, "parent": 0, "name": "child"}, {"i": 0, "parent": -1, "name": "root"}])
    assert rebuilt["name"] == "root" and rebuilt["children"][0]["name"] == "child"
    cyclic = rebuild_flat([{"i": 0, "parent": 1, "name": "a"}, {"i": 1, "parent": 0, "name": "b"}])
    assert cyclic is not None and len(cyclic["children"]) == 1


# ----------------------------------------------------------------------------- loader


def test_detect_and_load_all_examples(examples_dir):
    expected = {"notepad-uia.json": "uia", "calculator-uia.json": "uia", "textedit-ax.json": "ax",
                "gedit-atspi.json": "atspi", "kiosk-generic.json": "generic"}
    for name, fmt in expected.items():
        doc = json.loads((examples_dir / "desktop" / name).read_text(encoding="utf-8"))
        assert detect_format(doc) == fmt, name
    for p in sorted(examples_dir.rglob("*.html")) + sorted((examples_dir / "desktop").glob("*.json")):
        t = load_tree(p)
        assert t.count() > 3 and t.source == str(p)


def test_tree_json_roundtrip_through_loader(load_example, tmp_path):
    t = load_example("web/login.html")
    p = t.save(tmp_path / "login.tree.json")
    t2 = load_tree(p)
    assert detect_format(json.loads(p.read_text(encoding="utf-8"))) == "tree"
    assert t2.to_dict() == t.to_dict()
    with pytest.raises(ValueError):
        tree_from_doc({}, "nope")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_tree(bad)
