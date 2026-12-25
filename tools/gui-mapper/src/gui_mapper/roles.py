"""Canonical role vocabulary and the maps from every platform's native roles into it.

The canonical vocabulary is ARIA-flavoured (``button``, ``textbox``, ``combobox`` …) with a few
desktop additions (``window``, ``pane``, ``titlebar``). Every adapter calls
:func:`normalize_role` so selectors, interfaces and diffs work the same on every platform.
"""

from __future__ import annotations

import re

CANONICAL_ROLES: tuple[str, ...] = (
    # top level / landmarks / containers
    "application", "window", "dialog", "alert", "document", "pane", "group", "form", "region",
    "navigation", "banner", "main", "contentinfo", "complementary", "search", "toolbar", "statusbar",
    "titlebar", "menubar", "menu", "tablist", "tabpanel", "radiogroup", "list", "listbox", "table",
    "grid", "tree", "row",
    # controls
    "button", "link", "textbox", "searchbox", "combobox", "option", "checkbox", "radio", "switch",
    "slider", "spinbutton", "scrollbar", "progressbar", "tab", "menuitem", "menuitemcheckbox",
    "menuitemradio", "treeitem", "listitem", "cell", "columnheader", "rowheader",
    # content
    "heading", "text", "image", "separator", "tooltip",
    # fallbacks
    "generic", "none", "unknown",
)

INTERACTIVE_ROLES = frozenset({
    "button", "link", "textbox", "searchbox", "combobox", "listbox", "checkbox", "radio", "switch",
    "slider", "spinbutton", "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "option", "treeitem",
})

#: Roles that group controls when synthesising interfaces.
GROUPING_ROLES = frozenset({
    "form", "dialog", "window", "pane", "group", "region", "toolbar", "menu", "menubar", "tablist",
    "tabpanel", "navigation", "banner", "main", "contentinfo", "complementary", "search", "document",
    "application", "alert",
})

#: Roles whose accessible name may come from their content (accname "name from content").
NAME_FROM_CONTENT = frozenset({
    "button", "link", "heading", "option", "menuitem", "menuitemcheckbox", "menuitemradio", "tab",
    "cell", "columnheader", "rowheader", "row", "treeitem", "tooltip", "checkbox", "radio", "switch",
    "listitem", "text",
})

DEFAULT_ACTIONS: dict[str, list[str]] = {
    "button": ["click"], "link": ["click"], "menuitem": ["click"], "menuitemcheckbox": ["toggle"],
    "menuitemradio": ["select"], "tab": ["select"], "option": ["select"], "treeitem": ["select", "expand", "collapse"],
    "textbox": ["focus", "set_text"], "searchbox": ["focus", "set_text"], "combobox": ["expand", "select"],
    "listbox": ["select"], "checkbox": ["toggle"], "switch": ["toggle"], "radio": ["select"],
    "slider": ["set_value"], "spinbutton": ["set_value"], "scrollbar": ["scroll"], "listitem": [],
}

# --------------------------------------------------------------------------- Windows UI Automation

UIA_CONTROL_TYPES: dict[int, str] = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
    50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
    50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar", 50015: "Slider", 50016: "Spinner",
    50017: "StatusBar", 50018: "Tab", 50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip",
    50023: "Tree", 50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb", 50028: "DataGrid",
    50029: "DataItem", 50030: "Document", 50031: "SplitButton", 50032: "Window", 50033: "Pane", 50034: "Header",
    50035: "HeaderItem", 50036: "Table", 50037: "TitleBar", 50038: "Separator", 50039: "SemanticZoom", 50040: "AppBar",
}

UIA_ROLE_MAP: dict[str, str] = {
    "button": "button", "calendar": "grid", "checkbox": "checkbox", "combobox": "combobox", "edit": "textbox",
    "hyperlink": "link", "image": "image", "listitem": "listitem", "list": "list", "menu": "menu",
    "menubar": "menubar", "menuitem": "menuitem", "progressbar": "progressbar", "radiobutton": "radio",
    "scrollbar": "scrollbar", "slider": "slider", "spinner": "spinbutton", "statusbar": "statusbar",
    "tab": "tablist", "tabitem": "tab", "text": "text", "toolbar": "toolbar", "tooltip": "tooltip",
    "tree": "tree", "treeitem": "treeitem", "custom": "generic", "group": "group", "thumb": "generic",
    "datagrid": "grid", "dataitem": "row", "document": "document", "splitbutton": "button", "window": "window",
    "pane": "pane", "header": "row", "headeritem": "columnheader", "table": "table", "titlebar": "titlebar",
    "separator": "separator", "semanticzoom": "list", "appbar": "toolbar",
}

