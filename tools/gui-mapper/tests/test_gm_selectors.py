from __future__ import annotations

import pytest

from gui_mapper.adapters.html import html_to_tree
from gui_mapper.model import Element, UITree
from gui_mapper.selectors import (
    SelectorError,
    best_selector,
    format_id,
    generate_selectors,
    is_stable_id,
    parse_selector,
    quote,
    resolve,
    resolve_one,
    selector_report,
)

PAGE = """
<form id="login" aria-label="Login">
  <label for="u">User</label><input id="u" name="user">
  <input id="ember123" aria-label="Password" type="password">
  <button>OK</button><button>Cancel</button>
</form>
<form aria-label="Search">
  <input aria-label="Query" placeholder="Find…" name="q"><button>OK</button>
</form>
<ul aria-label="Results"><li><a href="/1">Result</a></li><li><a href="/2">Result</a></li><li><a href="/3">Other "quoted" one</a></li></ul>
<button disabled>Later</button><input type="checkbox" checked aria-label="Agree">
"""


@pytest.fixture
def tree() -> UITree:
    return html_to_tree(PAGE)


def names(hits):
    return [e.name for _, e in hits]


def test_parse_selector_structure():
    s = parse_selector('form[name="Login"] > button[name^=O i]:nth(0):enabled')
    assert len(s.steps) == 2 and s.steps[1].combinator == ">"
    b = s.steps[1]
    assert b.role == "button" and b.nth == 0 and b.pseudos == ["enabled"]
    assert b.predicates[0].op == "^=" and b.predicates[0].value == "O" and b.predicates[0].ignore_case
    s = parse_selector("#'odd id'")
    assert s.steps[0].ident == "odd id"
    assert parse_selector("/0/3/1").index_path == (0, 3, 1)
    assert parse_selector("/").index_path == ()
    assert parse_selector('*[name="x \\" y"]').steps[0].predicates[0].value == 'x " y'
    assert parse_selector("[href]").steps[0].predicates[0].op is None


@pytest.mark.parametrize("bad", ["", "  ", "> button", "button[name=", 'button[name="x"', "button:nope", "button:nth(x)",
                                 "/a/b", "/-1", "//0", "button[name='x']junk", "#", "button!"])
def test_parse_errors(bad):
    with pytest.raises(SelectorError):
        parse_selector(bad)


def test_resolve_basics(tree):
    assert names(resolve(tree, "#u")) == ["User"]
    assert names(resolve(tree, 'button[name="OK"]')) == ["OK", "OK"]
    assert names(resolve(tree, 'form[name="Search"] button[name="OK"]')) == ["OK"]
    assert names(resolve(tree, 'form[name="Login"] > button')) == ["OK", "Cancel"]
    assert resolve(tree, 'list > link') == []  # links are inside list items, not direct children
    assert names(resolve(tree, "list > listitem > link")) == ["Result", "Result", 'Other "quoted" one']
    assert names(resolve(tree, 'link[name="Result"]:nth(1)')) == ["Result"]
    assert resolve(tree, 'link[name="Result"]:nth(1)')[0][1].attrs["href"] == "/2"
    assert resolve(tree, 'link:nth(-1)')[0][1].attrs["href"] == "/3"
    assert resolve(tree, "link:nth(7)") == []
    assert names(resolve(tree, "button:disabled")) == ["Later"]
    assert names(resolve(tree, "checkbox:checked")) == ["Agree"]
    assert len(resolve(tree, "*:interactive")) == 11
    assert len(resolve(tree, "*")) == tree.count()


def test_resolve_operators(tree):
    assert names(resolve(tree, 'link[name*="quoted"]')) == ['Other "quoted" one']
    assert names(resolve(tree, 'link[name$="one"]')) == ['Other "quoted" one']
    assert names(resolve(tree, 'button[name!="OK"]')) == ["Cancel", "Later"]
    assert names(resolve(tree, 'button[name~="^(OK|Later)$"]')) == ["OK", "OK", "Later"]
    assert names(resolve(tree, 'button[name="cancel" i]')) == ["Cancel"]
    assert names(resolve(tree, 'textbox[field="q"]')) == ["Query"]
    assert names(resolve(tree, 'textbox[placeholder^="Find"]')) == ["Query"]
    assert names(resolve(tree, "textbox[protected=true]")) == ["Password"]
    assert names(resolve(tree, "link[href=/2]")) == ["Result"]
    with pytest.raises(SelectorError):
        resolve(tree, 'button[name~="("]')


