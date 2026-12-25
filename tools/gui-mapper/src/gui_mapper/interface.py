"""Interface synthesis: turn a UI tree into typed, JSON-schema'd functions an agent can call,
grouped by form / dialog / pane, plus exports (MCP, OpenAI tools, Python client stub)."""

from __future__ import annotations

import keyword
import math
import re
from typing import Any

from .model import Element, UITree
from .roles import GROUPING_ROLES, is_interactive
from .selectors import SelectorIndex, best_selector

SCHEMA = "irontools.gui-mapper/interface"
VERSION = 1

TOP_LEVEL_ROLES = frozenset({"document", "application", "window"})
SUBMIT_WORDS = re.compile(r"\b(submit|save|sign ?in|log ?in|sign ?up|register|send|continue|next|ok|apply|create|search|"
                          r"confirm|update|add|pay|checkout|done|finish)\b", re.I)
_FIELD_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"e-?mail", re.I), "email"),
    (re.compile(r"password|passphrase|passcode|\bpwd\b|\bpass\s*(?:word|code|phrase)\b", re.I), "password"),
    (re.compile(r"phone|mobile|\btel\b|telephone", re.I), "phone"),
    (re.compile(r"\bzip\b|postal|postcode", re.I), "postal_code"),
    (re.compile(r"\burl\b|website|homepage|link", re.I), "url"),
    (re.compile(r"date|\bdob\b|birthday|birth|due|deadline", re.I), "date"),
    (re.compile(r"qty|quantity|amount|price|total|count|number of|age\b|\brate\b|percent|discount", re.I), "number"),
    (re.compile(r"search|query|filter", re.I), "search"),
]
_INPUT_TYPES = {"email": "email", "password": "password", "tel": "phone", "url": "url", "date": "date",
                "datetime-local": "datetime", "time": "time", "month": "month", "week": "week", "number": "number",
                "range": "number", "search": "search", "color": "color"}
_AUTOCOMPLETE = {"email": "email", "tel": "phone", "postal-code": "postal_code", "url": "url", "bday": "date",
                 "current-password": "password", "new-password": "password", "cc-number": "card_number",
                 "cc-exp": "card_expiry", "cc-csc": "card_cvc"}
_FORMATS = {"email": "email", "url": "uri", "date": "date", "datetime": "date-time", "time": "time"}


def slug(text: str, fallback: str = "item", identifier: bool = False) -> str:
    """snake_case fragment for names; with ``identifier=True`` also safe as a Python identifier."""
    s = re.sub(r"[^0-9a-zA-Z]+", "_", text or "").strip("_").lower()
    s = re.sub(r"_+", "_", s)[:40].strip("_")
    if not s:
        s = fallback
    if s[0].isdigit():
        s = "n_" + s
    if identifier and keyword.iskeyword(s):
        s += "_"
    return s


def _ident(name: str) -> str:
    if name.isidentifier() and not keyword.iskeyword(name) and name != "self":
        return name
    s = slug(name, "arg", identifier=True)
    return "self_" if s == "self" else s


def label_of(el: Element) -> str:
    return (el.name or el.attrs.get("placeholder") or el.attrs.get("field") or el.automation_id
            or el.description or "").strip()


def infer_field_type(el: Element) -> str:
    if el.role in ("checkbox", "switch"):
        return "boolean"
    if el.role in ("combobox", "listbox", "radiogroup"):
        return "choice"
    if el.role in ("slider", "spinbutton"):
        return "number"
    if el.states.get("protected"):
        return "password"
    t = str(el.attrs.get("type", "")).lower()
    if t in _INPUT_TYPES:
        return _INPUT_TYPES[t]
    ac = str(el.attrs.get("autocomplete", "")).lower().split()
    for token in ac:
        if token in _AUTOCOMPLETE:
            return _AUTOCOMPLETE[token]
    hay = " ".join(str(x) for x in (el.name, el.attrs.get("field", ""), el.automation_id, el.attrs.get("placeholder", "")))
    for rx, kind in _FIELD_HINTS:
        if rx.search(hay):
            return kind
    if el.states.get("multiline"):
        return "multiline"
    return "text"