# --------------------------------------------------------------------------- macOS Accessibility

AX_ROLE_MAP: dict[str, str] = {
    "axapplication": "application", "axwindow": "window", "axsheet": "dialog", "axdrawer": "pane",
    "axgroup": "group", "axscrollarea": "pane", "axsplitgroup": "pane", "axlayoutarea": "pane",
    "axbutton": "button", "axradiobutton": "radio", "axcheckbox": "checkbox", "axpopupbutton": "combobox",
    "axcombobox": "combobox", "axmenubutton": "button", "axtextfield": "textbox", "axtextarea": "textbox",
    "axsecuretextfield": "textbox", "axstatictext": "text", "axlink": "link", "aximage": "image", "axtable": "table",
    "axoutline": "tree", "axbrowser": "tree", "axrow": "row", "axcolumn": "generic", "axcell": "cell",
    "axlist": "list", "axmenubar": "menubar", "axmenubaritem": "menuitem", "axmenu": "menu", "axmenuitem": "menuitem",
    "axtoolbar": "toolbar", "axtabgroup": "tablist", "axslider": "slider", "axincrementor": "spinbutton",
    "axstepper": "spinbutton", "axprogressindicator": "progressbar", "axbusyindicator": "progressbar",
    "axlevelindicator": "progressbar", "axrelevanceindicator": "progressbar", "axscrollbar": "scrollbar",
    "axsplitter": "separator", "axheading": "heading", "axwebarea": "document", "axradiogroup": "radiogroup",
    "axdisclosuretriangle": "button", "axvalueindicator": "generic", "axhelptag": "tooltip", "axunknown": "unknown",
    "axgrid": "grid", "axcolorwell": "button", "axdatefield": "textbox", "axtimefield": "textbox",
    "axhandle": "generic", "axmatte": "generic", "axruler": "generic", "axgrowarea": "generic", "axlistmarker": "text",
}

AX_SUBROLE_MAP: dict[str, str] = {
    "axdialog": "dialog", "axsystemdialog": "dialog", "axfloatingwindow": "window", "axstandardwindow": "window",
    "axsearchfield": "searchbox", "axsecuretextfield": "textbox", "axswitch": "switch", "axtoggle": "button",
    "axtabbutton": "tab", "axoutlinerow": "treeitem", "axtablerow": "row", "axcontentlist": "list",
    "axdefinitionlist": "list", "axclosebutton": "button", "axminimizebutton": "button", "axzoombutton": "button",
    "axfullscreenbutton": "button", "axsortbutton": "button", "axapplicationalert": "alert",
    "axapplicationdialog": "dialog", "axlandmarknavigation": "navigation", "axlandmarkmain": "main",
    "axlandmarkbanner": "banner", "axlandmarksearch": "search", "axlandmarkcontentinfo": "contentinfo",
    "axlandmarkcomplementary": "complementary", "axlandmarkregion": "region",
}

# --------------------------------------------------------------------------- Linux AT-SPI

