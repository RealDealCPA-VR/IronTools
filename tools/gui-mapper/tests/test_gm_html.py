from __future__ import annotations

import pytest

from gui_mapper.adapters.html import accessible_name_of, html_to_tree, parse_dom
from gui_mapper.model import Element


def only(html: str, role: str) -> Element:
    els = [e for e in html_to_tree(html).iter() if e.role == role]
    assert len(els) == 1, [e.label() for e in els]
    return els[0]


def roles(html: str) -> list[str]:
    return [e.role for e in html_to_tree(html).iter()][1:]


# ----------------------------------------------------------------------------- accessible names


@pytest.mark.parametrize("html,el_id,expected", [
    ('<span id="a">Billing</span><span id="b">address</span><input id="x" aria-labelledby="a b" aria-label="ignored">', "x", "Billing address"),
    ('<div id="h" hidden>Hidden label</div><input id="x" aria-labelledby="h">', "x", "Hidden label"),
    ('<input id="x" aria-label="  Search   the site ">', "x", "Search the site"),
    ('<label for="x">Email</label><input id="x" placeholder="you@x" title="t">', "x", "Email"),
    ('<label>Name <input id="x"></label>', "x", "Name"),
    ('<label for="x">First</label><label for="x">Second</label><input id="x">', "x", "First Second"),
    ('<label>Country <select id="x"><option>United States</option></select></label>', "x", "Country"),
    ('<input id="x" title="Tooltip name" placeholder="ph">', "x", "Tooltip name"),
    ('<input id="x" placeholder="Search…">', "x", "Search…"),
    ('<input id="x" type="submit">', "x", "Submit"),
    ('<input id="x" type="reset">', "x", "Reset"),
    ('<input id="x" type="button" value="Go">', "x", "Go"),
    ('<input id="x" type="image" alt="Send" src="s.png">', "x", "Send"),
    ('<img id="x" src="a.png" alt="Company logo">', "x", "Company logo"),
    ('<button id="x">  Save <b>all</b>  </button>', "x", "Save all"),
    ('<button id="x"><img src="t.png" alt="Trash"></button>', "x", "Trash"),
    ('<button id="x"><span aria-label="Close dialog">×</span></button>', "x", "Close dialog"),
    ('<button id="x"><span aria-hidden="true">★</span> Star</button>', "x", "Star"),
    ('<a id="x" href="/a">Read <span style="display:none">secret</span>more</a>', "x", "Read more"),
    ('<fieldset id="x"><legend>Shipping</legend><input></fieldset>', "x", "Shipping"),
    ('<table id="x"><caption>Q3 results</caption><tr><td>1</td></tr></table>', "x", "Q3 results"),
    ('<figure id="x"><img alt=""><figcaption>A chart</figcaption></figure>', "x", "A chart"),
    ('<dialog id="x" open><h2>Delete file?</h2><button>OK</button></dialog>', "x", "Delete file?"),
    ('<div id="x" role="button" title="Refresh"></div>', "x", "Refresh"),
    ('<h2 id="x">Section <br>title</h2>', "x", "Section title"),
    ('<form id="x"><h2>Contact us</h2><input></form>', "x", "Contact us"),
    ('<form id="x" name="search-form"><input></form>', "x", "search-form"),
    ('<input id="x" type="button" title="Go">', "x", "Go"),
    ('<input id="x" type="image" title="Send" src="s.png">', "x", "Send"),
    ('<span id="a" aria-label="   ">Fallback</span><input id="x" aria-labelledby="a">', "x", "Fallback"),
    ('<label for="other">Wrong <input id="x" title="Right"></label>', "x", "Right"),
    ('<fieldset id="x" title="Box"><legend></legend><input></fieldset>', "x", "Box"),
    ('<dialog id="x" open><h2 hidden>Secret</h2><h2>Visible</h2></dialog>', "x", "Visible"),
])
def test_accessible_name(html, el_id, expected):
    assert accessible_name_of(html, el_id) == expected


def test_name_sources_are_recorded():
    t = html_to_tree('<label for="e">Email</label><input id="e"><button aria-label="Go">→</button><input id="p" placeholder="Phone">')
    srcs = {e.name: e.attrs.get("name_from") for e in t.iter() if e.role in ("textbox", "button")}
    assert srcs == {"Email": "label", "Go": "aria-label", "Phone": "placeholder"}


# ----------------------------------------------------------------------------- roles


