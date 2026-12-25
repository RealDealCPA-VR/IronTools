from __future__ import annotations

import pytest

from gui_mapper.model import Bounds, Element, UITree
from gui_mapper.roles import CANONICAL_ROLES, canonical_platform, default_actions, normalize_role, role_table


@pytest.mark.parametrize("value,expected", [
    ([1, 2, 3, 4], (1, 2, 3, 4)),
    ("10,20,30,40", (10, 20, 30, 40)),
    ({"x": 1, "y": 2, "width": 3, "height": 4}, (1, 2, 3, 4)),
    ({"x": 1, "y": 2, "w": 3, "h": 4}, (1, 2, 3, 4)),
    ({"left": 10, "top": 20, "right": 40, "bottom": 60}, (10, 20, 30, 40)),
    ({"Left": 10, "Top": 20, "Right": 40, "Bottom": 60}, (10, 20, 30, 40)),
])
def test_bounds_parse(value, expected):
    b = Bounds.parse(value)
    assert (b.x, b.y, b.width, b.height) == expected


@pytest.mark.parametrize("value", [
    None, "", [], [1, 2], "a,b,c,d", {"foo": 1},
    {"right": 40, "bottom": 60}, [float("inf"), 0, 10, 10], {"x": float("nan"), "y": 0, "w": 1, "h": 1},
])
def test_bounds_parse_invalid(value):
    assert Bounds.parse(value) is None


def test_bounds_helpers():
    outer, inner = Bounds(0, 0, 100, 100), Bounds(10, 10, 20, 20)
    assert outer.contains(inner) and not inner.contains(outer)
    assert inner.center == (20, 20) and Bounds(0, 0, 0, 5).empty
    assert Bounds(1.5, 2, 3, 4).to_dict() == {"x": 1.5, "y": 2, "width": 3, "height": 4}


def sample_tree() -> UITree:
    root = Element("window", "Main", children=[
        Element("button", "OK", automation_id="ok", states={"enabled": True}, actions=["click"], bounds=Bounds(1, 2, 3, 4)),
        Element("group", "Opts", children=[Element("checkbox", "Remember", states={"checked": True})]),
    ])
    return UITree(root=root, platform="generic", title="Main")


def test_element_roundtrip_and_traversal():
    t = sample_tree()
    d = t.to_dict()
    assert d["schema"] == "irontools.gui-mapper/tree" and d["root"]["children"][0]["bounds"]["width"] == 3
    t2 = UITree.from_dict(d)
    assert t2.to_dict() == d
    assert [p for p, _ in t.walk()] == [(), (0,), (1,), (1, 0)]
    assert t.element_at((1, 0)).name == "Remember" and t.element_at((5,)) is None
    cb = t.root.find(role="checkbox")
    assert t.path_of(cb) == (1, 0)
    assert [a.role for a in t.ancestors((1, 0))] == ["group", "window"]
    assert t.parents()[id(cb)].name == "Opts"
    assert t.count() == 4 and t.root.text() == "Main OK Opts Remember"
    assert Element("button", "Save", automation_id="s").label() == 'button "Save" #s'
    full = Element("text").to_dict(compact=False)
    assert set(full) >= {"name", "value", "bounds", "states", "actions", "children"}


def test_tree_from_dict_errors():
    with pytest.raises(ValueError):
        UITree.from_dict({"schema": "other", "root": {}})
    with pytest.raises(ValueError):
        UITree.from_dict({"schema": "irontools.gui-mapper/tree"})
    with pytest.raises(ValueError):
        UITree.from_dict([])  # type: ignore[arg-type]


def test_element_from_dict_tolerates_malformed_subfields_and_ancestors_bounds():
    el = Element.from_dict({"role": "group", "states": ["bad"], "actions": "click", "attrs": 123, "children": [None, {"role": "button", "name": "OK"}]})
    assert el.states == {} and el.actions == [] and el.attrs == {} and len(el.children) == 1
    t = UITree(root=el)
    assert t.ancestors((99,)) == [] and t.ancestors((-1,)) == [] and t.ancestors((0, 5)) == []