ATSPI_ROLE_MAP: dict[str, str] = {
    "push button": "button", "toggle button": "button", "button": "button", "check box": "checkbox",
    "radio button": "radio", "combo box": "combobox", "text": "textbox", "entry": "textbox", "password text": "textbox",
    "editbar": "textbox", "label": "text", "static": "text", "caption": "text", "paragraph": "text",
    "frame": "window", "window": "window", "internal frame": "window", "dialog": "dialog", "file chooser": "dialog",
    "color chooser": "dialog", "font chooser": "dialog", "option pane": "dialog", "alert": "alert",
    "notification": "alert", "panel": "pane", "filler": "generic", "scroll pane": "pane", "viewport": "pane",
    "split pane": "pane", "layered pane": "pane", "root pane": "pane", "glass pane": "pane", "desktop frame": "pane",
    "page tab list": "tablist", "page tab": "tab", "menu bar": "menubar", "menu": "menu", "menu item": "menuitem",
    "check menu item": "menuitemcheckbox", "radio menu item": "menuitemradio", "tear off menu item": "menuitem",
    "tool bar": "toolbar", "status bar": "statusbar", "list": "list", "list box": "listbox", "list item": "listitem",
    "table": "table", "tree table": "tree", "tree": "tree", "tree item": "treeitem", "table cell": "cell",
    "table row": "row", "table column header": "columnheader", "table row header": "rowheader",
    "column header": "columnheader", "row header": "rowheader", "slider": "slider", "spin button": "spinbutton",
    "progress bar": "progressbar", "level bar": "progressbar", "scroll bar": "scrollbar", "separator": "separator",
    "image": "image", "icon": "image", "canvas": "image", "link": "link", "heading": "heading",
    "document web": "document", "document frame": "document", "document text": "document", "document email": "document",
    "html container": "document", "form": "form", "section": "group", "grouping": "group", "block quote": "text",
    "tool tip": "tooltip", "application": "application", "header": "banner", "footer": "contentinfo",
    "landmark": "region", "radio group": "radiogroup", "switch": "switch", "unknown": "unknown", "invalid": "unknown",
    "redundant object": "none", "title bar": "titlebar", "info bar": "statusbar", "embedded": "pane",
}

# --------------------------------------------------------------------------- ARIA / HTML

ARIA_ROLE_MAP: dict[str, str] = {
    **{r: r for r in CANONICAL_ROLES},
    "img": "image", "presentation": "none", "alertdialog": "dialog", "article": "region", "feed": "list",
    "figure": "group", "log": "region", "marquee": "region", "timer": "text", "status": "statusbar",
    "math": "text", "note": "text", "term": "text", "definition": "text", "treegrid": "tree", "gridcell": "cell",
    "meter": "progressbar", "mark": "text", "code": "text", "paragraph": "text", "blockquote": "text",
    "caption": "text", "emphasis": "text", "strong": "text", "subscript": "text", "superscript": "text",
    "deletion": "text", "insertion": "text", "time": "text", "directory": "list", "rowgroup": "generic",
    "toolbar": "toolbar", "doc-toc": "navigation", "searchbox": "searchbox", "combobox": "combobox",
}

#: Names used by mobile / custom toolkits and test harnesses (only consulted after the platform maps).
GENERIC_ALIASES: dict[str, str] = {
    "textfield": "textbox", "textinput": "textbox", "edittext": "textbox", "textarea": "textbox", "input": "textbox",
    "securetextfield": "textbox", "passwordfield": "textbox", "searchfield": "searchbox", "searchbar": "searchbox",
    "statictext": "text", "label": "text", "textview": "text", "textblock": "text", "dropdown": "combobox",
    "picker": "combobox", "select": "combobox", "popupbutton": "combobox", "spinner": "combobox", "toggle": "switch",
    "toggleswitch": "switch", "imageview": "image", "icon": "image", "picture": "image", "imagebutton": "button",
    "view": "generic", "container": "generic", "div": "generic", "span": "generic", "linearlayout": "generic",
    "framelayout": "generic", "relativelayout": "generic", "constraintlayout": "generic", "stackpanel": "pane",
    "screen": "window", "page": "window", "activity": "window", "navbar": "navigation", "navigationbar": "navigation",
    "tabbar": "tablist", "segmentedcontrol": "tablist", "stepper": "spinbutton", "numberpicker": "spinbutton",
    "seekbar": "slider", "webview": "document", "scrollview": "pane", "collectionview": "list", "tableview": "list",
    "recyclerview": "list", "listview": "list", "cell": "cell", "radiobutton": "radio", "checkbox": "checkbox",
    "progressview": "progressbar", "activityindicator": "progressbar", "alertdialog": "dialog", "modal": "dialog",
    "sheet": "dialog", "popup": "dialog", "hyperlink": "link", "anchor": "link", "menuitem": "menuitem",
}