@pytest.mark.parametrize("html,expected", [
    ('<a href="/x">x</a>', "link"), ("<a>anchor</a>", None), ("<button>b</button>", "button"),
    ('<input type="checkbox">', "checkbox"), ('<input type="radio">', "radio"), ('<input type="range">', "slider"),
    ('<input type="number">', "spinbutton"), ('<input type="search">', "searchbox"), ('<input type="email">', "textbox"),
    ('<input>', "textbox"), ('<input type="submit">', "button"), ('<input type="file">', "button"),
    ('<input list="l"><datalist id="l"><option value="a"></datalist>', "combobox"),
    ("<select><option>a</select>", "combobox"), ("<select multiple><option>a</select>", "listbox"),
    ('<select size="4"><option>a</select>', "listbox"), ("<textarea></textarea>", "textbox"), ("<h3>t</h3>", "heading"),
    ('<img src="a" alt="pic">', "image"), ('<img src="a" alt="">', None), ("<nav><a href=x>x</a></nav>", "navigation"),
    ("<main>m</main>", "main"), ("<header>h</header>", "banner"), ("<footer>f</footer>", "contentinfo"),
    ("<aside>a</aside>", "complementary"), ('<section aria-label="S">s</section>', "region"), ("<section>s</section>", None),
    ("<ul><li>a</li></ul>", "list"), ("<table><tr><td>a</td></tr></table>", "table"), ("<dialog open>d</dialog>", "dialog"),
    ("<fieldset><input></fieldset>", "group"), ("<details><summary>More</summary>x</details>", "group"),
    ("<progress value=3 max=10></progress>", "progressbar"), ("<hr>", "separator"), ("<p>para</p>", "text"),
    ('<div role="tab">t</div>', "tab"), ('<span role="checkbox" aria-checked="true">c</span>', "checkbox"),
    ('<div role="nonsense button">b</div>', "button"), ('<div role="img" aria-label="x"></div>', "image"),
    ('<ul role="menu"><li role="menuitem">Copy</li></ul>', "menu"),
])
def test_roles(html, expected):
    rs = roles(html)
    if expected is None:
        assert all(r == "text" for r in rs), rs
    else:
        assert rs[0] == expected, rs


def test_th_scope_and_summary():
    t = html_to_tree('<table><tr><th>Col</th><th scope="row">Row</th></tr></table><details open><summary>More</summary></details>')
    rs = [e.role for e in t.iter()]
    assert "columnheader" in rs and "rowheader" in rs
    summary = next(e for e in t.iter() if e.name == "More")
    assert summary.role == "button" and summary.states["expanded"] is True


# ----------------------------------------------------------------------------- hidden content


def test_hidden_content_is_pruned():
    html = """<div hidden><button>h1</button></div><div aria-hidden="true"><button>h2</button></div>
    <div style="display: none"><button>h3</button></div><div style="visibility:hidden"><button>h4</button></div>
    <div style="display:\n  none !important"><button>h4b</button></div>
    <div style="--display:none"><button>custom-prop-ok</button></div>
    <input type="hidden" name="csrf"><script>var b = "<button>h5</button>";</script><style>button{}</style>
    <template><template><button>h6a</button></template><template/><button>h6b</button></template>
    <noscript><button>h7</button></noscript><button>visible</button>"""
    names = [e.name for e in html_to_tree(html).iter() if e.role == "button"]
    assert names == ["custom-prop-ok", "visible"]


# ----------------------------------------------------------------------------- states and values


def test_states():
    html = """
    <fieldset disabled><legend>L</legend><input id="in-disabled-fieldset"></fieldset>
    <button disabled>Off</button><button aria-disabled="true">AriaOff</button>
    <input type="checkbox" checked aria-label="c1"><div role="checkbox" aria-checked="mixed" aria-label="c2"></div>
    <select aria-label="s"><option>a</option><option selected>b</option></select>
    <button aria-pressed="true">Bold</button><button aria-expanded="false">Menu</button>
    <input aria-label="req" required readonly aria-invalid="true">
    <h4>Heading</h4><div role="heading" aria-level="2">Aria heading</div>
    <textarea aria-label="t"></textarea><input type="password" aria-label="pw" autofocus><input aria-label="second" autofocus>
    <select multiple aria-label="multi"><option selected>x</option><option selected>y</option><option>z</option></select>
    <dialog open aria-modal="true" aria-label="dlg"></dialog><a href="/" aria-current="page">Home</a>
    """
    t = html_to_tree(html)
    by = {e.name or e.automation_id: e for e in t.iter()}
    assert by["in-disabled-fieldset"].states["enabled"] is False
    assert by["Off"].states["enabled"] is False and by["AriaOff"].states["enabled"] is False
    assert by["c1"].states["checked"] is True and by["c2"].states["checked"] == "mixed"
    assert by["s"].value == "b" and [o.states["selected"] for o in by["s"].children] == [False, True]
    assert by["s"].attrs["options"] == ["a", "b"]
    assert by["Bold"].states["pressed"] is True and "toggle" in by["Bold"].actions
    assert by["Menu"].states["expanded"] is False
    st = by["req"].states
    assert st["required"] and st["readonly"] and st["invalid"]
    assert by["Heading"].states["level"] == 4 and by["Aria heading"].states["level"] == 2
    assert by["t"].states["multiline"] is True
    assert by["pw"].states["protected"] is True and by["pw"].states["focused"] is True
    assert "focused" not in by["second"].states  # only the first autofocus wins
    assert by["multi"].role == "listbox" and by["multi"].states["multiselectable"] and by["multi"].value == "x, y"
    assert by["dlg"].states["modal"] is True and by["dlg"].states["open"] is True
    assert by["Home"].states["current"] == "page"