def _text_schema(el: Element, ftype: str) -> dict[str, Any]:
    if ftype == "number":
        schema: dict[str, Any] = {"type": "number"}
        for k_src, k_dst in (("min", "minimum"), ("max", "maximum")):
            v = el.attrs.get(k_src)
            try:
                if v not in (None, ""):
                    fv = float(v)
                    if math.isfinite(fv):
                        schema[k_dst] = int(fv) if fv.is_integer() and "." not in str(v) and "e" not in str(v).lower() else fv
            except (TypeError, ValueError):
                pass
        return schema
    schema = {"type": "string"}
    if ftype in _FORMATS:
        schema["format"] = _FORMATS[ftype]
    if ftype == "password":
        schema["writeOnly"] = True
    for k_src, k_dst in (("maxlength", "maxLength"), ("minlength", "minLength")):
        v = el.attrs.get(k_src)
        if v not in (None, "") and str(v).isdigit():
            schema[k_dst] = int(v)
    if el.attrs.get("pattern"):
        schema["pattern"] = f"^(?:{el.attrs['pattern']})$"
    if el.attrs.get("placeholder"):
        schema["examples"] = [el.attrs["placeholder"]]
    return schema


def options_of(el: Element) -> list[str]:
    opts = el.attrs.get("options")
    if isinstance(opts, list):
        cleaned = [str(o) for o in opts if str(o) != ""]
        if cleaned or el.attrs.get("tag") in ("select", "input"):
            return cleaned
    found = [c.name for c in el.iter() if c is not el and c.role in ("option", "listitem", "menuitem") and c.name]
    return list(dict.fromkeys(found))


