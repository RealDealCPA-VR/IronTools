from __future__ import annotations

import copy
import json

import pytest

from gui_mapper.adapters.html import html_to_tree
from gui_mapper.graph import (
    action_label,
    build_graph,
    fingerprint,
    jaccard,
    load_session,
    render_graph,
    screen_name,
    screen_tokens,
    session_from_doc,
    session_from_irontrace,
)
from gui_mapper.uidiff import diff_trees, render_diff


# ----------------------------------------------------------------------------- fingerprints


def test_fingerprint_ignores_values_and_counters():
    a = html_to_tree('<title>Inbox (3)</title><input aria-label="Search" value="">')
    b = html_to_tree('<title>Inbox (12)</title><input aria-label="Search" value="typed text">')
    c = html_to_tree('<title>Inbox (3)</title><input aria-label="Search"><button>Compose</button>')
    assert fingerprint(a) != fingerprint(c)
    assert screen_tokens(a) <= screen_tokens(c)
    assert "title:Inbox (#)" in screen_tokens(a)  # counters in titles do not split screens
    a2 = html_to_tree('<title>Inbox (3)</title><input aria-label="Search" value="x">')
    assert fingerprint(a) == fingerprint(a2)
    d1 = html_to_tree('<h1>Order 1234</h1><button>Pay</button>')
    d2 = html_to_tree('<h1>Order 5678</h1><button>Pay</button>')
    assert fingerprint(d1) == fingerprint(d2)
    assert jaccard(set(), set()) == 1.0 and jaccard({"a"}, {"b"}) == 0.0
    assert fingerprint(b) == fingerprint(a)


def test_screen_name():
    assert screen_name(html_to_tree("<title>T</title>")) == "T"
    assert screen_name(html_to_tree("<h2>Heading</h2>")) == "Heading"
    modal = html_to_tree('<title>App</title><dialog open aria-modal="true"><h2>Confirm</h2></dialog>')
    assert screen_name(modal) == "Confirm"
    from gui_mapper.adapters.uia import parse_uia

    uia_modal = parse_uia({"platform": "windows-uia", "root": {"ControlType": "ControlType.Window", "Name": "App", "Children": [
        {"ControlType": "ControlType.Window", "Name": "Save Changes", "IsModal": True, "ClassName": "#32770"}]}})
    assert screen_name(uia_modal) == "Save Changes"


# ----------------------------------------------------------------------------- sessions and graphs


def test_example_session_graph(examples_dir):
    steps = load_session(examples_dir / "session" / "acme-session.json")
    assert len(steps) == 10 and steps[-1].action is None
    g = build_graph(steps)
    names = {n["name"] for n in g.nodes.values()}
    assert names == {"Acme Portal – Sign in", "Acme Portal – Dashboard", "Acme Portal – Settings", "Acme Portal – New invoice"}
    assert g.start == "s0" and g.nodes["s0"]["visits"] == 3 and g.nodes["s1"]["visits"] == 3
    edges = {(e["from"], e["to"], e["action"]): e for e in g.to_dict()["edges"]}
    assert ("s0", "s1", "click Sign in") in edges and ("s0", "s0", "type email") in edges
    assert ("s2", "s1", "open Dashboard") in edges and ("s3", "s1", "click Send invoice") in edges
    assert edges[("s0", "s1", "click Sign in")]["selector"] == "#login-submit"
    path = g.shortest_path("Sign in", "New invoice")
    assert [e["action"] for e in path] == ["click Sign in", "click New invoice"]
    assert g.shortest_path("Settings", "Settings") == []
    assert g.shortest_path("New invoice", "Sign in") is None  # no recorded way back to the login screen
    with pytest.raises(KeyError):
        g.node_for("Acme Portal")  # ambiguous
    with pytest.raises(KeyError):
        g.node_for("nowhere")
    assert g.node_for(g.nodes["s2"]["fingerprint"][:6]) == "s2"
    mm = g.to_mermaid()
    assert mm.startswith("flowchart LR") and 's0["Acme Portal – Sign in"]' in mm and '-->|"click Sign in"| s1' in mm
    assert "4 screens" in render_graph(g)