def test_values_and_attrs():
    t = html_to_tree("""<form id="f" name="signup"><input id="e" name="email" type="email" value="a@b.c" placeholder="mail"
      autocomplete="email" maxlength="80" data-testid="email-input"><textarea id="ta">
Line one</textarea><input type="range" id="r" min="0" max="10" value="3"><progress id="p" value="30" max="100"></progress>
      <select id="s"><option value="">Pick…</option><option value="a">A</option></select></form>""")
    by = {e.attrs.get("id"): e for e in t.iter()}
    e = by["e"]
    assert e.automation_id == "email-input"  # test ids win over ids
    assert e.value == "a@b.c" and e.attrs["field"] == "email" and e.attrs["type"] == "email" and e.attrs["form"] == "f"
    assert e.attrs["placeholder"] == "mail" and e.attrs["maxlength"] == "80" and e.attrs["autocomplete"] == "email"
    assert by["ta"].value == "Line one"
    assert by["r"].value == "3" and by["r"].attrs["min"] == "0"
    assert by["p"].value == "30"
    assert by["s"].attrs["options"] == ["A"]  # empty-value placeholder options are not real choices
    assert by["f"].role == "form" and by["f"].attrs["fields"] == 4  # input, textarea, range, select


# ----------------------------------------------------------------------------- DOM building and text


def test_tolerant_dom():
    dom = parse_dom("<ul><li>one<li>two</ul><p>a<p>b<div>c</div></span></b><select><option>x<option>y</select><br/><img src=a>")
    tags = [n.tag for n in dom.iter()][1:]
    assert tags.count("li") == 2 and tags.count("p") == 2 and tags.count("option") == 2
    ul = next(n for n in dom.iter() if n.tag == "ul")
    assert [c.tag for c in ul.elements()] == ["li", "li"]


def test_text_handling():
    t = html_to_tree("<main>Hello <b>big</b> world<p><button>Only a button</button></p><p>Text with <a href=x>a link</a></p></main>")
    main = t.root.children[0]
    assert [e.role for e in main.children] == ["text", "button", "text"]
    assert main.children[0].name == "Hello big world"
    assert main.children[2].name == "Text with a link" and main.children[2].children[0].role == "link"


def test_labels_do_not_duplicate_as_text():
    t = html_to_tree(
        '<label for="a"><span>Alpha</span></label><input id="a">'
        '<label><input type="checkbox"> <span>Beta</span> <a href="/t">Terms</a></label><label>Loose</label>'
    )
    texts = [e.name for e in t.iter() if e.role == "text"]
    assert texts == ["Loose"]
    assert any(e.role == "link" and e.name == "Terms" for e in t.iter())


def test_bom_empty_and_aria_labelledby_images(tmp_path):
    from gui_mapper.adapters.html import load_html

    assert html_to_tree("").root.role == "document" and html_to_tree("").root.children == []
    p = tmp_path / "bom.html"
    p.write_bytes(b"\xef\xbb\xbf<!DOCTYPE html><title>Caf\xc3\xa9</title><button>Save</button>")
    t = load_html(p)
    assert [(c.role, c.name) for c in t.root.children] == [("button", "Save")]
    t2 = html_to_tree('<span id="l">Logo</span><img alt="" aria-labelledby="l"><svg aria-labelledby="l"></svg>'
                      '<select><option hidden>Secret</option><option>Shown</option></select>'
                      '<input type="email" type="text" aria-label="Mail">')
    assert [e.role for e in t2.iter() if e.name == "Logo"] == ["text", "image", "image"]
    sel = next(e for e in t2.iter() if e.role == "combobox")
    assert sel.attrs["options"] == ["Shown"]
    mail = next(e for e in t2.iter() if e.name == "Mail")
    assert mail.attrs["type"] == "email"  # HTML5: first duplicate attribute wins


def test_title_and_lang():
    t = html_to_tree("<html lang='de'><head><title> My  Page </title></head><body><h1>H</h1></body></html>")
    assert t.title == "My Page" and t.root.name == "My Page" and t.root.attrs["lang"] == "de" and t.platform == "web"
    t2 = html_to_tree("<h1>Only heading</h1>")
    assert t2.title == "Only heading"


def test_example_pages(load_example):
    login = load_example("web/login.html")
    assert login.title.startswith("Acme Portal")
    form = next(e for e in login.iter() if e.role == "form")
    assert form.name == "Sign in" and form.automation_id == "login-form"
    assert [e.name for e in form.children if e.role == "textbox"] == ["Email address", "Password"]
    assert not any(e.name == "Wrong email or password." for e in login.iter())  # hidden alert
    settings = load_example("web/settings.html")
    assert next(e for e in settings.iter() if e.role == "tablist").name == "Settings sections"
    tz = next(e for e in settings.iter() if e.automation_id == "timezone")
    assert [g.name for g in tz.children] == ["Europe", "America"]
    invoice = load_example("web/invoice.html")
    cust = next(e for e in invoice.iter() if e.automation_id == "customer")
    assert cust.role == "combobox" and cust.attrs["options"] == ["Babbage & Co", "Difference Engines Ltd"]
