from __future__ import annotations

import pytest

from gui_mapper.adapters.html import html_to_tree
from gui_mapper.interface import (
    class_name_for,
    infer_field_type,
    render_interface,
    slug,
    synthesize_interface,
    to_mcp_tools,
    to_openai_tools,
    to_python_stub,
)
from gui_mapper.model import Element
from gui_mapper.selectors import resolve


def actions_by_name(iface):
    return {a["name"]: a for a in iface["actions"]}


def test_login_interface(load_example):
    tree = load_example("web/login.html")
    iface = synthesize_interface(tree)
    acts = actions_by_name(iface)
    for name in ("set_email_address_field", "set_password_field", "toggle_remember_me", "click_sign_in_button",
                 "toggle_show_password", "open_forgot_your_password_link", "open_pricing_link", "fill_sign_in_form"):
        assert name in acts, name
    email = acts["set_email_address_field"]
    assert email["kind"] == "set_text" and email["selector"] == "#email" and email["group"] == "sign_in"
    assert email["parameters"]["properties"]["text"]["format"] == "email"
    assert email["parameters"]["required"] == ["text"] and email["field_type"] == "email"
    pw = acts["set_password_field"]["parameters"]["properties"]["text"]
    assert pw["writeOnly"] is True and pw["minLength"] == 8
    assert acts["toggle_remember_me"]["parameters"]["properties"]["checked"]["type"] == "boolean"
    fill = acts["fill_sign_in_form"]
    assert fill["kind"] == "fill_form" and fill["submit"] == "click_sign_in_button"
    assert fill["parameters"]["required"] == ["email_address", "password"]
    assert set(fill["parameters"]["properties"]) == {"email_address", "password", "remember_me", "submit"}
    form = iface["forms"][0]
    assert form["name"] == "Sign in" and [f["type"] for f in form["fields"]] == ["email", "password", "boolean"]
    # every action selector resolves to exactly one element
    for a in iface["actions"]:
        assert len(resolve(tree, a["selector"])) == 1, a["name"]
    groups = {g["id"]: g for g in iface["groups"]}
    assert set(groups) == {"main", "primary", "sign_in"} and groups["sign_in"]["selector"] == "#login-form"


def test_settings_interface(load_example):
    iface = synthesize_interface(load_example("web/settings.html"))
    acts = actions_by_name(iface)
    country = acts["select_country"]
    assert country["parameters"]["properties"]["option"]["enum"] == ["United Kingdom", "United States", "Germany", "France"]
    assert acts["select_time_zone"]["options"] == ["Europe/London", "Europe/Berlin", "America/New_York"]
    theme = acts["choose_theme"]
    assert theme["kind"] == "choose" and theme["parameters"]["properties"]["option"]["enum"] == ["Light", "Dark", "Match system"]
    assert theme["option_selectors"]["Dark"] == 'radio[name="Dark"]' and theme["selector"] == 'group[name="Theme"]'
    assert "currently Light" in theme["description"]
    font = acts["set_font_size"]["parameters"]["properties"]["value"]
    assert font == {"type": "number", "minimum": 12, "maximum": 24}
    assert acts["toggle_enable_beta_features"]["role"] == "switch"
    assert acts["select_profile_tab"]["kind"] == "select" and acts["select_profile_tab"]["group"] == "settings_sections"
    assert acts["click_delete_account_button"]["enabled"] is False
    assert acts["click_delete_button"]["group"] == "delete_account"
    fill = acts["fill_profile_form"]
    assert fill["submit"] == "click_save_changes_button"  # "Cancel" is type=button
    assert fill["parameters"]["required"] == ["display_name"]
    assert len(iface["forms"]) == 1


def test_invoice_interface_collects_nested_fields(load_example):
    iface = synthesize_interface(load_example("web/invoice.html"))
    acts = actions_by_name(iface)
    assert "set_invoice_number_field" not in acts  # read-only
    form = iface["forms"][0]
    params = [f["param"] for f in form["fields"]]
    assert params[:5] == ["customer", "billing_email", "issue_date", "due_date", "currency"]
    types = {f["param"]: f["type"] for f in form["fields"]}
    assert types["issue_date"] == "date" and types["quantity_line_1"] == "number" and types["notes_to_customer"] == "multiline"
    assert {f["param"] for f in form["fields"] if f["required"]} == {"customer", "issue_date"}
    assert form["submit"] == "click_send_invoice_button"
    assert acts["set_quantity_line_1"]["parameters"]["properties"]["value"]["minimum"] == 1
    assert acts["set_issue_date_field"]["parameters"]["properties"]["text"]["format"] == "date"