def test_edge_counts_and_merge():
    login = {"html": "<title>Login</title><input aria-label='User'><button>Go</button>"}
    home = {"html": "<title>Home</title><a href='/out'>Logout</a>"}
    home_banner = {"html": "<title>Home</title><a href='/out'>Logout</a><div role='alert'>Saved</div>"}
    doc = {"steps": [
        {"screen": login, "action": {"kind": "click", "selector": "button"}},
        {"screen": home, "action": {"kind": "click", "selector": "link", "label": "logout"}},
        {"screen": login, "action": {"kind": "click", "selector": "button"}},
        {"screen": home_banner},
    ]}
    steps = session_from_doc(doc)
    g = build_graph(steps)
    assert len(g.nodes) == 3
    names = sorted(n["name"] for n in g.nodes.values())
    assert names == ["Home", "Home (2)", "Login"]
    merged = build_graph(steps, merge_threshold=0.6)
    assert len(merged.nodes) == 2
    e = next(e for e in merged.edges.values() if e["action"] == "click button")
    assert e["count"] == 2
    assert action_label({"kind": "set_text", "selector": "#q", "text": "hi"}) == "set_text #q = 'hi'"
    with pytest.raises(ValueError):
        session_from_doc({"nope": 1})


def test_irontrace_session(examples_dir):
    steps = load_session(examples_dir / "session" / "acme-run.irontrace.jsonl")
    assert len(steps) == 3
    assert steps[0].action["kind"] == "click" and steps[0].action["selector"] == "#login-submit"
    assert steps[1].action["selector"] == 'link[name="Settings"]' and steps[2].action is None
    g = build_graph(steps)
    assert len(g.nodes) == 3 and len(g.edges) == 2


def test_irontrace_inline_screens():
    events = [
        {"v": 1, "run_id": "r", "seq": 0, "ts": 0, "type": "run_start", "data": {"goal": "g", "agent": "a", "inputs": {}}},
        {"v": 1, "run_id": "r", "seq": 1, "ts": 1, "type": "observation", "data": {"source": "ui", "content": {"html": "<title>A</title><button>Next</button>"}}},
        {"v": 1, "run_id": "r", "seq": 2, "ts": 2, "type": "tool_call", "data": {"tool": "gui.click", "args": {"selector": 'button[name="Next"]'}, "call_id": "1"}},
        {"v": 1, "run_id": "r", "seq": 3, "ts": 3, "type": "tool_call", "data": {"tool": "shell.run", "args": {}, "call_id": "2"}},
        {"v": 1, "run_id": "r", "seq": 4, "ts": 4, "type": "observation", "data": {"source": "gui", "content": {
            "schema": "irontools.gui-mapper/tree", "root": {"role": "window", "name": "B"}}}},
    ]
    steps = session_from_irontrace(events)
    assert [s.screen.root.name for s in steps] == ["A", "B"] and steps[0].action["kind"] == "click"


