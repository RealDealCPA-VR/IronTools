"""Diff two versions of a UI: added / removed / changed controls, selectors that break, and
suggested replacements."""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

from .model import Element, UITree
from .roles import is_interactive
from .selectors import SelectorIndex, best_selector, generate_selectors, resolve

_SIGNIFICANT = frozenset({"heading", "dialog", "form", "tablist", "tabpanel", "table", "toolbar", "menubar", "menu", "navigation", "alert"})
_STATE_KEYS = ("enabled", "checked", "selected", "expanded", "pressed", "required", "readonly", "multiselectable", "protected")


def significant(el: Element) -> bool:
    return is_interactive(el.role) or el.role in _SIGNIFICANT or (el.role in ("group", "region", "pane", "list") and bool(el.name))


def _ratio(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


class _Indexed:
    def __init__(self, tree: UITree) -> None:
        self.tree = tree
        self.items: list[tuple[tuple[int, ...], Element, str]] = []
        for path, el in tree.walk():
            if significant(el) and (el is not tree.root or is_interactive(el.role)):
                anc = " / ".join(a.name or a.role for a in reversed(tree.ancestors(path)) if a.name or a.role in ("form", "dialog"))
                self.items.append((path, el, anc))


def similarity(a: Element, a_ctx: str, b: Element, b_ctx: str) -> float:
    if a.role != b.role:
        return 0.0
    name = _ratio(a.name, b.name)
    ident = _ratio(a.automation_id, b.automation_id) if (a.automation_id or b.automation_id) else name
    ctx = _ratio(a_ctx, b_ctx)
    extra = 0.0
    for k in ("field", "placeholder", "type", "href"):
        if a.attrs.get(k) and a.attrs.get(k) == b.attrs.get(k):
            extra = 0.15
    return min(1.0, 0.45 * name + 0.3 * ident + 0.25 * ctx + extra)


def match_elements(old: UITree, new: UITree, threshold: float = 0.55) -> tuple[list[tuple[Any, Any, str, float]], list[Any], list[Any]]:
    """Return (pairs, removed, added); pairs are ``(old_item, new_item, how, score)``."""
    oi, ni = _Indexed(old), _Indexed(new)
    rest_old = list(oi.items)
    rest_new = list(ni.items)
    pairs: list[tuple[Any, Any, str, float]] = []

    def unique_pass(key, how: str) -> None:  # type: ignore[no-untyped-def]
        nonlocal rest_old, rest_new
        ko: dict[Any, list[Any]] = {}
        kn: dict[Any, list[Any]] = {}
        for it in rest_old:
            k = key(it[1])
            if k:
                ko.setdefault(k, []).append(it)
        for it in rest_new:
            k = key(it[1])
            if k:
                kn.setdefault(k, []).append(it)
        used_o, used_n = set(), set()
        for k, olds in ko.items():
            news = kn.get(k, [])
            if len(olds) == 1 and len(news) == 1:
                pairs.append((olds[0], news[0], how, 1.0))
                used_o.add(id(olds[0]))
                used_n.add(id(news[0]))
        rest_old = [it for it in rest_old if id(it) not in used_o]
        rest_new = [it for it in rest_new if id(it) not in used_n]

    unique_pass(lambda e: (e.role, e.automation_id) if e.automation_id else None, "automation_id")
    unique_pass(lambda e: (e.role, e.name) if e.name else None, "role+name")
    unique_pass(lambda e: (e.role, e.name, e.attrs.get("field"), e.attrs.get("type")) if e.attrs.get("field") else None, "field")
    scored = []
    for o in rest_old:
        for n in rest_new:
            s = similarity(o[1], o[2], n[1], n[2])
            if s >= threshold:
                scored.append((s, o, n))
    scored.sort(key=lambda t: -t[0])
    used_o, used_n = set(), set()
    for s, o, n in scored:
        if id(o) in used_o or id(n) in used_n:
            continue
        pairs.append((o, n, "similarity", round(s, 3)))
        used_o.add(id(o))
        used_n.add(id(n))
    removed = [it for it in rest_old if id(it) not in used_o]
    added = [it for it in rest_new if id(it) not in used_n]
    return pairs, removed, added


def _changes(a: Element, b: Element) -> dict[str, Any]:
    ch: dict[str, Any] = {}
    for f in ("name", "automation_id", "value", "class_name"):
        va, vb = getattr(a, f), getattr(b, f)
        if va != vb and not (f == "class_name"):
            ch[f] = {"from": va, "to": vb}
    for k in _STATE_KEYS:
        va, vb = a.states.get(k), b.states.get(k)
        if va != vb and not (k == "enabled" and va in (None, True) and vb in (None, True)):
            ch[f"state.{k}"] = {"from": va, "to": vb}
    if sorted(a.actions) != sorted(b.actions):
        ch["actions"] = {"from": a.actions, "to": b.actions}
    oa, ob = a.attrs.get("options"), b.attrs.get("options")
    if oa != ob and (oa or ob):
        added_o = [o for o in ob or [] if o not in (oa or [])]
        removed_o = [o for o in oa or [] if o not in (ob or [])]
        if added_o or removed_o:
            ch["options"] = {"added": added_o, "removed": removed_o}
    if a.bounds and b.bounds:
        dx, dy = b.bounds.x - a.bounds.x, b.bounds.y - a.bounds.y
        if abs(dx) > 8 or abs(dy) > 8 or abs(b.bounds.width - a.bounds.width) > 8 or abs(b.bounds.height - a.bounds.height) > 8:
            ch["bounds"] = {"from": a.bounds.to_dict(), "to": b.bounds.to_dict()}
    return ch


def diff_trees(old: UITree, new: UITree, threshold: float = 0.55) -> dict[str, Any]:
    pairs, removed, added = match_elements(old, new, threshold)
    pair_by_old = {id(o[1]): (o, n, how, score) for o, n, how, score in pairs}
    changed = []
    for o, n, how, score in pairs:
        ch = _changes(o[1], n[1])
        if ch:
            changed.append({"element": o[1].label(), "new_element": n[1].label(), "matched_by": how, "score": score,
                            "old_path": _p(o[0]), "new_path": _p(n[0]), "changes": ch})
    # selector breakage for every interactive element of the old UI
    broken = []
    ok = 0
    oidx, nidx = SelectorIndex(old), SelectorIndex(new)
    new_items = _Indexed(new).items
    for path, el in old.walk():
        if not is_interactive(el.role):
            continue
        sel = best_selector(old, path, oidx)
        hits = resolve(new, sel, nidx)
        match = pair_by_old.get(id(el))
        target = match[1][0] if match else None
        if match and len(hits) == 1 and hits[0][0] == target:
            ok += 1
            continue
        if not match and not hits:
            status, reason = "missing", "element was removed"
        elif not hits:
            status, reason = "broken", "selector no longer matches anything"
        elif len(hits) > 1:
            status, reason = "ambiguous", f"selector now matches {len(hits)} elements"
        elif match:
            status, reason = "retargeted", "selector now matches a different element"
        else:
            status, reason = "retargeted", "element was removed but the selector matches another element"
        entry: dict[str, Any] = {"selector": sel, "element": el.label(), "status": status, "reason": reason}
        if match:
            cands = generate_selectors(new, target, limit=3, index=nidx)
            entry["suggestion"] = cands[0].selector
            entry["alternatives"] = [c.selector for c in cands[1:]]
            entry["confidence"] = match[3]
            entry["new_element"] = match[1][1].label()
        else:
            anc = " / ".join(a.name or a.role for a in reversed(old.ancestors(path)) if a.name or a.role in ("form", "dialog"))
            plausible = [it for it in new_items if _ratio(el.name, it[1].name) >= 0.6
                         or (el.automation_id and _ratio(el.automation_id, it[1].automation_id) >= 0.6)]
            best = max(((similarity(el, anc, it[1], it[2]), it) for it in plausible), key=lambda t: t[0], default=(0.0, None))
            if best[1] is not None and best[0] >= 0.4:
                entry["suggestion"] = best_selector(new, best[1][0], nidx)
                entry["confidence"] = round(best[0], 3)
                entry["new_element"] = best[1][1].label()
                entry["reason"] += " (closest remaining match suggested)"
        broken.append(entry)
    return {
        "old": {"title": old.title, "source": old.source},
        "new": {"title": new.title, "source": new.source},
        "added": [{"element": it[1].label(), "path": _p(it[0]), "selector": best_selector(new, it[0], nidx)} for it in added],
        "removed": [{"element": it[1].label(), "path": _p(it[0])} for it in removed],
        "changed": changed,
        "broken_selectors": broken,
        "summary": {"added": len(added), "removed": len(removed), "changed": len(changed), "matched": len(pairs),
                    "selectors_ok": ok, "selectors_broken": len(broken)},
    }


def _p(path: tuple[int, ...]) -> str:
    return "/" + "/".join(map(str, path))


def render_diff(d: dict[str, Any]) -> str:
    s = d["summary"]
    out = [f"UI diff {d['old']['title']!r} -> {d['new']['title']!r}: +{s['added']} -{s['removed']} ~{s['changed']} "
           f"(selectors: {s['selectors_ok']} ok, {s['selectors_broken']} broken)"]
    for a in d["added"]:
        out.append(f"  + {a['element']}   {a['selector']}")
    for r in d["removed"]:
        out.append(f"  - {r['element']}")
    for c in d["changed"]:
        parts = []
        for k, v in c["changes"].items():
            if k == "options":
                parts.append(f"options +{v['added']} -{v['removed']}")
            elif k == "bounds":
                parts.append("moved/resized")
            else:
                parts.append(f"{k}: {v['from']!r} -> {v['to']!r}")
        out.append(f"  ~ {c['element']}: " + "; ".join(parts))
    if d["broken_selectors"]:
        out.append("broken selectors:")
        for b in d["broken_selectors"]:
            line = f"  ! {b['selector']}  [{b['status']}] {b['reason']}"
            if b.get("suggestion"):
                line += f"\n      -> {b['suggestion']}  (confidence {b['confidence']})"
            out.append(line)
    return "\n".join(out)
