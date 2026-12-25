"""HTML / DOM adapter: a tolerant DOM builder on ``html.parser`` plus HTML-AAM role mapping
and (a practical subset of) the accessible-name computation."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable

from ..model import Element, UITree, norm_space
from ..roles import ARIA_ROLE_MAP, NAME_FROM_CONTENT, default_actions, is_interactive

VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})
RAW_SKIP = frozenset({"script", "style", "template", "noscript"})
NEVER_RENDERED = frozenset({"head", "script", "style", "template", "noscript", "meta", "link", "base", "title", "datalist"})
# opening tag X implicitly closes an open Y (if Y is the current/near element)
IMPLIED_CLOSE: dict[str, frozenset[str]] = {
    "p": frozenset({"p"}),
    "li": frozenset({"li"}),
    "option": frozenset({"option"}),
    "optgroup": frozenset({"option", "optgroup"}),
    "tr": frozenset({"tr", "td", "th"}),
    "td": frozenset({"td", "th"}),
    "th": frozenset({"td", "th"}),
    "dt": frozenset({"dt", "dd"}),
    "dd": frozenset({"dt", "dd"}),
    "thead": frozenset({"tbody", "tfoot", "tr", "td", "th"}),
    "tbody": frozenset({"thead", "tbody", "tr", "td", "th"}),
    "tfoot": frozenset({"thead", "tbody", "tr", "td", "th"}),
}
BLOCK_CLOSES_P = frozenset({"div", "ul", "ol", "table", "form", "section", "article", "header", "footer", "nav", "aside",
                            "h1", "h2", "h3", "h4", "h5", "h6", "fieldset", "dl", "pre", "blockquote", "hr", "main", "dialog", "details"})
VALUE_ROLES = frozenset({"textbox", "searchbox", "combobox", "listbox", "spinbutton", "slider", "image", "none"})
TEXT_INPUT_TYPES = frozenset({"text", "email", "tel", "url", "password", "date", "datetime-local", "month", "week", "time", ""})
FORM_CONTROLS = frozenset({"input", "select", "textarea", "button", "fieldset", "optgroup", "option"})
KEEP_ATTRS = ("type", "href", "placeholder", "autocomplete", "pattern", "min", "max", "step", "maxlength", "minlength",
              "inputmode", "action", "method", "accept", "for", "lang", "target", "src", "alt")
TEST_ID_ATTRS = ("data-testid", "data-test-id", "data-test", "data-qa", "data-cy", "data-automation-id")
_HIDDEN_STYLE = re.compile(r"(?:^|;)(?:display:none|visibility:hidden)(?:;|!important|$)")


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None, parent: "Node | None" = None) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[Node | str] = []
        self.parent = parent

    def get(self, key: str, default: str | None = None) -> str | None:
        return self.attrs.get(key, default)

    def elements(self) -> Iterable["Node"]:
        for c in self.children:
            if isinstance(c, Node):
                yield c

    def iter(self) -> Iterable["Node"]:
        yield self
        for c in self.elements():
            yield from c.iter()

    def ancestors(self) -> Iterable["Node"]:
        p = self.parent
        while p is not None:
            yield p
            p = p.parent

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{self.tag} {self.attrs}>"


class DOMBuilder(HTMLParser):
    """Builds a forgiving DOM: void elements, implied end tags and stray end tags are handled."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack: list[Node] = [self.root]
        self._raw: str | None = None
        self._raw_depth: int = 0

    @property
    def cur(self) -> Node:
        return self.stack[-1]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._raw:
            if tag == self._raw:
                self._raw_depth += 1
            return
        closes = IMPLIED_CLOSE.get(tag, frozenset())
        if tag in BLOCK_CLOSES_P:
            closes = closes | {"p"}
        while len(self.stack) > 1 and self.cur.tag in closes:
            self.stack.pop()
        attr_map: dict[str, str] = {}
        for k, v in attrs:
            attr_map.setdefault(k.lower(), "" if v is None else v)
        node = Node(tag, attr_map, self.cur)
        self.cur.children.append(node)
        if tag in VOID:
            return
        self.stack.append(node)
        if tag in RAW_SKIP:
            self._raw = tag
            self._raw_depth = 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._raw:
            return
        self.handle_starttag(tag, attrs)
        if t not in VOID and self.cur.tag == t:
            self.stack.pop()
            if self._raw == t:
                self._raw = None
                self._raw_depth = 0

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._raw:
            if tag != self._raw:
                return
            self._raw_depth -= 1
            if self._raw_depth > 0:
                return
            self._raw = None
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        if self._raw and self._raw != "template":
            return
        if data:
            self.cur.children.append(data)


