"""Tour of the GUI Mapper Python API on the bundled login page.

1. load the HTML page into the unified UI model
2. synthesize the typed interface and export it as MCP tools
3. generate a Python client and drive it with a *simulated* driver that applies every action to
   the in-memory UI tree (a real driver would wrap Playwright, pywinauto, AX, ...)

    python examples/drive_login.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from gui_mapper import load_tree, resolve_one, synthesize_interface, to_mcp_tools, to_python_stub  # noqa: E402
from gui_mapper.render import describe  # noqa: E402


class SimulatedDriver:
    """Applies actions to a UITree so the effect of each call can be inspected."""

    def __init__(self, tree: Any) -> None:
        self.tree = tree
        self.log: list[str] = []

    def perform(self, kind: str, selector: str, **params: Any) -> Any:
        el = resolve_one(self.tree, selector)
        if el is None:
            raise LookupError(f"selector {selector!r} does not match exactly one element")
        if not el.enabled:
            raise RuntimeError(f"{el.label()} is disabled")
        if kind == "set_text":
            el.value = params["text"]
        elif kind == "toggle":
            key = "pressed" if "pressed" in params else "checked"
            el.states[key] = params[key]
        elif kind == "select":
            el.states["checked" if el.role == "radio" else "selected"] = True
            if "option" in params:
                el.value = params["option"]
        self.log.append(f"{kind:<9} {selector:<32} -> {describe(el)}")
        return None


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    tree = load_tree(HERE / "web" / "login.html")
    iface = synthesize_interface(tree)
    print(f"{iface['app']}: {len(iface['actions'])} actions")
    tool = next(t for t in to_mcp_tools(iface) if t["name"] == "fill_sign_in_form")
    print("MCP tool:", json.dumps(tool, ensure_ascii=False)[:300], "...")

    ns: dict[str, Any] = {}
    exec(compile(to_python_stub(iface, class_name="LoginPage"), "login_client", "exec"), ns)
    driver = SimulatedDriver(tree)
    page = ns["LoginPage"](driver)
    page.fill_sign_in_form(email_address="ada@example.com", password="correct horse battery", remember_me=True)
    print("\n".join(driver.log))
    assert resolve_one(tree, "#email").value == "ada@example.com"


if __name__ == "__main__":
    main()