PLATFORMS = ("uia", "ax", "atspi", "aria", "generic")
_PLATFORM_ALIASES = {
    "windows": "uia", "win32": "uia", "windows-uia": "uia", "uia": "uia", "msaa": "uia",
    "macos": "ax", "mac": "ax", "darwin": "ax", "macos-ax": "ax", "ax": "ax",
    "linux": "atspi", "atspi": "atspi", "at-spi": "atspi", "linux-atspi": "atspi",
    "aria": "aria", "html": "aria", "web": "aria", "dom": "aria", "generic": "generic", "": "generic",
}


def canonical_platform(platform: str | None) -> str:
    return _PLATFORM_ALIASES.get((platform or "").lower(), "generic")


def _uia_key(raw: str) -> str:
    s = raw.strip()
    if s.isdigit():
        s = UIA_CONTROL_TYPES.get(int(s), "")
    s = re.sub(r"^(ControlType\.|UIA_)", "", s, flags=re.I)
    s = re.sub(r"ControlTypeId$", "", s, flags=re.I)
    return s.replace(" ", "").replace("_", "").lower()


def _atspi_key(raw: str) -> str:
    s = raw.strip().lower()
    s = re.sub(r"^(atspi[._])?(role[_ ])", "", s)
    return s.replace("_", " ").replace("-", " ")


def normalize_role(raw: str | int | None, platform: str | None = "generic", subrole: str | None = None) -> str:
    """Map a native role (from any platform) to the canonical vocabulary.

    With ``platform="generic"`` every map is tried, so mixed dumps still normalise well.
    """
    if raw is None or raw == "":
        return "unknown"
    plat = canonical_platform(platform)
    text = str(raw).strip()
    if not text:
        return "unknown"
    low = text.lower()
    if plat in ("ax", "generic") and (subrole or low.startswith("ax")):
        if subrole:
            hit = AX_SUBROLE_MAP.get(subrole.strip().lower())
            if hit:
                return hit
        hit = AX_ROLE_MAP.get(low)
        if hit:
            return hit
    if plat in ("uia", "generic"):
        hit = UIA_ROLE_MAP.get(_uia_key(text))
        if hit and (plat == "uia" or low.startswith(("controltype", "uia_")) or text.isdigit()):
            return hit
    if plat in ("atspi", "generic"):
        hit = ATSPI_ROLE_MAP.get(_atspi_key(text))
        if hit and (plat == "atspi" or " " in _atspi_key(text) or low.startswith(("role_", "atspi"))):
            return hit
    if low in ARIA_ROLE_MAP:
        return ARIA_ROLE_MAP[low]
    squashed = re.sub(r"[\s_\-]", "", low.rsplit(".", 1)[-1])
    if squashed in GENERIC_ALIASES:
        return GENERIC_ALIASES[squashed]
    # last resort: any table, most specific first
    for table, keyer in ((UIA_ROLE_MAP, _uia_key), (ATSPI_ROLE_MAP, _atspi_key), (AX_ROLE_MAP, str.lower)):
        hit = table.get(keyer(text))
        if hit:
            return hit
    return "unknown"


def default_actions(role: str, states: dict | None = None) -> list[str]:
    acts = list(DEFAULT_ACTIONS.get(role, []))
    states = states or {}
    if role == "button" and "pressed" in states and "toggle" not in acts:
        acts.append("toggle")
    if role in ("combobox", "treeitem", "button", "menuitem") and "expanded" in states:
        for a in ("expand", "collapse"):
            if a not in acts:
                acts.append(a)
    return acts


def is_interactive(role: str) -> bool:
    return role in INTERACTIVE_ROLES


def role_table() -> dict[str, dict[str, list[str]]]:
    """For documentation: canonical role → native roles per platform."""
    out: dict[str, dict[str, list[str]]] = {r: {"uia": [], "ax": [], "atspi": [], "aria": []} for r in CANONICAL_ROLES}
    for k, v in UIA_ROLE_MAP.items():
        out[v]["uia"].append(k)
    for k, v in {**AX_ROLE_MAP, **AX_SUBROLE_MAP}.items():
        out[v]["ax"].append(k)
    for k, v in ATSPI_ROLE_MAP.items():
        out[v]["atspi"].append(k)
    for k, v in ARIA_ROLE_MAP.items():
        out[v]["aria"].append(k)
    return out