def test_save(tmp_path):
    tree = sample_tree()
    tree.title = "Main – Café"
    p = tree.save(tmp_path / "x" / "t.json")
    loaded = UITree.from_dict(__import__("json").loads(p.read_text(encoding="utf-8")))
    assert loaded.root.name == "Main" and loaded.title == "Main – Café"


@pytest.mark.parametrize("raw,platform,expected", [
    ("ControlType.Button", "uia", "button"), ("ControlType.Edit", "uia", "textbox"), ("Edit", "uia", "textbox"),
    ("50004", "uia", "textbox"), (50000, "uia", "button"), ("ControlType.TabItem", "uia", "tab"), ("Tab", "uia", "tablist"),
    ("ControlType.Spinner", "uia", "spinbutton"), ("ControlType.Hyperlink", "uia", "link"), ("ControlType.DataItem", "uia", "row"),
    ("UIA_ButtonControlTypeId", "uia", "button"), ("ControlType.Pane", "uia", "pane"), ("ControlType.Window", "uia", "window"),
    ("AXButton", "ax", "button"), ("AXTextField", "ax", "textbox"), ("AXPopUpButton", "ax", "combobox"),
    ("AXStaticText", "ax", "text"), ("AXSheet", "ax", "dialog"), ("AXOutline", "ax", "tree"), ("AXTabGroup", "ax", "tablist"),
    ("push button", "atspi", "button"), ("ROLE_PUSH_BUTTON", "atspi", "button"), ("check box", "atspi", "checkbox"),
    ("page tab", "atspi", "tab"), ("frame", "atspi", "window"), ("label", "atspi", "text"), ("combo_box", "atspi", "combobox"),
    ("table cell", "atspi", "cell"), ("menu item", "atspi", "menuitem"),
    ("button", "aria", "button"), ("img", "aria", "image"), ("presentation", "aria", "none"), ("alertdialog", "aria", "dialog"),
    ("gridcell", "aria", "cell"), ("treegrid", "aria", "tree"), ("meter", "aria", "progressbar"),
    ("ControlType.CheckBox", "generic", "checkbox"), ("AXRadioButton", "generic", "radio"), ("push button", "generic", "button"),
    ("Edit", "generic", "textbox"), ("TextField", "generic", "textbox"), ("android.widget.EditText", "generic", "textbox"),
    ("Switch", "generic", "switch"), ("dropdown", "generic", "combobox"), ("ImageView", "generic", "image"),
    ("text", "generic", "text"), ("", "generic", "unknown"), ("   ", "generic", "unknown"),
    (None, "generic", "unknown"), ("flux-capacitor", "generic", "unknown"),
    ("  AXButton  ", "generic", "button"), (" 50004 ", "generic", "textbox"),
    ("ATSPI_ROLE_PUSH_BUTTON", "atspi", "button"), ("123", "generic", "unknown"),
])
def test_normalize_role(raw, platform, expected):
    assert normalize_role(raw, platform) == expected


def test_ax_subroles():
    assert normalize_role("AXWindow", "ax", "AXDialog") == "dialog"
    assert normalize_role("AXTextField", "ax", "AXSearchField") == "searchbox"
    assert normalize_role("AXCheckBox", "ax", "AXSwitch") == "switch"
    assert normalize_role("AXRadioButton", "ax", "AXTabButton") == "tab"
    assert normalize_role("AXRow", "ax", "AXOutlineRow") == "treeitem"
    assert normalize_role("AXButton", "ax", "AXUnknownSubrole") == "button"


def test_role_helpers():
    assert canonical_platform("windows-uia") == "uia" and canonical_platform("darwin") == "ax" and canonical_platform(None) == "generic"
    assert default_actions("textbox") == ["focus", "set_text"]
    assert "toggle" in default_actions("button", {"pressed": False})
    assert "collapse" in default_actions("combobox", {"expanded": False})
    table = role_table()
    assert set(table) == set(CANONICAL_ROLES)
    assert "edit" in table["textbox"]["uia"] and "axbutton" in table["button"]["ax"] and "push button" in table["button"]["atspi"]
    # every map only targets canonical roles
    for r, per in table.items():
        assert r in CANONICAL_ROLES
