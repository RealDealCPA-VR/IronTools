# Universal GUI Mapper — Build-out Plan

## Goal

Turn any graphical interface (a web page, a Windows/macOS/Linux desktop window or a generic
JSON accessibility dump) into **one normalized, machine-readable UI model**, then derive what an
agent actually needs from that model:

- stable, verified **selectors** for every control
- a typed **interface**: one JSON-schema'd function per action (`click_save_button`,
  `set_email_field(text)`, `select_country(option)`, `toggle_remember_me(checked)`), exported
  as MCP or OpenAI tool definitions and as a Python client stub
- a **navigation graph** built from recorded interaction sessions (screens are nodes, actions
  are edges), with shortest paths
- **UI diffs** between two versions of an app, including broken selectors and suggested
  replacements

## Users

- Agents that drive GUIs and want function calls instead of pixel coordinates.
- Test and RPA engineers who need robust selectors and early warning when a UI change breaks them.
- Tool builders who need one schema across UIA, AX, AT-SPI and ARIA.

## Scope

In scope:

- unified `Element` model: role, name, automation_id, class_name, value, bounds, states,
  actions, children, plus raw platform attributes
- role normalization from UIA ControlTypes, macOS AXRoles/subroles, AT-SPI role names and
  ARIA/HTML roles into one canonical vocabulary
- adapters:
  - HTML (stdlib `html.parser`) with implicit ARIA roles, explicit roles, hidden-content
    pruning, states, and accessible-name computation (`aria-labelledby`, `aria-label`,
    `<label for>`, wrapping label, `alt`, `title`, `placeholder`, content, `legend`, `caption`)
  - generic JSON tree import, with field aliases documented
  - Windows UIA live capture (PowerShell + `System.Windows.Automation`) and parser
  - macOS AX live capture (`osascript` JXA) and parser
  - Linux AT-SPI live capture (optional `pyatspi`) and parser
- selector language, parser, resolver and ranked generator (automation_id > role+name >
  ancestor-scoped > nth > index path), with uniqueness verification
- interface synthesis: grouping by form, dialog, pane or toolbar; field-type inference; radio
  groups; enums from list or option items; composite `fill_<form>` actions
- exports: MCP tools, OpenAI tools, Python client stub
- navigation graph from sessions (native JSON format and IronTrace JSONL); fingerprints,
  state machine, shortest path, JSON and mermaid export
- UI diff: added, removed and changed controls; broken selectors with suggested replacements
- CLI: `import-html`, `import-json`, `capture`, `tree`, `selectors`, `resolve`, `interface`,
  `export-tools`, `graph`, `diff` (plus `roles`)

Out of scope: performing real clicks or keystrokes (the stub takes a pluggable driver), OCR or
vision, JavaScript execution in pages.

## Architecture

```mermaid
flowchart LR
    HTML[HTML file] --> HA[html adapter<br/>implicit roles + accname]
    JSON[generic JSON] --> JA[json adapter]
    UIA[UIA PowerShell dump] --> UA[uia parser]
    AX[macOS AX dump] --> MA[ax parser]
    AT[AT-SPI dump] --> LA[atspi parser]
    HA & JA & UA & MA & LA --> ROLES[role normalizer] --> TREE[UITree / Element]
    TREE --> SEL[selector generator + resolver]
    TREE --> IFACE[interface synthesizer] --> EXP[MCP / OpenAI / Python stub]
    SEL --> IFACE
    SESS[session steps] --> FP[screen fingerprint] --> GRAPH[navigation graph<br/>JSON / mermaid / shortest path]
    TREE --> DIFF[UI diff + broken selector repair]
```

### Modules (`src/gui_mapper/`)

| module | responsibility |
|---|---|
| `model.py` | `Element`, `Bounds`, `UITree`, traversal, (de)serialization |
| `roles.py` | canonical roles, platform maps, default actions, interactive set |
| `adapters/html.py` | DOM builder + ARIA mapping + accessible names |
| `adapters/jsontree.py` | generic JSON import + auto-detection of platform dumps |
| `adapters/uia.py` | UIA PowerShell script, live capture, parser |
| `adapters/macos.py` | JXA script, live capture, parser |
| `adapters/atspi.py` | pyatspi walker, live capture, parser |
| `selectors.py` | selector grammar, parser, resolver, generator |
| `interface.py` | action synthesis, forms, exports, Python stub |
| `graph.py` | sessions, fingerprints, navigation graph, paths, mermaid |
| `uidiff.py` | tree matching, change report, selector breakage and repair |
| `render.py` | text renderers |
| `loader.py` | load any supported input by extension or content |
| `cli.py` | argparse CLI |

## Data formats

**UI tree** (`irontools.gui-mapper/tree`, v1):
`{schema, version, platform, source, title, root: Element}`. Each Element has `role`, `name`,
`automation_id`, `class_name`, `value`, `bounds {x,y,width,height}`, `states {...}`,
`actions [...]`, `source_role`, `attrs {...}` and `children [...]`.

**Selector**: `#automation_id`, `role[name="Save"]`, `form[name="Login"] > textbox[name="Email"]`,
`button[name*="Sav"]:nth(1)`, or an index path `/0/2/1`. Operators are `=`, `*=`, `^=`, `$=`
and `~=` (regex). Attributes are `name`, `id`, `class`, `value`, `role` and any key of `attrs`.

