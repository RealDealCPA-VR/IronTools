# Universal GUI Mapper

> One accessibility model for web pages and Windows, macOS and Linux apps. Get stable selectors,
> typed tool definitions, navigation graphs and UI diffs, so agents call
> `set_email_field(text)` instead of clicking at `(412, 218)`.

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/runtime%20deps-stdlib%20only-brightgreen)
![tests](https://img.shields.io/badge/tests-261%20passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Every platform describes its UI differently:

- Windows UI Automation has `ControlType.Edit` and patterns
- macOS has `AXTextField` and `AXPress`
- Linux AT-SPI has `"text"` and state sets
- the web has `<input type=email>` plus ARIA

An agent that drives GUIs needs one view of all of them. The GUI Mapper builds that view:

- **Unified model.** Every element is an `Element` with `role`, `name`, `automation_id`,
  `class_name`, `value`, `bounds`, `states` and `actions`. States include enabled, focused,
  checked, selected, expanded, pressed, offscreen, required, readonly and more. Actions include
  click, set_text, select, toggle, expand and set_value. Elements also carry the raw platform
  attributes and their children. **Role normalization** maps UIA ControlTypes (names and numeric
  ids), AX roles and subroles, AT-SPI role names, and ARIA or HTML roles onto one canonical
  vocabulary of 59 roles. Run `roles` to see the table.
- **Adapters.**
  - **HTML.** A tolerant DOM builder on `html.parser` that handles implied end tags, void
    elements and stray tags. It supports implicit and explicit ARIA roles and hidden-content
    pruning. It also computes accessible names: `aria-labelledby`, `aria-label`, `<label for>`,
    a wrapping label, `alt`, `legend`, `caption`, content, `title` and `placeholder`.
  - **Generic JSON.** Documented field aliases, flat node lists, and Android-style class names.
  - **Live Chrome DevTools Protocol (CDP).** Pure Python stdlib HTTP target discovery
    (`/json/list`, `/json`, `/json/version`) + RFC 6455 WebSocket client capturing
    `Accessibility.getFullAXTree` (with fallback to `DOM.getDocument` and `Runtime.evaluate`)
    from any `cdp://host:port` endpoint (`capture_cdp`, `CDPAdapter`).
  - **Windows UIA.** Live capture through PowerShell and `System.Windows.Automation`; a guarded
    test captures a real window.
  - **macOS AX** (`osascript` JXA) and **Linux AT-SPI** (optional `pyatspi`). Their parsers are
    tested on bundled dumps.
- **Selectors.** A small CSS-like language: `#id`, `role[name="Save"]`,
  `form[name="Login"] > button`, `[name*=…]`, `[x~=regex]`, `:nth(1)`, `:checked`, or an index
  path `/0/2/1`. A generator ranks candidates by robustness: automation id, then role+name, then
  field, placeholder or href, then ancestor-scoped, then nth, then index path. It **checks that
  every candidate is unique** and demotes auto-generated ids such as `ember123`, `:r1:` or hashes.
- **Interface synthesis.** Controls are grouped by form, dialog, pane or toolbar. Each one becomes
  a function with a JSON schema:
  - `click_save_button()` and `open_docs_link()`
  - `set_email_field(text)`, with `format: email`, `minLength` and more
  - `select_country(option ∈ enum)`, with the enum taken from the list items
  - `toggle_remember_me(checked: bool)`
  - `choose_theme(option)` for a whole radio group
  - `set_font_size(value)`, with min and max

  Forms are detected with inferred field types: email, password, phone, date, number, choice,
  boolean and multiline. Each form also gets a composite `fill_<form>_form(...)` that presses the
  submit button. Interfaces export as **MCP tools**, **OpenAI tools** or a **Python client stub**
  with a one-method driver protocol.
- **Navigation graphs.** A recorded session is a list of (screen, action) steps, in native JSON
  or IronTrace JSONL. Each screen gets a structural **fingerprint** that ignores values, counters
  and geometry, so typing does not create a new screen. The result is a state machine with visit
  and edge counts, plus **shortest action paths**, JSON and mermaid export.
- **UI diff.** Compare two versions of a UI. Elements are matched by automation id, then
  role+name, then similarity. The report lists added, removed and changed controls (name, id,
  value, states, options, bounds). It also lists **every selector that broke**, whether missing,
  ambiguous or retargeted to a different element, with a **suggested replacement**.

## Architecture

```mermaid
flowchart LR
    HTML[HTML page] --> HA[html adapter<br/>roles + accname]
    GJ[generic JSON] --> JA[json adapter]
    UIA[UIA capture / dump] --> UA[uia parser]
    AX[AX capture / dump] --> MA[ax parser]
    AT[AT-SPI capture / dump] --> LA[atspi parser]
    HA & JA & UA & MA & LA --> NORM[role normalizer] --> TREE[(UITree of Elements)]
    TREE --> SEL[selector generator<br/>+ resolver]
    TREE --> IF[interface synthesizer] --> OUT[MCP / OpenAI tools<br/>Python client]
    SEL --> IF
    SESS[session steps / IronTrace] --> FP[fingerprints] --> NG[navigation graph<br/>paths, mermaid]
    TREE --> DIFF[UI diff<br/>broken selectors + repairs]
    SEL --> DIFF
```

## Quickstart

Run these from `tools/gui-mapper`. Set `PYTHONPATH=src`, or `pip install -e .` and use
`irontools-gui-mapper`.

```bash
export PYTHONPATH=src            # PowerShell: $env:PYTHONPATH="src"

python -m gui_mapper tree examples/web/settings.html --interactive
python -m gui_mapper selectors examples/web/login.html
python -m gui_mapper resolve examples/web/settings.html 'group[name="Theme"] > radio:checked'
python -m gui_mapper interface examples/web/invoice.html
python -m gui_mapper export-tools examples/web/login.html --to mcp
python -m gui_mapper export-tools examples/web/login.html --to python -o login_client.py
python -m gui_mapper tree examples/desktop/notepad-uia.json         # Windows UIA dump
python -m gui_mapper interface examples/desktop/textedit-ax.json    # macOS AX dump
python -m gui_mapper tree examples/desktop/gedit-atspi.json         # Linux AT-SPI dump
python -m gui_mapper graph examples/session/acme-session.json --to mermaid
python -m gui_mapper graph examples/session/acme-session.json --path "Sign in" "New invoice"
python -m gui_mapper diff examples/web/settings.html examples/web/settings-v2.html
python examples/drive_login.py   # API tour: interface -> generated client -> simulated driver
```

Live capture of a real window or Chromium tab:

```bash
python -m gui_mapper tree cdp://127.0.0.1:9222 --target login               # Live Chrome/Chromium CDP
python -m gui_mapper export-tools cdp://127.0.0.1:9222 --to mcp             # Live CDP -> MCP tools
python -m gui_mapper capture --title "Notepad" -o notepad.json   # Windows (PowerShell + UIA)
python -m gui_mapper capture --app TextEdit -o textedit.json     # macOS (needs Accessibility permission)
python -m gui_mapper capture --app gedit -o gedit.json           # Linux (needs pyatspi)
```

## CLI reference

`INPUT` can be an `.html` file, a saved tree, a live `cdp://host:port` endpoint, or any supported dump; the format is detected
automatically (override it with `--format auto|tree|generic|uia|ax|atspi|html|cdp`). Every command
accepts `--json`, and input commands accept `--target` for CDP page filtering.

| command | purpose |
|---|---|
| `import-html PAGE [-o tree.json]` | HTML → UI tree |
| `import-json DUMP [--platform auto\|generic\|uia\|ax\|atspi] [-o tree.json]` | dump → UI tree |
| `capture (--title T \| --process NAME\|PID \| --app NAME) [--platform] [--depth N] [--max-nodes N] [-o]` | live capture |
| `tree INPUT [--depth N] [--interactive] [--paths]` | readable tree |
| `selectors INPUT [--all] [--for SELECTOR] [--limit N]` | ranked, verified selectors |
| `resolve INPUT SELECTOR [--unique]` | what a selector matches. Exits 1 on no match, 3 if `--unique` and there are several |
| `interface INPUT [-o FILE]` | typed action interface (groups, actions, forms) |
| `export-tools INPUT --to mcp\|openai\|python [--class-name N] [-o FILE]` | tool definitions or client stub |
| `graph SESSION [--to text\|json\|mermaid] [--path FROM TO] [--merge 0.9] [-o FILE]` | navigation graph |
| `diff OLD NEW [--threshold 0.55] [--fail-on-broken]` | UI diff plus selector repair |
| `roles [RAW --platform P --subrole S]` | canonical role table, or normalize one role |

## Python API

```python
from gui_mapper import (load_tree, resolve, generate_selectors, synthesize_interface,
                        to_mcp_tools, to_python_stub, load_session, build_graph, diff_trees)

tree = load_tree("examples/web/login.html")          # or a UIA/AX/AT-SPI/generic JSON dump
for path, el in resolve(tree, "textbox"):
    print(el.name, [c.selector for c in generate_selectors(tree, path)])

iface = synthesize_interface(tree)
tools = to_mcp_tools(iface)                          # [{"name", "description", "inputSchema"}, ...]
client_code = to_python_stub(iface, class_name="LoginPage")
# class LoginPage: def fill_sign_in_form(self, email_address: str, password: str, remember_me: bool | None = None, ...)
#   -> driver.perform("set_text", "#email", text=...) ...

graph = build_graph(load_session("examples/session/acme-session.json"))
print([e["action"] for e in graph.shortest_path("Sign in", "Settings")])
print(graph.to_mermaid())

report = diff_trees(load_tree("examples/web/settings.html"), load_tree("examples/web/settings-v2.html"))
for b in report["broken_selectors"]:
    print(b["selector"], b["status"], "->", b.get("suggestion"))
```

The generated client needs a driver: any object with
`perform(kind, selector, **params)`. `kind` is one of `click`, `set_text`, `select`, `toggle` or
`set_value`. Wrap Playwright, pywinauto, AX or AT-SPI behind it. `RecordingDriver` (in the stub)
and `SimulatedDriver` (in `examples/drive_login.py`) are ready-made test doubles.

### Generic JSON aliases

| field | accepted keys (first match wins) |
|---|---|
| role | `role`, `type`, `controlType`, `control_type`, `ControlType`, `kind`, `tag` (`className` as last resort) |
| name | `name`, `label`, `title`, `text`, `accessibleName`, `Name`, `contentDescription` |
| automation id | `automation_id`, `automationId`, `AutomationId`, `testId`, `test_id`, `data-testid`, `resource_id`, `identifier`, `id` |
| bounds | `bounds`, `rect`, `frame`, `boundingBox`, `bbox`, `BoundingRectangle`. Forms: `[x,y,w,h]`, `{x,y,width,height}`, `{left,top,right,bottom}` or `"x,y,w,h"` |
| states | `states` (object or list), `state`, plus booleans such as `enabled`, `disabled`, `checked`, `visible` and `hidden` |
| children | `children`, `Children`, `items`, `nodes`, `elements`, `subviews` |

A document can be a node, `{"root"|"tree"|"window": node}`, a list of nodes, or a flat
`{"nodes": [{"i", "parent", ...}]}` list.

## Interop with other IronTools

- **IronTrace**: `graph` reads agent runs directly. `observation` events with `source: "gui"`
  carry screens (`{"file": …}`, `{"html": …}` or a tree). `tool_call` events named `gui.<kind>`
  with `args.selector` are the transitions. A flight-recorded GUI agent gives you its navigation
  map for free.
- **Skill Compiler / Workflow Distiller**: the interface's actions are stable, named, typed tool
  calls. Recorded sessions that use them compile into reusable procedures.
- **Objective Verifier / Scenario Generator**: assert on `resolve(tree, selector)` and element
  states instead of screenshots. Use `diff --fail-on-broken` as a CI gate after UI changes.
- **State Inspector** answers "what is running"; the GUI Mapper answers "what is on screen".

## Design notes

- **Stdlib only.** HTML parsing uses `html.parser`, live capture shells out to PowerShell or
  `osascript` (no Python dependencies), and AT-SPI's `pyatspi` is imported lazily and optional.
- **The UIA script is passed with `-EncodedCommand`.** There are no temp files and no change to
  the execution policy. It emits a **flat** node list with parent indices, which avoids
  `ConvertTo-Json`'s nesting limit. Depth, node and time limits keep huge windows in check.
- **Accessible names** follow the accname algorithm for the common cases. Hidden content is
  excluded, except when it is referenced by `aria-labelledby`. Labels that name a control do not
  also appear as stray text nodes. Generic `div`/`span` wrappers are flattened away.
- **Selectors are verified, not guessed.** Every generated candidate is resolved against the tree
  and must hit exactly the target. A per-tree `SelectorIndex` (role buckets and memoized results)
  keeps generation linear in practice: about 0.15 s for 600 controls.
- **Fingerprints** use role+name of controls and landmarks, with digits normalized. Typing into a
  field or an unread counter changing (`Inbox (3)` → `Inbox (12)`) does not create a new screen.
  `--merge` collapses near-identical screens by Jaccard similarity.
- **Diff matching** runs from strict to fuzzy: unique automation id, then unique role+name, then
  form field name, then weighted similarity of name, id and ancestor context. Suggestions for
  removed elements are only offered for plausible look-alikes.
- Known limits:
  - the generated clients need a driver; the mapper does not click by itself
  - the accname implementation does not include CSS-generated content
  - the macOS and AT-SPI live captures are implemented, but only their parsers are exercised in
    this repository's tests