class _Builder:
    def __init__(self, tree: UITree) -> None:
        self.tree = tree
        self.parents = tree.parents()
        self.index = SelectorIndex(tree)
        self.names: dict[str, int] = {}
        self.actions: list[dict[str, Any]] = []
        self.groups: dict[int, dict[str, Any]] = {}

    def group_for(self, el: Element) -> Element:
        p = self.parents.get(id(el))
        while p is not None:
            if p.role in GROUPING_ROLES and p.role not in TOP_LEVEL_ROLES and (p.name or p.role in ("form", "dialog", "toolbar", "menubar", "menu", "tablist")):
                return p
            p = self.parents.get(id(p))
        return self.tree.root

    def _group_entry(self, g: Element) -> dict[str, Any]:
        entry = self.groups.get(id(g))
        if entry is None:
            is_root = g is self.tree.root
            gname = "main" if is_root else (g.name or g.role)
            entry = {"id": "main" if is_root else slug(gname, g.role), "name": gname, "role": g.role, "selector": best_selector(self.tree, g, self.index),
                     "actions": [], "_el": g}
            existing = {e["id"] for e in self.groups.values()}
            if entry["id"] in existing:
                entry["id"] = f"{entry['id']}_{len(existing) + 1}"
            self.groups[id(g)] = entry
        return entry

    def unique_name(self, base: str, group: dict[str, Any]) -> str:
        name = base[:64].rstrip("_") or "action"
        if name in self.names and group["id"] not in ("main",):
            prefixed = f"{group['id']}_{base}"
            name = prefixed[:64].rstrip("_") or name
        n = 2
        final = name
        while final in self.names:
            suffix = f"_{n}"
            final = (name[: 64 - len(suffix)].rstrip("_") or "action") + suffix
            n += 1
        self.names[final] = 1
        return final

    def add(self, el: Element, kind: str, base: str, description: str, params: dict[str, Any], required: list[str],
            extra: dict[str, Any] | None = None, group_el: Element | None = None) -> dict[str, Any]:
        g = self._group_entry(group_el or self.group_for(el))
        name = self.unique_name(base, g)
        if g["name"] != "main":
            description = description.rstrip(".") + f' (in "{g["name"]}").'
        action = {"name": name, "description": description,
                  "kind": kind, "role": el.role, "label": label_of(el), "selector": best_selector(self.tree, el, self.index),
                  "group": g["id"], "enabled": el.enabled,
                  "parameters": {"type": "object", "properties": params, "required": required, "additionalProperties": False}}
        if extra:
            action.update(extra)
        action["_el"] = el
        g["actions"].append(name)
        self.actions.append(action)
        return action

    # ------------------------------------------------------------------ per role

    def build(self) -> None:
        radio_groups: dict[Any, list[Element]] = {}
        skip: set[int] = set()
        for el in self.tree.iter():
            if el.role in ("combobox", "listbox"):
                for c in el.iter():
                    if c is not el:
                        skip.add(id(c))
        for el in self.tree.iter():
            if id(el) in skip or not is_interactive(el.role):
                continue
            if el.states.get("offscreen") and el.role not in ("menuitem",):
                continue
            lab = label_of(el)
            s = slug(lab, el.role)
            role = el.role
            if role == "radio":
                field_name = el.attrs.get("field")
                key = (id(self._radio_form(el)), field_name) if field_name else id(self._radio_container(el))
                radio_groups.setdefault(key, []).append(el)
                continue
            if role == "button" and "pressed" in el.states:
                self.add(el, "toggle", f"toggle_{s}", f'Press or release the "{lab}" toggle button (currently {"on" if el.states.get("pressed") is True else "off"}).',
                         {"pressed": {"type": "boolean", "description": "desired state"}}, ["pressed"], {"field_type": "boolean"})
            elif role == "button":
                core = re.sub(r"(^click_)|(_button$)", "", s) or "unnamed"
                self.add(el, "click", f"click_{core}_button", f'Click the "{lab or "unnamed"}" button.', {}, [])
            elif role == "link":
                self.add(el, "click", f"open_{s}_link", f'Follow the "{lab}" link' + (f" ({el.attrs['href']})" if el.attrs.get("href") else "") + ".", {}, [])
            elif role in ("textbox", "searchbox"):
                if el.states.get("readonly"):
                    continue
                ftype = infer_field_type(el)
                desc = f'Type text into the "{lab}" field' + (f" ({ftype})" if ftype not in ("text",) else "") + "."
                self.add(el, "set_text", f"set_{s}_field", desc, {"text": _text_schema(el, ftype)}, ["text"],
                         {"field_type": ftype, "required_field": bool(el.states.get("required"))})
            elif role in ("combobox", "listbox"):
                opts = options_of(el)
                multi = bool(el.states.get("multiselectable"))
                item = {"type": "string", **({"enum": opts} if opts else {})}
                params = {"options": {"type": "array", "items": item, "uniqueItems": True}} if multi else {"option": item}
                self.add(el, "select", f"select_{s}", f'Choose {"options" if multi else "an option"} in the "{lab}" {role}'
                         + (f": {', '.join(opts[:12])}{'…' if len(opts) > 12 else ''}" if opts else "") + ".",
                         params, list(params), {"field_type": "choice", "options": opts, "required_field": bool(el.states.get("required"))})
            elif role in ("checkbox", "switch", "menuitemcheckbox"):
                self.add(el, "toggle", f"toggle_{s}", f'Check or uncheck "{lab}" (currently {"on" if el.states.get("checked") is True else "off"}).',
                         {"checked": {"type": "boolean", "description": "desired state"}}, ["checked"],
                         {"field_type": "boolean", "required_field": bool(el.states.get("required"))})
            elif role in ("slider", "spinbutton"):
                self.add(el, "set_value", f"set_{s}", f'Set the "{lab}" {role} value.',
                         {"value": _text_schema(el, "number")}, ["value"], {"field_type": "number", "required_field": bool(el.states.get("required"))})
            elif role == "tab":
                self.add(el, "select", f"select_{s}_tab", f'Switch to the "{lab}" tab.', {}, [])
            elif role in ("menuitem", "menuitemradio"):
                self.add(el, "click", f"click_{s}_menu_item", f'Choose the "{lab}" menu item.', {}, [])
            elif role == "treeitem":
                self.add(el, "select", f"select_{s}_item", f'Select the "{lab}" tree item.', {}, [])
            elif role == "option":
                self.add(el, "select", f"select_{s}_option", f'Select the "{lab}" option.', {}, [])
        for key, radios in radio_groups.items():
            container = self._radio_container(radios[0])
            glabel = (container.name if container is not None and container.role in ("radiogroup", "group") and container.name
                      else str(radios[0].attrs.get("field") or "option"))
            opts: list[str] = []
            sels: dict[str, str] = {}
            current: str | None = None
            for idx_r, r in enumerate(radios):
                raw_opt = label_of(r) or str(r.attrs.get("value") or "") or f"option_{idx_r + 1}"
                opt = raw_opt
                n = 2
                while opt in sels:
                    opt = f"{raw_opt}_{n}"
                    n += 1
                opts.append(opt)
                sels[opt] = best_selector(self.tree, r, self.index)
                if current is None and r.states.get("checked") is True:
                    current = opt
            anchor = radios[0]
            gel = self.group_for(container) if container is not None and container.role in ("radiogroup", "group") else self.group_for(anchor)
            self.add(anchor, "choose", f"choose_{slug(glabel)}", f'Pick one "{glabel}" option: {", ".join(opts)}' + (f" (currently {current})" if current else "") + ".",
                     {"option": {"type": "string", "enum": opts}}, ["option"],
                     {"field_type": "choice", "options": opts, "option_selectors": sels, "label": glabel,
                      "enabled": any(r.enabled for r in radios),
                      "selector": best_selector(self.tree, container, self.index) if container is not None and (container.role == "radiogroup" or container.role == "group" and container.name) else sels[opts[0]],
                      "required_field": any(r.states.get("required") for r in radios)}, group_el=gel)

    def _radio_form(self, el: Element) -> Element | None:
        p = self.parents.get(id(el))
        while p is not None:
            if p.role in ("form", "dialog"):
                return p
            p = self.parents.get(id(p))
        return None

    def _radio_container(self, el: Element) -> Element | None:
        p = self.parents.get(id(el))
        while p is not None:
            if p.role in ("radiogroup", "group", "form", "dialog"):
                return p
            p = self.parents.get(id(p))
        return None

    # ------------------------------------------------------------------ forms

    def forms(self) -> list[dict[str, Any]]:
        out = []
        form_els = [e for e in self.tree.iter() if e.role == "form"]
        form_member_ids = {id(f): {id(e) for e in f.iter()} for f in form_els}
        candidates: list[Element] = [g["_el"] for g in self.groups.values()]
        seen_cands = {id(e) for e in candidates}
        for f in form_els:
            if id(f) not in seen_cands:
                candidates.append(f)
                seen_cands.add(id(f))
        for gel in candidates:
            if gel.role in ("toolbar", "menubar", "menu", "tablist", "navigation", "banner", "contentinfo"):
                continue
            inside = {id(e) for e in gel.iter()}
            if gel.role != "form":
                # implicit forms: named panes/dialogs/groups that are not the root, not inside a real form
                # and do not contain one
                if gel is self.tree.root or any(id(gel) != fid and (id(gel) in fids or fid in inside) for fid, fids in form_member_ids.items()):
                    continue
            acts = [a for a in self.actions if id(a.get("_el")) in inside and a["kind"] != "fill_form"]
            fields = [a for a in acts if a["kind"] in ("set_text", "select", "toggle", "set_value", "choose")
                      and a["parameters"]["properties"] and a["role"] != "button"]  # toggle buttons are view state, not data
            buttons = [a for a in acts if a["kind"] == "click" and a["role"] == "button"]
            if not fields or (gel.role != "form" and (len(fields) < 2 or not buttons)):
                continue
            g = self._group_entry(gel)
            typed = [a for a in buttons if _is_submit_button(self.tree, a)]
            worded = [a for a in buttons if SUBMIT_WORDS.search(a["label"] or "")]
            submit = next((a for a in typed if a in worded), None) or (worded[0] if worded else None) or (typed[0] if typed else None)
            params: dict[str, Any] = {}
            required: list[str] = []
            steps = []
            reserved = {"self"} | ({"submit"} if submit else set())
            for f in fields:
                pname = slug(f["label"] or f["name"], "field", identifier=True)
                if pname in params or pname in reserved:
                    base_p = pname.rstrip("_") or "field"
                    n = 2
                    while pname in params or pname in reserved:
                        pname = f"{base_p}_{n}"
                        n += 1
                inner = next(iter(f["parameters"]["properties"].values()))
                params[pname] = {**inner, "description": f"{f['label']} ({f.get('field_type', 'text')})"}
                if f.get("required_field"):
                    required.append(pname)
                steps.append({"param": pname, "action": f["name"], "arg": next(iter(f["parameters"]["properties"]))})
            form = {"name": g["name"], "group": g["id"], "role": g["role"], "selector": g["selector"],
                    "fields": [{"param": s["param"], "action": s["action"], "type": f.get("field_type"), "label": f["label"],
                                "required": bool(f.get("required_field")), **({"options": f["options"]} if f.get("options") else {})}
                               for s, f in zip(steps, fields)],
                    "submit": submit["name"] if submit else None}
            out.append(form)
            fill_base = f"fill_{g['id']}_form" if not g["id"].endswith("form") else f"fill_{g['id']}"
            fill_name = self.unique_name(fill_base, g)
            desc = f'Fill in the "{g["name"]}" form' + (" and submit it" if submit else "") + "."
            fill = {"name": fill_name, "description": desc, "kind": "fill_form", "role": g["role"], "label": g["name"],
                    "selector": g["selector"], "group": g["id"], "enabled": True, "steps": steps,
                    "submit": submit["name"] if submit else None,
                    "parameters": {"type": "object", "properties": params, "required": required, "additionalProperties": False}}
            if submit:
                fill["parameters"]["properties"]["submit"] = {"type": "boolean", "default": True, "description": "press the submit button afterwards"}
            self.actions.append(fill)
            g["actions"].append(fill_name)
        return out