def test_index_path(tree):
    path, el = resolve(tree, "#u")[0]
    sel = "/" + "/".join(map(str, path))
    assert resolve(tree, sel)[0][1] is el
    assert resolve(tree, "/99") == []
    assert resolve_one(tree, 'button[name="OK"]') is None and resolve_one(tree, "#u").name == "User"


def test_generated_selectors_ranking(tree):
    user = resolve_one(tree, "#u")
    cands = generate_selectors(tree, user)
    assert cands[0].selector == "#u" and cands[0].kind == "automation_id" and cands[0].score == 100
    assert cands[-1].kind == "index_path"
    pw = resolve_one(tree, 'textbox[name="Password"]')
    pc = generate_selectors(tree, pw)
    assert pc[0].selector == 'textbox[name="Password"]'  # auto-generated id is demoted
    assert any(c.selector == "#ember123" and c.score < 50 for c in pc)
    ok_search = resolve(tree, 'form[name="Search"] button')[0][1]
    assert best_selector(tree, ok_search) == 'form[name="Search"] button[name="OK"]'
    second = resolve(tree, 'link[name="Result"]:nth(1)')[0][1]
    s = generate_selectors(tree, second)
    assert s[0].selector == 'link[href="/2"]'
    quoted = resolve(tree, 'link[name*="quoted"]')[0][1]
    assert best_selector(tree, quoted) == 'link[name="Other \\"quoted\\" one"]'


def test_round_trip_every_element_of_every_example(examples_dir):
    from gui_mapper.loader import load_tree

    files = sorted(examples_dir.rglob("*.html")) + sorted((examples_dir / "desktop").glob("*.json"))
    for f in files:
        t = load_tree(f)
        for path, el in t.walk():
            for cand in generate_selectors(t, path, limit=3):
                hits = resolve(t, cand.selector)
                assert len(hits) == 1 and hits[0][0] == path, (f.name, cand.selector, el.label())


def test_selector_report(tree):
    rows = selector_report(tree)
    assert len(rows) == 11 and all(r["candidates"][-1]["kind"] == "index_path" for r in rows)
    assert len(selector_report(tree, interactive_only=False)) == tree.count()


def test_stable_ids_and_formatting():
    for good in ("email", "save-btn", "user_name", "MainForm.Submit"):
        assert is_stable_id(good), good
    for bad in ("", "123", "ember1234", ":r1a:", "a1b2c3d4e5f6", "react-select-3-input", "item-1234567", "__next",
                "550e8400-e29b-41d4-a716-446655440000", "mui-12"):
        assert not is_stable_id(bad), bad
    assert is_stable_id("15", "windows-uia") and is_stable_id("15", "uia") and not is_stable_id("15", "web")
    assert format_id("ok") == "#ok" and format_id("has space") == '#"has space"'
    assert quote('a"b\\c') == '"a\\"b\\\\c"'
    assert parse_selector('button[name="ok" i\t]').steps[0].predicates[0].ignore_case is True


def test_errors_for_foreign_elements(tree):
    with pytest.raises(SelectorError):
        generate_selectors(tree, Element("button", "not in tree"))
    with pytest.raises(SelectorError):
        generate_selectors(tree, (99,))


def test_best_selector_matches_full_generation_and_respects_limit_1():
    t = html_to_tree('<form aria-label="Search"><a id="ember123" href="/go">More</a></form><a href="/other">More</a>')
    a = resolve_one(t, "#ember123")
    assert best_selector(t, a) == generate_selectors(t, a, limit=5)[0].selector == 'form[name="Search"] link[name="More"]'
    assert len(generate_selectors(t, a, limit=1)) == 1