def parse_dom(html: str) -> Node:
    b = DOMBuilder()
    b.feed(html)
    b.close()
    return b.root


# --------------------------------------------------------------------------- helpers


def _is_hidden(node: Node) -> bool:
    if node.tag in NEVER_RENDERED:
        return True
    a = node.attrs
    if "hidden" in a or a.get("aria-hidden", "").strip().lower() == "true":
        return True
    if node.tag == "input" and a.get("type", "").strip().lower() == "hidden":
        return True
    style = re.sub(r"\s+", "", a.get("style", "")).lower()
    return bool(_HIDDEN_STYLE.search(style))


def _input_type(node: Node) -> str:
    return (node.get("type") or "text").strip().lower()


class _Doc:
    """Indexes needed for name computation (ids, labels)."""

    def __init__(self, root: Node) -> None:
        self.root = root
        self.by_id: dict[str, Node] = {}
        self.labels_for: dict[str, list[Node]] = {}
        for n in root.iter():
            nid = n.attrs.get("id")
            if nid and nid not in self.by_id:
                self.by_id[nid] = n
            if n.tag == "label" and n.attrs.get("for"):
                self.labels_for.setdefault(n.attrs["for"], []).append(n)

    # ------------------------------------------------------------------ text

    def text_content(self, node: Node | str, include_hidden: bool = False, skip_controls: bool = False, _top: bool = True) -> str:
        if isinstance(node, str):
            return node
        if not _top and not include_hidden and _is_hidden(node):
            return ""
        if node.tag in RAW_SKIP or (node.tag == "title" and not _top):
            return ""
        if not _top:
            label = node.attrs.get("aria-label", "").strip()
            if label:
                return f" {label} "
        if node.tag in ("img", "area"):
            return f" {node.attrs.get('alt', '')} "
        if node.tag == "br":
            return " "
        if node.tag == "input":
            if skip_controls:
                return ""
            t = _input_type(node)
            if t in ("submit", "reset", "button"):
                return f" {node.get('value') or t.capitalize()} "
            return f" {node.get('value', '')} " if not _top else ""
        if skip_controls and node.tag in ("select", "textarea") and not _top:
            return ""
        parts = [self.text_content(c, include_hidden, skip_controls, False) for c in node.children]
        sep = " " if node.tag in ("p", "div", "li", "td", "th", "tr", "option", "h1", "h2", "h3", "h4", "h5", "h6") else ""
        return sep + "".join(parts) + sep

    def labelledby(self, node: Node) -> str:
        ids = (node.attrs.get("aria-labelledby") or "").split()
        texts = []
        for i in ids:
            ref = self.by_id.get(i)
            if ref is None:
                continue
            texts.append(ref.attrs.get("aria-label", "").strip() or self.text_content(ref, include_hidden=True))
        return norm_space(" ".join(texts))

    def describedby(self, node: Node) -> str:
        ids = (node.attrs.get("aria-describedby") or "").split()
        texts = []
        for i in ids:
            ref = self.by_id.get(i)
            if ref is None:
                continue
            texts.append(ref.attrs.get("aria-label", "").strip() or self.text_content(ref, include_hidden=True))
        return norm_space(" ".join(texts))

    def accessible_name(self, node: Node, role: str) -> tuple[str, str]:
        """Return ``(name, source)``; source tells which rule produced it (useful for tests/docs)."""
        a = node.attrs
        if a.get("aria-labelledby"):
            name = self.labelledby(node)
            if name:
                return name, "aria-labelledby"
        if a.get("aria-label", "").strip():
            return norm_space(a["aria-label"]), "aria-label"
        tag = node.tag
        if tag in ("input", "select", "textarea", "meter", "progress", "output"):
            t = _input_type(node) if tag == "input" else ""
            if tag == "input" and t in ("submit", "reset", "button"):
                val = norm_space(a.get("value") or ("Submit" if t == "submit" else "Reset" if t == "reset" else ""))
                if val:
                    return val, "value"
            if tag == "input" and t == "image":
                if norm_space(a.get("alt")):
                    return norm_space(a.get("alt")), "alt"
                if norm_space(a.get("value")):
                    return norm_space(a.get("value")), "value"
                if norm_space(a.get("title")):
                    return norm_space(a.get("title")), "title"
                return "Submit", "alt"
            labels = list(self.labels_for.get(a.get("id", ""), [])) if a.get("id") else []
            wrapping = next((p for p in node.ancestors() if p.tag == "label"), None)
            if wrapping is not None and wrapping not in labels and (not wrapping.get("for") or wrapping.get("for") == a.get("id")):
                labels.append(wrapping)
            text = norm_space(" ".join(self.text_content(lbl, skip_controls=True) for lbl in labels))
            if text:
                return text, "label"
        elif tag in ("img", "area") and a.get("alt", "").strip():
            return norm_space(a["alt"]), "alt"
        elif tag == "optgroup" and a.get("label", "").strip():
            return norm_space(a["label"]), "label-attr"
        elif tag == "fieldset":
            legend = next((c for c in node.elements() if c.tag == "legend"), None)
            if legend is not None:
                text = norm_space(self.text_content(legend))
                if text:
                    return text, "legend"
        elif tag == "table":
            cap = next((c for c in node.elements() if c.tag == "caption"), None)
            if cap is not None:
                text = norm_space(self.text_content(cap))
                if text:
                    return text, "caption"
        elif tag == "figure":
            cap = next((c for c in node.elements() if c.tag == "figcaption"), None)
            if cap is not None:
                text = norm_space(self.text_content(cap))
                if text:
                    return text, "figcaption"
        elif tag == "dialog" or role == "dialog":
            for heading in node.iter():
                if re.fullmatch(r"h[1-6]", heading.tag) and not _is_hidden(heading):
                    text = norm_space(self.text_content(heading))
                    if text:
                        return text, "heading"
        elif tag == "form" and a.get("name"):
            pass  # forms get aria-label/labelledby/title only (below), name attr is a fallback at the end
        if role in NAME_FROM_CONTENT and tag not in ("select", "textarea", "input"):
            text = norm_space(self.text_content(node))
            if text:
                return text, "content"
        if a.get("title", "").strip():
            return norm_space(a["title"]), "title"
        if tag in ("input", "textarea") and a.get("placeholder", "").strip():
            return norm_space(a["placeholder"]), "placeholder"
        if tag == "form":
            for heading in node.iter():
                if re.fullmatch(r"h[1-6]|legend", heading.tag) and not _is_hidden(heading):
                    text = norm_space(self.text_content(heading))
                    if text:
                        return text, "heading"
            if a.get("name") or a.get("id"):
                return a.get("name") or a.get("id") or "", "name-attr"
        return "", ""