**Interface** (`irontools.gui-mapper/interface`, v1): groups of actions
`{name, description, kind, role, selector, parameters (JSON schema), group}` plus detected forms.

**Session** (`irontools.gui-mapper/session`, v1):
`{app, steps: [{screen: <tree | {html: "..."} | {file: "x.html"}>, action: {kind, selector, value?, label?}}]}`.
The last step may omit `action`. IronTrace input uses `observation` events (source `gui`)
whose content is a screen, and `tool_call` events whose tool starts with `gui.`.

**Navigation graph** (`irontools.gui-mapper/graph`, v1): `{nodes: [{id, name, fingerprint, visits}], edges: [{from, to, action, count}]}`.

## CLI surface

```
irontools-gui-mapper import-html PAGE.html [-o tree.json]
irontools-gui-mapper import-json DUMP.json [--platform auto|generic|uia|ax|atspi] [-o tree.json]
irontools-gui-mapper capture (--title T | --process NAME|PID | --app NAME) [--depth N] [-o tree.json]
irontools-gui-mapper tree INPUT [--depth N] [--interactive]
irontools-gui-mapper selectors INPUT [--all] [--for SELECTOR]
irontools-gui-mapper resolve INPUT SELECTOR
irontools-gui-mapper interface INPUT
irontools-gui-mapper export-tools INPUT --to mcp|openai|python [--class-name N] [-o FILE]
irontools-gui-mapper graph SESSION [--to text|json|mermaid] [--path FROM TO] [--merge 0.9]
irontools-gui-mapper diff OLD NEW [--fail-on-broken]
irontools-gui-mapper roles [RAW --platform P]
```

`INPUT` can be `.html`, a tree JSON or any supported platform dump (`--format` overrides
detection). Output formats use `--to`. All commands take `--json`.

## Phases

### Phase 1 — model and roles
- [x] package skeleton, pyproject, `__main__`, conftest
- [x] Element / Bounds / UITree model with traversal and JSON round trip
- [x] canonical role vocabulary + UIA / AX / AT-SPI / ARIA maps + default actions

### Phase 2 — adapters
- [x] HTML adapter: DOM builder, implicit roles, explicit roles, hidden pruning, states
- [x] accessible-name computation
- [x] generic JSON adapter + auto-detection
- [x] UIA PowerShell capture script + parser
- [x] macOS JXA capture script + parser
- [x] AT-SPI capture (optional pyatspi) + parser

### Phase 3 — engines
- [x] selector parser + resolver
- [x] ranked selector generation with uniqueness verification
- [x] interface synthesis (grouping, naming, schemas, radio groups, enums, forms, field types)
- [x] exports: MCP, OpenAI, Python client stub
- [x] sessions → fingerprints → navigation graph, shortest path, mermaid; IronTrace input
- [x] UI diff + broken selectors + suggested replacements

### Phase 4 — CLI, tests, examples, docs
- [x] CLI with all subcommands and `--json`
- [x] unit tests per engine; adapter tests on sample dumps for every platform
- [x] guarded live UIA test (skips when not on Windows)
- [x] CLI end-to-end tests via subprocess
- [x] examples: login / settings / invoice pages, settings v2 for diff, UIA / AX / AT-SPI samples, interaction session
- [x] README

## Test strategy

- Role maps: table-driven tests per platform.
- HTML: one test per accessible-name rule, implicit role table, hidden/`aria-hidden` pruning,
  states, forms.
- Platform parsers: run on the bundled sample dumps (UIA Notepad/Calculator-like, AX TextEdit,
  AT-SPI gedit).
- Selectors: round trip (generate → resolve → same element) for every element of every example;
  parser errors.
- Interface: names, schemas, enums, exports validated structurally; the generated Python stub is
  compiled and executed against a recording driver.
- Graph: fingerprints are stable under value changes, a loop session gives the expected edges,
  BFS path works, mermaid output has nodes and edges.
- Diff: renamed button, removed field and changed id produce the expected changes and repairs.
- Live UIA: opens a tiny Tk window, captures it by title and checks the window name. It skips
  when not on Windows, without PowerShell or without tkinter.
- CLI e2e via `sys.executable -m gui_mapper`.

## Risks

| risk | mitigation |
|---|---|
| Real-world HTML is messy | tolerant tree builder: void elements, implied end tags, unclosed tags |
| accname spec is large | implement the common steps; document the gaps |
| UIA capture is slow or huge | depth and node limits, ControlView walker, timeout |
| Auto-generated ids look stable but aren't | id stability heuristic (digits, hashes, framework prefixes) demotes them |
| Selector ambiguity | every generated selector is verified unique by resolving it |

## Future work

- Driving real UIs (UIA patterns, AX actions, Playwright) behind the stub driver protocol.
- Visual or OCR fallback for apps with no accessibility tree.
- Full accname 1.2 conformance (CSS pseudo-content, embedded-control values in names).
- Live macOS AX and Linux AT-SPI captures are implemented but can only be exercised on those
  desktops; this repository's tests cover their parsers on bundled sample dumps (the live
  Windows UIA path is tested for real).