def _is_submit_button(tree: UITree, action: dict[str, Any]) -> bool:
    el = action.get("_el")
    return el is not None and el.attrs.get("type") == "submit"


def synthesize_interface(tree: UITree) -> dict[str, Any]:
    b = _Builder(tree)
    b.build()
    forms = b.forms()
    groups = [{k: v for k, v in g.items() if k != "_el"} for g in b.groups.values()]
    for a in b.actions:
        a.pop("_el", None)
    return {"schema": SCHEMA, "version": VERSION, "app": tree.title or tree.root.name, "platform": tree.platform,
            "source": tree.source, "groups": groups, "forms": forms, "actions": b.actions}


# --------------------------------------------------------------------------- exports


def to_mcp_tools(iface: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"name": a["name"], "description": a["description"], "inputSchema": a["parameters"]}
            for a in iface["actions"] if a.get("enabled", True)]


def to_openai_tools(iface: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"type": "function", "function": {"name": a["name"], "description": a["description"], "parameters": a["parameters"]}}
            for a in iface["actions"] if a.get("enabled", True)]


def _py_type(schema: dict[str, Any]) -> str:
    if schema.get("enum"):
        return "Literal[" + ", ".join(repr(v) for v in schema["enum"]) + "]"
    t = schema.get("type")
    if t == "boolean":
        return "bool"
    if t == "number":
        return "float"
    if t == "array":
        return f"list[{_py_type(schema.get('items', {}))}]"
    return "str"