def test_desktop_interfaces(load_example):
    np = actions_by_name(synthesize_interface(load_example("desktop/notepad-uia.json")))
    assert {"click_save_button", "click_don_t_save_button", "click_file_menu_item", "set_text_editor_field"} <= set(np)
    assert np["click_save_button"]["group"] == "notepad"
    calc = actions_by_name(synthesize_interface(load_example("desktop/calculator-uia.json")))
    assert calc["click_n_7_button"]["selector"] == "#num7Button" and calc["click_equals_button"]["group"] == "standard_operators"
    assert "select_angle_unit" not in calc  # off-screen
    te = actions_by_name(synthesize_interface(load_example("desktop/textedit-ax.json")))
    assert te["toggle_bold"]["parameters"]["properties"] == {"pressed": {"type": "boolean", "description": "desired state"}}
    assert te["choose_alignment"]["selector"] == "#alignment"
    assert te["fill_dialog_form"]["submit"] == "click_save_button"
    ge = actions_by_name(synthesize_interface(load_example("desktop/gedit-atspi.json")))
    assert ge["select_tab_width_8"]["parameters"]["properties"]["option"]["enum"] == ["2", "4", "8"]
    assert "click_new_tab_button" in ge


@pytest.mark.parametrize("attrs,states,name,expected", [
    ({"type": "email"}, {}, "x", "email"), ({"type": "tel"}, {}, "x", "phone"), ({"type": "url"}, {}, "x", "url"),
    ({"type": "date"}, {}, "x", "date"), ({"type": "number"}, {}, "x", "number"), ({}, {"protected": True}, "x", "password"),
    ({"autocomplete": "shipping postal-code"}, {}, "x", "postal_code"), ({"autocomplete": "cc-number"}, {}, "x", "card_number"),
    ({}, {}, "E-mail address", "email"), ({}, {}, "Mobile phone", "phone"), ({"field": "zip"}, {}, "", "postal_code"),
    ({}, {}, "Date of birth", "date"), ({}, {}, "Quantity", "number"), ({}, {"multiline": True}, "Comments", "multiline"),
    ({}, {}, "Full name", "text"), ({}, {}, "Passport number", "text"), ({}, {}, "Boarding pass", "text"),
])
def test_infer_field_type(attrs, states, name, expected):
    assert infer_field_type(Element("textbox", name, attrs=attrs, states=states)) == expected


def test_field_type_other_roles():
    assert infer_field_type(Element("checkbox", "x")) == "boolean"
    assert infer_field_type(Element("combobox", "x")) == "choice"
    assert infer_field_type(Element("slider", "x")) == "number"


def test_naming_and_collisions():
    t = html_to_tree("""<form aria-label="Billing"><input aria-label="Name"><button>Save</button></form>
    <form aria-label="Shipping"><input aria-label="Name"><button>Save</button></form><button>2FA</button><button>class</button>""")
    acts = actions_by_name(synthesize_interface(t))
    assert {"set_name_field", "shipping_set_name_field", "click_save_button", "shipping_click_save_button",
            "click_n_2fa_button", "click_class_button"} <= set(acts)
    assert slug("Hello, World!") == "hello_world" and slug("") == "item" and slug("for", identifier=True) == "for_" and slug("3D") == "n_3d"
    assert class_name_for("Acme Portal – Sign in") == "AcmePortalSignInClient" and class_name_for("") == "AppClient"


def test_exports(load_example):
    iface = synthesize_interface(load_example("web/settings.html"))
    mcp = to_mcp_tools(iface)
    oai = to_openai_tools(iface)
    enabled = [a for a in iface["actions"] if a["enabled"]]
    assert len(mcp) == len(oai) == len(enabled) == len(iface["actions"]) - 1
    names = [t["name"] for t in mcp]
    assert len(set(names)) == len(names) and all(len(n) <= 64 for n in names)
    for tool in mcp:
        assert set(tool) == {"name", "description", "inputSchema"} and tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False
    for tool in oai:
        assert tool["type"] == "function" and set(tool["function"]) == {"name", "description", "parameters"}
    text = render_interface(iface)
    assert "choose_theme(option: Literal['Light', 'Dark', 'Match system'])" in text and "[disabled]" in text


def test_python_stub_executes_against_recording_driver(load_example):
    iface = synthesize_interface(load_example("web/settings.html"))
    code = to_python_stub(iface)
    ns: dict = {}
    exec(compile(code, "settings_client.py", "exec"), ns)
    driver = ns["RecordingDriver"]()
    client = ns["AcmePortalSettingsClient"](driver)
    client.fill_profile_form(display_name="Ada", country="Germany", theme="Dark", send_me_the_monthly_newsletter=False)
    assert driver.calls == [
        ("set_text", "#display-name", {"text": "Ada"}),
        ("select", "#country", {"option": "Germany"}),
        ("toggle", "#newsletter", {"checked": False}),
        ("select", 'radio[name="Dark"]', {"option": "Dark"}),
        ("click", "#save-btn", {}),
    ]
    driver.calls.clear()
    client.fill_profile_form(display_name="Ada", submit=False)
    assert driver.calls == [("set_text", "#display-name", {"text": "Ada"})]
    with pytest.raises(ValueError):
        client.select_country("Atlantis")
    with pytest.raises(ValueError):
        client.choose_theme("Neon")
    client.set_font_size(18)
    assert driver.calls[-1] == ("set_value", "#font-size", {"value": 18})
    assert "fill_profile_form" in ns["ACTIONS"]
    custom = to_python_stub(iface, class_name="Settings")
    assert "class Settings:" in custom


