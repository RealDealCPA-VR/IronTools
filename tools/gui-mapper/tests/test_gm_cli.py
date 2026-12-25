"""End-to-end tests: drive the CLI through ``python -m gui_mapper``."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
EX = Path(__file__).resolve().parents[1] / "examples"


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONPATH=str(SRC), PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, "-m", "gui_mapper", *args], capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
    if check and proc.returncode != 0:
        raise AssertionError(f"{args} -> {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc


def test_help_lists_all_commands():
    out = run("--help").stdout
    for cmd in ("import-html", "import-json", "capture", "tree", "selectors", "resolve", "interface", "export-tools", "graph", "diff", "roles"):
        assert cmd in out
    assert "0.1.0" in run("--version").stdout


def test_import_html_and_json(tmp_path):
    out = tmp_path / "login.json"
    proc = run("import-html", str(EX / "web" / "login.html"), "-o", str(out))
    assert "interactive" in proc.stderr
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["schema"] == "irontools.gui-mapper/tree" and doc["platform"] == "web"
    # the saved tree is itself a valid input
    assert "Email address" in run("tree", str(out)).stdout
    proc = run("import-json", str(EX / "desktop" / "notepad-uia.json"))
    assert json.loads(proc.stdout)["platform"] == "windows-uia"
    out2 = tmp_path / "gedit.json"
    run("import-json", str(EX / "desktop" / "gedit-atspi.json"), "--platform", "atspi", "-o", str(out2))
    assert json.loads(out2.read_text(encoding="utf-8"))["platform"] == "linux-atspi"


def test_tree_views():
    out = run("tree", str(EX / "web" / "settings.html"), "--interactive", "--paths").stdout
    assert 'radio "Dark"' in out and out.splitlines()[0].startswith("/  document")
    assert "text " not in out
    depth = run("tree", str(EX / "desktop" / "calculator-uia.json"), "--depth", "1").stdout
    assert "more" in depth
    data = json.loads(run("tree", str(EX / "web" / "invoice.html"), "--json").stdout)
    assert data["stats"]["interactive"] > 10


def test_selectors_and_resolve():
    out = run("selectors", str(EX / "web" / "login.html")).stdout
    assert "#email" in out and "#login-submit" in out
    data = json.loads(run("selectors", str(EX / "web" / "login.html"), "--json").stdout)
    assert all(row["candidates"][-1]["kind"] == "index_path" for row in data)
    cands = json.loads(run("selectors", str(EX / "web" / "invoice.html"), "--for", "#customer", "--json").stdout)
    assert [c["kind"] for c in cands][:2] == ["automation_id", "role+name"]
    assert run("selectors", str(EX / "web" / "login.html"), "--for", "link", check=False).returncode == 1
    res = run("resolve", str(EX / "web" / "settings.html"), 'group[name="Theme"] > radio:checked')
    assert 'radio "Light"' in res.stdout
    hits = json.loads(run("resolve", str(EX / "web" / "settings.html"), "tab", "--json").stdout)
    assert [h["name"] for h in hits] == ["Profile", "Notifications", "Billing"]
    assert run("resolve", str(EX / "web" / "settings.html"), "tab", "--unique", check=False).returncode == 3
    assert run("resolve", str(EX / "web" / "settings.html"), "#missing", check=False).returncode == 1
    bad = run("resolve", str(EX / "web" / "settings.html"), "button[name=", check=False)
    assert bad.returncode == 2 and "error:" in bad.stderr


def test_interface_and_exports(tmp_path):
    out = run("interface", str(EX / "web" / "settings.html")).stdout
    assert "choose_theme" in out and "form 'Profile'" in out
    iface = json.loads(run("interface", str(EX / "web" / "settings.html"), "--json").stdout)
    assert iface["schema"] == "irontools.gui-mapper/interface"
    mcp = json.loads(run("export-tools", str(EX / "web" / "login.html"), "--to", "mcp").stdout)
    assert any(t["name"] == "fill_sign_in_form" for t in mcp)
    oai = json.loads(run("export-tools", str(EX / "desktop" / "calculator-uia.json"), "--to", "openai").stdout)
    assert any(t["function"]["name"] == "click_equals_button" for t in oai)
    stub = tmp_path / "client.py"
    run("export-tools", str(EX / "web" / "invoice.html"), "--to", "python", "--class-name", "InvoiceUI", "-o", str(stub))
    code = stub.read_text(encoding="utf-8")
    ns: dict = {}
    exec(compile(code, str(stub), "exec"), ns)
    driver = ns["RecordingDriver"]()
    ns["InvoiceUI"](driver).click_add_line_button()
    assert driver.calls == [("click", "#add-line", {})]


def test_graph_commands(tmp_path):
    session = str(EX / "session" / "acme-session.json")
    assert "4 screens, 9 transitions" in run("graph", session).stdout
    mm = tmp_path / "graph.mmd"
    run("graph", session, "--to", "mermaid", "-o", str(mm))
    assert mm.read_text(encoding="utf-8").startswith("flowchart LR")
    g = json.loads(run("graph", session, "--to", "json").stdout)
    assert len(g["nodes"]) == 4
    path = run("graph", session, "--path", "Sign in", "Settings").stdout.strip().splitlines()
    assert len(path) == 2 and "click Sign in" in path[0] and "open Settings" in path[1]
    assert run("graph", session, "--path", "New invoice", "Sign in", check=False).returncode == 1
    assert run("graph", session, "--path", "Acme", "Settings", check=False).returncode == 2
    trace = run("graph", str(EX / "session" / "acme-run.irontrace.jsonl")).stdout
    assert "3 screens, 2 transitions" in trace


def test_diff_command():
    old, new = str(EX / "web" / "settings.html"), str(EX / "web" / "settings-v2.html")
    out = run("diff", old, new).stdout
    assert "-> #submit-settings" in out and '+ textbox "Pronouns"' in out
    assert run("diff", old, new, "--fail-on-broken", check=False).returncode == 1
    assert run("diff", old, old, "--fail-on-broken").returncode == 0
    data = json.loads(run("diff", old, new, "--json").stdout)
    assert data["summary"]["added"] == 2


def test_roles_command():
    assert run("roles", "AXPopUpButton").stdout.strip() == "combobox"
    assert run("roles", "push button", "--platform", "atspi").stdout.strip() == "button"
    assert run("roles", "AXCheckBox", "--subrole", "AXSwitch").stdout.strip() == "switch"
    table = run("roles").stdout
    assert table.splitlines()[0].startswith("application")
    assert "textbox" in json.loads(run("roles", "--json").stdout)


_CURRENT_PLATFORM = "uia" if sys.platform == "win32" else "ax" if sys.platform == "darwin" else "atspi"


@pytest.mark.parametrize("platform,flag,expected", [
    row for row in (
        ("uia", "--title", "only available on Windows"),
        ("ax", "--app", "only available on macOS"),
        ("atspi", "--app", "only available on Linux"),
    ) if row[0] != _CURRENT_PLATFORM
])
def test_capture_unavailable_platform_errors(platform, flag, expected):
    proc = run("capture", "--platform", platform, flag, "x", check=False)
    assert proc.returncode == 2 and expected in proc.stderr


def test_capture_requires_a_target():
    proc = run("capture", "--platform", "uia", check=False)
    assert proc.returncode == 2 and "error:" in proc.stderr


def test_missing_input_file():
    proc = run("tree", "does-not-exist.html", check=False)
    assert proc.returncode == 2 and "error:" in proc.stderr


def test_cli_json_validity_paths_with_spaces_and_validation(tmp_path):
    # --json always produces valid JSON, even for --to python and --to mermaid
    py_json = json.loads(run("export-tools", str(EX / "web" / "login.html"), "--to", "python", "--json").stdout)
    assert py_json["class_name"] == "AcmePortalSignInClient" and "class AcmePortalSignInClient:" in py_json["code"]
    mm_json = json.loads(run("graph", str(EX / "session" / "acme-session.json"), "--to", "mermaid", "--json").stdout)
    assert mm_json["mermaid"].startswith("flowchart LR") and len(mm_json["nodes"]) == 4
    role_json = json.loads(run("roles", "AXCheckBox", "--subrole", "AXSwitch", "--json").stdout)
    assert role_json["role"] == "switch" and role_json["subrole"] == "AXSwitch"
    # graph --path honors -o, and paths with spaces + Unicode work end-to-end
    spaced = tmp_path / "my dir café"
    spaced.mkdir()
    page = spaced / "login page.html"
    page.write_text((EX / "web" / "login.html").read_text(encoding="utf-8"), encoding="utf-8")
    out_path = spaced / "shortest path.txt"
    run("graph", str(EX / "session" / "acme-session.json"), "--path", "Sign in", "Settings", "-o", str(out_path))
    assert "click Sign in" in out_path.read_text(encoding="utf-8")
    assert "… 7 more" in run("tree", str(page), "--interactive", "--depth", "2").stdout
    assert "Email address" in run("tree", str(page), "--interactive", "--depth", "3").stdout
    # import-html / import-json do not advertise a dead --format flag
    assert "--format" not in run("import-html", "--help").stdout
    assert "--format" not in run("import-json", "--help").stdout
    # Invalid CLI arguments fail cleanly with exit 2
    for bad_args in (
        ("export-tools", str(page), "--to", "python", "--class-name", "123 bad"),
        ("graph", str(EX / "session" / "acme-session.json"), "--merge", "1.5"),
        ("diff", str(page), str(page), "--threshold", "-0.1"),
        ("selectors", str(page), "--limit", "0"),
    ):
        proc = run(*bad_args, check=False)
        assert proc.returncode == 2 and "error:" in proc.stderr, bad_args


def test_drive_login_example_runs():
    for enc in ("utf-8", "cp437"):
        proc = subprocess.run([sys.executable, str(EX / "drive_login.py")], capture_output=True,
                              env=dict(os.environ, PYTHONIOENCODING=enc, PYTHONDONTWRITEBYTECODE="1"), timeout=60)
        assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
        out = proc.stdout.decode("utf-8", errors="replace")
        assert 'toggle    checkbox[name="Remember me"]' in out and "click     #login-submit" in out