def class_name_for(app: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", app or "")
    name = "".join(w[:1].upper() + w[1:] for w in words[:5]) or "App"
    if name[0].isdigit():
        name = "App" + name
    return name + "Client"


def to_python_stub(iface: dict[str, Any], class_name: str | None = None) -> str:
    if class_name is not None and (not class_name.isidentifier() or keyword.iskeyword(class_name)):
        raise ValueError(f"invalid Python class name {class_name!r}")
    cls = class_name or class_name_for(iface.get("app", ""))
    doc_app = (
        str(iface.get("app", ""))
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )
    lines = [
        f'"""Typed client for "{doc_app}", generated by irontools-gui-mapper.',
        "",
        "Every method maps one UI action to ``driver.perform(kind, selector, **params)``; plug in any driver",
        "(Playwright, pywinauto, AX, a test double) that implements that single method.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from typing import Any, Literal, Protocol",
        "",
        "",
        "class Driver(Protocol):",
        "    def perform(self, kind: str, selector: str, **params: Any) -> Any: ...",
        "",
        "",
        "class RecordingDriver:",
        '    """Driver that only records calls (handy for dry runs and tests)."""',
        "",
        "    def __init__(self) -> None:",
        "        self.calls: list[tuple[str, str, dict[str, Any]]] = []",
        "",
        "    def perform(self, kind: str, selector: str, **params: Any) -> Any:",
        "        self.calls.append((kind, selector, params))",
        "        return None",
        "",
        "",
        f"class {cls}:",
        f"    APP = {iface.get('app', '')!r}",
        "",
        "    def __init__(self, driver: Driver) -> None:",
        "        self.driver = driver",
    ]
    by_name = {a["name"]: a for a in iface["actions"]}
    for a in iface["actions"]:
        props = a["parameters"]["properties"]
        req = set(a["parameters"].get("required", []))
        sig = ["self"]
        for pname, schema in props.items():
            ident = _ident(pname)
            if pname in req:
                sig.append(f"{ident}: {_py_type(schema)}")
        for pname, schema in props.items():
            ident = _ident(pname)
            if pname not in req:
                default = schema.get("default")
                sig.append(f"{ident}: {_py_type(schema)} | None = {default!r}")
        lines += ["", f"    def {a['name']}({', '.join(sig)}) -> Any:", f"        {a['description']!r}"]
        kind = a["kind"]
        if kind == "fill_form":
            for st in a["steps"]:
                ident = _ident(st["param"])
                arg = st["arg"]
                if st["param"] in req:
                    lines.append(f"        self.{st['action']}({arg}={ident})")
                else:
                    lines.append(f"        if {ident} is not None:")
                    lines.append(f"            self.{st['action']}({arg}={ident})")
            if a.get("submit"):
                lines.append("        if submit:")
                lines.append(f"            self.{a['submit']}()")
            lines.append("        return None")
            continue
        if kind == "choose":
            lines.append(f"        selectors = {a['option_selectors']!r}")
            lines.append("        if option not in selectors:")
            lines.append("            raise ValueError(f'unknown option {option!r}; expected one of {sorted(selectors)}')")
            lines.append("        return self.driver.perform('select', selectors[option], option=option)")
            continue
        for pname, schema in props.items():
            if schema.get("enum"):
                ident = _ident(pname)
                lines.append(f"        if {ident} not in {tuple(schema['enum'])!r}:")
                lines.append(f"            raise ValueError(f'unknown option {{{ident}!r}}')")
            elif schema.get("type") == "array" and isinstance(schema.get("items"), dict) and schema["items"].get("enum"):
                ident = _ident(pname)
                lines.append(f"        for _v in {ident}:")
                lines.append(f"            if _v not in {tuple(schema['items']['enum'])!r}:")
                lines.append("                raise ValueError(f'unknown option {_v!r}')")
        kwargs = ", ".join(f"**{{{pname!r}: {_ident(pname)}}}" if keyword.iskeyword(pname) else f"{pname}={_ident(pname)}" for pname in props)
        lines.append(f"        return self.driver.perform({kind!r}, {a['selector']!r}{', ' + kwargs if kwargs else ''})")
    lines += ["", "", f"ACTIONS = {sorted(by_name)!r}", ""]
    return "\n".join(lines)


def render_interface(iface: dict[str, Any]) -> str:
    out = [f"interface for {iface['app']!r} ({iface['platform']}): {len(iface['actions'])} actions in {len(iface['groups'])} groups"]
    by_name = {a["name"]: a for a in iface["actions"]}
    for g in iface["groups"]:
        out.append(f"\n[{g['role']}] {g['name']}  ({g['selector']})")
        for n in g["actions"]:
            a = by_name[n]
            props = a["parameters"]["properties"]
            args = ", ".join(f"{k}: {_py_type(v)}" for k, v in props.items())
            flag = "" if a.get("enabled", True) else "  [disabled]"
            out.append(f"  {a['name']}({args}){flag}\n      {a['selector']}")
    for f in iface["forms"]:
        out.append(f"\nform {f['name']!r}: " + ", ".join(f"{x['param']}:{x['type']}{'*' if x['required'] else ''}" for x in f["fields"])
                   + (f"  -> {f['submit']}" if f["submit"] else ""))
    return "\n".join(out)