def test_stubs_for_every_example_compile(examples_dir):
    from gui_mapper.loader import load_tree

    for f in sorted(examples_dir.rglob("*.html")) + sorted((examples_dir / "desktop").glob("*.json")):
        code = to_python_stub(synthesize_interface(load_tree(f)))
        compile(code, f.name, "exec")


def test_interface_hardening_edge_cases():
    # Reserved field names (Submit, Self, Class) + triple-quoted app title compile and execute
    t = html_to_tree(
        '<title>App """v2"""</title>'
        '<form aria-label="F">'
        '<input id="s1" aria-label="Submit" required>'
        '<input id="s2" aria-label="Self">'
        '<input id="s3" aria-label="Class">'
        '<input id="s4" aria-label="Class_">'
        '<select id="tags" multiple aria-label="Tags"><option>a</option><option>b</option></select>'
        '<button type="submit">Go</button></form>'
    )
    iface = synthesize_interface(t)
    code = to_python_stub(iface)
    ns: dict = {}
    exec(compile(code, "edge_stub.py", "exec"), ns)
    driver = ns["RecordingDriver"]()
    client = ns[next(k for k in ns if k.endswith("Client"))](driver)
    client.fill_f_form(submit_2="note", self_2="me", class_="A", class_2="B", tags=["a"])
    assert ("set_text", "#s1", {"text": "note"}) in driver.calls
    assert ("click", 'button[name="Go"]', {}) in driver.calls
    with pytest.raises(ValueError):
        client.select_tags(["invalid"])
    with pytest.raises(ValueError):
        to_python_stub(iface, class_name="123 bad")
    with pytest.raises(ValueError):
        to_python_stub(iface, class_name="class")

    # Backslashes and quotes in app/window titles must not break generated Python syntax or emit SyntaxWarning
    import warnings

    for title in (r"C:\Users\alice\notes.txt - Notepad", r'App\s\d """quoted""'):
        stub = to_python_stub({"app": title, "platform": "win", "actions": [], "groups": [], "forms": []})
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            ns: dict[str, object] = {}
            exec(compile(stub, "<stub>", "exec"), ns)
        assert title in str(ns["__doc__"])

    # Form whose controls are all nested inside fieldsets is still detected
    t_fs = html_to_tree(
        '<form aria-label="Checkout">'
        '<fieldset><legend>Addr</legend><input id="city" aria-label="City"></fieldset>'
        '<fieldset><legend>Go</legend><button type="submit">Pay</button></fieldset></form>'
    )
    iface_fs = synthesize_interface(t_fs)
    assert len(iface_fs["forms"]) == 1 and iface_fs["forms"][0]["submit"] == "click_pay_button"
    assert any(a["name"] == "fill_checkout_form" for a in iface_fs["actions"])

    # Radio groups are scoped per form, deduplicated when unlabeled, and enabled if any option is enabled
    t_rad = html_to_tree(
        '<form aria-label="Billing"><input type="radio" name="plan" disabled aria-label="Monthly">'
        '<input type="radio" name="plan" aria-label="Annual"></form>'
        '<form aria-label="Shipping"><input type="radio" name="plan" aria-label="Standard">'
        '<input type="radio" name="plan" aria-label="Express"></form>'
        '<fieldset><legend>Empty</legend><input type="radio" name="u"><input type="radio" name="u"></fieldset>'
    )
    acts = actions_by_name(synthesize_interface(t_rad))
    assert acts["choose_plan"]["options"] == ["Monthly", "Annual"] and acts["choose_plan"]["enabled"] is True
    assert acts["shipping_choose_plan"]["options"] == ["Standard", "Express"]
    assert acts["choose_empty"]["options"] == ["u", "u_2"] and len(acts["choose_empty"]["option_selectors"]) == 2

    # Action names stay within the 64-char tool name limit
    t_long = html_to_tree(
        '<form aria-label="Very Long Enterprise Account Configuration Group Name">'
        '<button>Download Complete Financial Audit Report</button></form>'
        '<form aria-label="Second Very Long Enterprise Account Configuration Group">'
        '<button>Download Complete Financial Audit Report</button></form>'
    )
    names = [a["name"] for a in synthesize_interface(t_long)["actions"]]
    assert len(set(names)) == len(names) and all(len(n) <= 64 for n in names)