def implicit_role(node: Node) -> str:
    tag, a = node.tag, node.attrs
    if tag in ("a", "area"):
        return "link" if "href" in a else "generic"
    if tag == "input":
        t = _input_type(node)
        if t in ("submit", "reset", "button", "image", "file", "color"):
            return "button"
        if t == "checkbox":
            return "checkbox"
        if t == "radio":
            return "radio"
        if t == "range":
            return "slider"
        if t == "number":
            return "spinbutton"
        if t == "search":
            return "combobox" if a.get("list") else "searchbox"
        return "combobox" if a.get("list") else "textbox"
    if tag == "select":
        try:
            size = int(a.get("size") or 0)
        except ValueError:
            size = 0
        return "listbox" if "multiple" in a or size > 1 else "combobox"
    if re.fullmatch(r"h[1-6]", tag):
        return "heading"
    if tag == "img":
        return "none" if a.get("alt") == "" and not (a.get("aria-label") or a.get("aria-labelledby")) else "image"
    if tag == "svg":
        return "image" if (a.get("aria-label") or a.get("aria-labelledby") or a.get("role")) else "none"
    if tag in ("section", "article"):
        return "region" if (a.get("aria-label") or a.get("aria-labelledby") or a.get("title")) else "generic"
    if tag == "th":
        return "rowheader" if a.get("scope") == "row" else "columnheader"
    if tag == "summary":
        return "button"
    simple = {
        "button": "button", "textarea": "textbox", "option": "option", "optgroup": "group", "form": "form",
        "nav": "navigation", "main": "main", "header": "banner", "footer": "contentinfo", "aside": "complementary",
        "ul": "list", "ol": "list", "menu": "list", "dl": "list", "li": "listitem", "dt": "text", "dd": "text",
        "table": "table", "tr": "row", "td": "cell", "dialog": "dialog", "fieldset": "group", "details": "group",
        "progress": "progressbar", "meter": "progressbar", "output": "statusbar", "hr": "separator", "p": "text",
        "body": "document", "figure": "group", "caption": "text", "legend": "text", "figcaption": "text",
        "blockquote": "text", "pre": "text", "search": "search", "iframe": "document", "label": "generic",
    }
    return simple.get(tag, "generic")