def test_session_bom_truncated_irontrace_and_validation(tmp_path):
    # Crash-truncated final line in IronTrace is tolerated
    trace = tmp_path / "crashed.irontrace.jsonl"
    trace.write_text(
        "\ufeff"
        + json.dumps({"v": 1, "run_id": "r1", "seq": 0, "ts": 0.0, "type": "run_start", "data": {"goal": "g", "agent": "a", "inputs": {}}}) + "\n"
        + json.dumps({"v": 1, "run_id": "r1", "seq": 1, "ts": 1.0, "type": "observation", "data": {"source": "gui", "content": {"html": "<title>One</title><button>Go</button>"}}}) + "\n"
        + json.dumps({"v": 1, "run_id": "r1", "seq": 2, "ts": 2.0, "type": "tool_call", "data": {"tool": "gui.click", "args": {"selector": "button"}, "call_id": "c1"}}) + "\n"
        + '{"v": 1, "run_id": "r1", "seq": 3, "type": "observa',
        encoding="utf-8",
    )
    steps = load_session(trace)
    assert len(steps) == 1 and steps[0].screen.title == "One"
    # Corrupted middle line still fails
    bad_mid = tmp_path / "bad_mid.irontrace.jsonl"
    bad_mid.write_text(
        json.dumps({"v": 1, "run_id": "r1", "seq": 0, "ts": 0.0, "type": "run_start", "data": {}}) + "\n"
        + "{broken middle\n"
        + json.dumps({"v": 1, "run_id": "r1", "seq": 2, "ts": 2.0, "type": "run_end", "data": {"status": "aborted", "outcome": None}}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_session(bad_mid)
    # UTF-8 BOM session JSON works
    bom_sess = tmp_path / "bom.json"
    bom_sess.write_bytes(b'\xef\xbb\xbf{"steps":[{"screen":{"html":"<title>Line1\\nLine2</title>"},"action":{"kind":"click","selector":"#a","label":"go\\nnow"}},{"screen":{"html":"<title>Next</title>"}}]}')
    g = build_graph(load_session(bom_sess))
    assert "\n" not in g.to_mermaid().splitlines()[1] and 'go now' in g.to_mermaid()
    with pytest.raises(KeyError):
        g.node_for("")
    assert g.node_for(g.nodes["s0"]["fingerprint"][:6].upper()) == "s0"
    # Validation errors on malformed sessions & null seq in IronTrace
    for bad in ([], {"steps": [{}]}, {"steps": [{"screen": {"html": "<p>x</p>"}, "action": "click"}]}):
        with pytest.raises(ValueError):
            session_from_doc(bad)  # type: ignore[arg-type]
    assert session_from_irontrace([{"seq": None, "type": "run_start", "data": None}, "bad"]) == []  # type: ignore[list-item]


# ----------------------------------------------------------------------------- UI diff


def test_diff_settings_versions(load_example):
    old, new = load_example("web/settings.html"), load_example("web/settings-v2.html")
    d = diff_trees(old, new)
    added = [a["element"] for a in d["added"]]
    assert 'textbox "Pronouns" #pronouns' in added and 'option "Spain"' in added
    removed = [r["element"] for r in d["removed"]]
    assert 'combobox "Time zone" #timezone' in removed
    changed = {c["element"]: c["changes"] for c in d["changed"]}
    assert changed['textbox "Short bio" #bio']["name"] == {"from": "Short bio", "to": "About you"}
    assert changed['combobox "Country" #country']["options"] == {"added": ["Spain"], "removed": []}
    save = changed['button "Save changes" #save-btn']
    assert save["automation_id"] == {"from": "save-btn", "to": "submit-settings"}
    broken = {b["selector"]: b for b in d["broken_selectors"]}
    assert broken["#save-btn"]["status"] == "broken" and broken["#save-btn"]["suggestion"] == "#submit-settings"
    assert broken["#timezone"]["status"] == "missing" and "suggestion" not in broken["#timezone"]
    assert "#bio" not in broken  # the id still resolves to the renamed field
    assert d["summary"]["selectors_ok"] > 20
    text = render_diff(d)
    assert "+ textbox \"Pronouns\"" in text and "-> #submit-settings" in text


def test_diff_identical_and_retargeted():
    html = '<form aria-label="F"><button>Save</button><button>Delete</button><input aria-label="Name"></form>'
    t = html_to_tree(html)
    d = diff_trees(t, copy.deepcopy(t))
    assert d["summary"] == {"added": 0, "removed": 0, "changed": 0, "matched": 4, "selectors_ok": 3, "selectors_broken": 0}
    # "Save" (with an auto-generated id, so its best selector is role+name) is renamed to "Save draft" and a new
    # "Save" button appears in a dialog: the old selector silently points at the wrong control now
    old = html_to_tree('<form aria-label="F"><button id="btn-8f3a91c2e7">Save</button><button>Delete</button></form>')
    new = html_to_tree('<form aria-label="F"><button id="btn-8f3a91c2e7">Save draft</button><button>Delete</button></form>'
                       '<div role="dialog" aria-label="D"><button>Save</button></div>')
    d = diff_trees(old, new)
    b = {x["selector"]: x for x in d["broken_selectors"]}
    assert b['button[name="Save"]']["status"] == "retargeted"
    assert b['button[name="Save"]']["suggestion"] == 'button[name="Save draft"]'


def test_diff_state_and_bounds_changes():
    old = {"platform": "windows-uia", "root": {"ControlType": "ControlType.Window", "Name": "W", "Children": [
        {"ControlType": "ControlType.Button", "Name": "Go", "AutomationId": "go", "IsEnabled": True, "BoundingRectangle": [0, 0, 50, 20], "Patterns": ["Invoke"]},
        {"ControlType": "ControlType.CheckBox", "Name": "Opt", "AutomationId": "opt", "ToggleState": "Off", "Patterns": ["Toggle"]}]}}
    new = json.loads(json.dumps(old))
    new["root"]["Children"][0]["IsEnabled"] = False
    new["root"]["Children"][0]["BoundingRectangle"] = [100, 0, 50, 20]
    new["root"]["Children"][1]["ToggleState"] = "On"
    from gui_mapper.adapters.uia import parse_uia

    d = diff_trees(parse_uia(old), parse_uia(new))
    ch = {c["element"]: c["changes"] for c in d["changed"]}
    assert ch['button "Go" #go']["state.enabled"] == {"from": True, "to": False} and "bounds" in ch['button "Go" #go']
    assert ch['checkbox "Opt" #opt']["state.checked"] == {"from": False, "to": True}
    assert d["broken_selectors"] == []


def test_diff_interactive_root_and_reordered_options():
    from gui_mapper.adapters.jsontree import json_to_tree

    single = json_to_tree({"role": "button", "name": "OK"})
    d = diff_trees(single, copy.deepcopy(single))
    assert d["summary"]["selectors_ok"] == 1 and d["summary"]["selectors_broken"] == 0
    a = html_to_tree('<select id="s"><option selected>A</option><option>B</option></select>')
    b = html_to_tree('<select id="s"><option>B</option><option selected>A</option></select>')
    d2 = diff_trees(a, b)
    assert d2["changed"] == []