def element_role(node: Node) -> tuple[str, str]:
    """``(canonical role, source role)`` honouring an explicit ``role`` attribute."""
    explicit = (node.get("role") or "").strip().lower().split()
    for r in explicit:  # first recognised token wins (ARIA fallback roles)
        if r in ARIA_ROLE_MAP:
            return ARIA_ROLE_MAP[r], r
    imp = implicit_role(node)
    return imp, node.tag if imp == "generic" else f"{node.tag}"


def _tri(value: str | None) -> Any:
    if value is None:
        return None
    v = value.strip().lower()
    if v == "true":
        return True
    if v == "false":
        return False
    if v == "mixed":
        return "mixed"
    return None


class HtmlConverter:
    def __init__(self, dom: Node, source: str = "") -> None:
        self.dom = dom
        self.doc = _Doc(dom)
        self.source = source
        self._autofocus_done = False

    # ------------------------------------------------------------------ states / values

    def states(self, node: Node, role: str) -> dict[str, Any]:
        a = node.attrs
        st: dict[str, Any] = {}
        disabled = "disabled" in a and node.tag in FORM_CONTROLS
        if not disabled and node.tag in FORM_CONTROLS:
            for anc in node.ancestors():
                if anc.tag == "fieldset" and "disabled" in anc.attrs:
                    legend = next((c for c in anc.elements() if c.tag == "legend"), None)
                    if legend is None or node not in list(legend.iter()):
                        disabled = True
                        break
        if _tri(a.get("aria-disabled")) is True:
            disabled = True
        if is_interactive(role) or role in ("textbox", "listbox", "combobox") or "tabindex" in a:
            st["enabled"] = not disabled
            st["focusable"] = not disabled and a.get("tabindex", "0").strip() != "-1"
        elif disabled:
            st["enabled"] = False
        if role in ("checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"):
            aria = _tri(a.get("aria-checked"))
            st["checked"] = aria if aria is not None else ("checked" in a)
        if role in ("option", "tab", "treeitem", "row", "cell", "listitem"):
            aria = _tri(a.get("aria-selected"))
            if aria is not None:
                st["selected"] = aria
            elif node.tag == "option":
                st["selected"] = "selected" in a
        exp = _tri(a.get("aria-expanded"))
        if exp is not None:
            st["expanded"] = exp
        elif node.tag == "summary" and node.parent is not None and node.parent.tag == "details":
            st["expanded"] = "open" in node.parent.attrs
        elif role == "combobox" and node.tag == "select":
            st["expanded"] = False
        pressed = _tri(a.get("aria-pressed"))
        if pressed is not None:
            st["pressed"] = pressed
        if "readonly" in a or _tri(a.get("aria-readonly")) is True:
            st["readonly"] = True
        if "required" in a or _tri(a.get("aria-required")) is True:
            st["required"] = True
        if _tri(a.get("aria-invalid")) is True:
            st["invalid"] = True
        if role == "listbox" and ("multiple" in a or _tri(a.get("aria-multiselectable")) is True):
            st["multiselectable"] = True
        if role == "dialog":
            st["modal"] = _tri(a.get("aria-modal")) is True
            if node.tag == "dialog":
                st["open"] = "open" in a
        if role == "heading":
            lvl = a.get("aria-level") or (node.tag[1] if re.fullmatch(r"h[1-6]", node.tag) else None)
            if lvl and str(lvl).isdigit():
                st["level"] = int(lvl)
        if node.tag == "textarea" or _tri(a.get("aria-multiline")) is True:
            st["multiline"] = True
        if node.tag == "input" and _input_type(node) == "password":
            st["protected"] = True
        if "autofocus" in a and not self._autofocus_done:
            st["focused"] = True
            self._autofocus_done = True
        if a.get("aria-current") and a.get("aria-current") != "false":
            st["current"] = a["aria-current"]
        return st

    def value(self, node: Node, role: str) -> str | None:
        a = node.attrs
        if node.tag == "input" and role in ("textbox", "searchbox", "combobox", "spinbutton", "slider"):
            return a.get("value", "")
        if node.tag == "textarea":
            return "".join(c for c in node.children if isinstance(c, str)).strip("\n")
        if node.tag == "select":
            opts = [o for o in node.iter() if o.tag == "option"]
            chosen = [o for o in opts if "selected" in o.attrs] or opts[:1]
            if role == "listbox" and "multiple" in a:
                chosen = [o for o in opts if "selected" in o.attrs]
            return ", ".join(norm_space(self.doc.text_content(o)) for o in chosen)
        if node.tag in ("progress", "meter"):
            return a.get("value")
        if a.get("aria-valuenow") is not None:
            return a.get("aria-valuetext") or a["aria-valuenow"]
        return None

    def attrs_for(self, node: Node, role: str) -> dict[str, Any]:
        a = node.attrs
        out: dict[str, Any] = {"tag": node.tag}
        if a.get("id"):
            out["id"] = a["id"]
        if a.get("name") and node.tag in ("input", "select", "textarea", "button", "form", "iframe", "a"):
            out["field"] = a["name"]
        for k in KEEP_ATTRS:
            if k in a and a[k] != "" and not (k == "type" and node.tag not in ("input", "button")):
                out[k] = a[k]
        for k in TEST_ID_ATTRS:
            if a.get(k):
                out[k] = a[k]
        if node.tag == "input" and "type" not in out:
            out["type"] = "text"
        if node.tag == "option" and "value" in a:
            out["value"] = a["value"]
        if node.tag in ("select", "input") and role in ("combobox", "listbox"):
            opts = [norm_space(self.doc.text_content(o)) for o in node.iter()
                    if o.tag == "option" and not _is_hidden(o) and not ("value" in o.attrs and o.attrs["value"] == "")]
            if node.tag == "input" and a.get("list") in self.doc.by_id:
                dl = self.doc.by_id[a["list"]]
                opts = [val for o in dl.iter() if o.tag == "option" and (val := norm_space(o.get("value") or self.doc.text_content(o)))]
            out["options"] = [o for o in opts if o]
        if a.get("aria-controls"):
            out["controls"] = a["aria-controls"]
        if a.get("aria-haspopup"):
            out["haspopup"] = a["aria-haspopup"]
        if role == "form":
            out["fields"] = sum(1 for n in node.iter() if n.tag in ("input", "select", "textarea") and not _is_hidden(n))
        if node.tag == "button":
            out["type"] = (a.get("type") or "submit").lower()
        form = next((p for p in node.ancestors() if p.tag == "form"), None)
        if form is not None and node.tag in ("input", "select", "textarea", "button"):
            out["form"] = form.get("id") or form.get("name") or ""
        return out

    # ------------------------------------------------------------------ conversion

    def convert(self, node: Node, in_label: bool = False) -> list[Element]:
        if _is_hidden(node):
            return []
        role, src = element_role(node)
        children: list[Element] = []
        child_in_label = in_label or (node.tag == "label" and self._labels_a_control(node))
        loose_ok = (not child_in_label and role not in NAME_FROM_CONTENT
                    and role not in VALUE_ROLES and node.tag not in ("select", "textarea", "svg"))
        for c in node.children:
            if isinstance(c, str):
                if loose_ok and c.strip():
                    children.append(Element(role="text", name=norm_space(c), source_role="#text", attrs={"tag": "#text"}))
                continue
            if node.tag == "svg":
                continue
            children.extend(self.convert(c, in_label=child_in_label))
        children = _merge_text(children)
        if role in ("generic", "none"):
            # transparent wrapper: hoist the children (keep test ids on interactive descendants only)
            return children
        if in_label and role == "text":
            return children
        name, name_src = self.doc.accessible_name(node, role)
        if role == "text" and not name:
            return children
        if role == "text" and children and all(ch.role == "text" for ch in children):
            children = []
        if role == "text" and children and not norm_space(self._own_text(node)):
            return children  # e.g. <p><button>…</button></p>: the paragraph adds nothing
        el = Element(role=role, name=name, source_role=src)
        testid = next((node.attrs[k] for k in TEST_ID_ATTRS if node.attrs.get(k)), "")
        el.automation_id = testid or node.attrs.get("id", "")
        el.class_name = node.attrs.get("class", "")
        el.value = self.value(node, role)
        el.states = self.states(node, role)
        el.actions = default_actions(role, el.states)
        el.attrs = self.attrs_for(node, role)
        if name_src:
            el.attrs["name_from"] = name_src
        desc = self.doc.describedby(node)
        if not desc and node.attrs.get("title") and name_src != "title":
            desc = norm_space(node.attrs["title"])
        el.description = desc
        if name_src in ("legend", "caption", "figcaption") and children and children[0].role == "text" and children[0].name == name:
            children = children[1:]
        # a heading/link/button's content is already its name: drop duplicate pure-text children
        if role in NAME_FROM_CONTENT:
            children = [ch for ch in children if not (ch.role == "text" and ch.attrs.get("tag") == "#text")]
        el.children = children
        return [el]

    def _own_text(self, node: Node | str) -> str:
        """Text of *node* excluding descendants that become elements of their own."""
        if isinstance(node, str):
            return node
        if node is not None and _is_hidden(node):
            return ""
        parts = []
        for c in node.children:
            if isinstance(c, str):
                parts.append(c)
            elif element_role(c)[0] in ("generic", "none", "text") and c.tag not in ("button", "a", "input", "select", "textarea", "img"):
                parts.append(" " + self._own_text(c) + " ")
        return "".join(parts)

    def _labels_a_control(self, label: Node) -> bool:
        target = self.doc.by_id.get(label.attrs.get("for", ""))
        if target is not None and target.tag in ("input", "select", "textarea", "meter", "progress", "output"):
            return True
        return any(n.tag in ("input", "select", "textarea") for n in label.iter() if n is not label)

    def tree(self) -> UITree:
        html = next((n for n in self.dom.elements() if n.tag == "html"), self.dom)
        body = next((n for n in html.iter() if n.tag == "body"), None)
        title_node = next((n for n in self.dom.iter() if n.tag == "title"), None)
        title = norm_space(self.doc.text_content(title_node, include_hidden=True)) if title_node is not None else ""
        if body is not None:
            root_children = [c for c in body.children]
        else:
            root_children = [c for c in html.children if not (isinstance(c, Node) and c.tag == "head")]
        children: list[Element] = []
        for c in root_children:
            if isinstance(c, str):
                if c.strip():
                    children.append(Element(role="text", name=norm_space(c), source_role="#text", attrs={"tag": "#text"}))
            else:
                children.extend(self.convert(c))
        if not title:
            h1 = next((el for c in children for el in c.iter() if el.role == "heading"), None)
            title = h1.name if h1 else ""
        root = Element(role="document", name=title, source_role="html", children=_merge_text(children),
                       attrs={"tag": "body", **({"lang": html.attrs["lang"]} if html.attrs.get("lang") else {})},
                       states={"enabled": True})
        return UITree(root=root, platform="web", source=self.source, title=title)


def _merge_text(items: list[Element]) -> list[Element]:
    out: list[Element] = []
    for el in items:
        if (out and el.role == "text" and out[-1].role == "text" and el.attrs.get("tag") == "#text"
                and out[-1].attrs.get("tag") == "#text"):
            out[-1].name = norm_space(out[-1].name + " " + el.name)
        else:
            out.append(el)
    return out


def html_to_tree(html: str, source: str = "") -> UITree:
    """Parse an HTML document into a :class:`UITree`."""
    return HtmlConverter(parse_dom(html.lstrip("\ufeff")), source).tree()


def load_html(path: str | Path) -> UITree:
    p = Path(path)
    return html_to_tree(p.read_text(encoding="utf-8-sig", errors="replace"), source=str(p))


def accessible_name_of(html: str, element_id: str) -> str:
    """Convenience for tests/docs: the accessible name of the element with ``id``."""
    dom = parse_dom(html)
    doc = _Doc(dom)
    node = doc.by_id[element_id]
    role, _ = element_role(node)
    return doc.accessible_name(node, role)[0]
