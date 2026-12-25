"""Diff two snapshots collector by collector."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .snapshot import collector_data

Key = Callable[[dict[str, Any]], Any]


def _norm(name: str) -> str:
    import re

    return re.sub(r"[-_.]+", "-", name).lower()


# collector -> (list accessor, key function, fields compared for "changed")
LIST_SPECS: dict[str, tuple[Callable[[Any], list[dict]], Key, tuple[str, ...]]] = {
    "processes": (lambda d: d or [], lambda p: (p.get("pid"), p.get("name")), ()),
    "network": (lambda d: d or [], lambda x: (x.get("protocol"), x.get("address"), x.get("port")), ("pid", "process")),
    "services": (lambda d: d or [], lambda s: s.get("name"), ("status", "start_type")),
    "runtimes": (lambda d: [r for r in (d or []) if r.get("found")], lambda r: r.get("name"), ("version", "path")),
    "environment": (lambda d: (d or {}).get("variables", []), lambda v: v.get("name"), ("value",)),
    "databases.sqlite": (lambda d: (d or {}).get("sqlite", []), lambda s: s.get("path"), ("size", "user_version")),
    "databases.servers": (lambda d: (d or {}).get("servers", []), lambda s: (s.get("engine"), s.get("port")), ("pid", "process")),
    "dependencies.installed": (lambda d: (d or {}).get("installed", []), lambda p: (p.get("ecosystem"), _norm(p.get("name", ""))), ("version",)),
    "dependencies.declared": (lambda d: (d or {}).get("declared", []), lambda p: (p.get("ecosystem"), _norm(p.get("name", "")), p.get("kind"), p.get("source")), ("spec", "locked_version")),
    "dependencies.issues": (lambda d: (d or {}).get("issues", []), lambda i: (i.get("ecosystem"), _norm(i.get("name", "")), i.get("issue")), ("installed", "spec", "severity")),
}

FIELD_SPECS: dict[str, tuple[str, ...]] = {
    "system": ("hostname", "os", "os_release", "os_version", "machine", "python_version", "cpu_count", "memory_total"),
    "git": ("is_repo", "branch", "head", "detached", "upstream", "ahead", "behind", "dirty", "stash_count"),
}

LABELS = {
    "processes": ("started", "exited"),
    "network": ("opened", "closed"),
}


def _label(key: Any) -> Any:
    if isinstance(key, tuple):
        return "/".join("" if k is None else str(k) for k in key)
    return key


def diff_lists(before: list[dict], after: list[dict], key: Key, fields: tuple[str, ...]) -> dict[str, list]:
    b = {key(x): x for x in before}
    a = {key(x): x for x in after}
    added = [a[k] for k in a if k not in b]
    removed = [b[k] for k in b if k not in a]
    changed = []
    for k in a:
        if k in b:
            for f in fields:
                if b[k].get(f) != a[k].get(f):
                    changed.append({"key": _label(k), "field": f, "before": b[k].get(f), "after": a[k].get(f)})
    return {"added": added, "removed": removed, "changed": changed}


def diff_fields(before: dict | None, after: dict | None, fields: tuple[str, ...]) -> list[dict]:
    before, after = before or {}, after or {}
    return [
        {"field": f, "before": before.get(f), "after": after.get(f)}
        for f in fields
        if before.get(f) != after.get(f)
    ]


def _git_files(d: dict | None) -> set[str]:
    d = d or {}
    return set(d.get("staged", [])) | set(d.get("unstaged", [])) | set(d.get("untracked", [])) | set(d.get("conflicted", []))


def _table_map(db: dict) -> dict[str, dict]:
    return {t["name"]: t for t in db.get("tables", [])}


def diff_snapshots(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Compute a structured diff between two snapshot documents."""
    out: dict[str, Any] = {
        "old": {"created": old.get("created"), "host": old.get("host")},
        "new": {"created": new.get("created"), "host": new.get("host")},
        "changes": {},
        "collector_status": [],
    }
    names = sorted(set(old.get("collectors", {})) | set(new.get("collectors", {})))
    for name in names:
        o_res = old.get("collectors", {}).get(name)
        n_res = new.get("collectors", {}).get(name)
        o_ok = bool(o_res and o_res.get("ok"))
        n_ok = bool(n_res and n_res.get("ok"))
        if o_ok != n_ok:
            out["collector_status"].append({"collector": name, "before": "ok" if o_ok else ("missing" if not o_res else "failed"),
                                            "after": "ok" if n_ok else ("missing" if not n_res else "failed")})
    for spec_name, (acc, key, fields) in LIST_SPECS.items():
        base = spec_name.split(".")[0]
        o, n = collector_data(old, base), collector_data(new, base)
        if o is None or n is None:
            continue
        d = diff_lists(acc(o), acc(n), key, fields)
        if d["added"] or d["removed"] or d["changed"]:
            out["changes"][spec_name] = d
    for name, fields in FIELD_SPECS.items():
        o, n = collector_data(old, name), collector_data(new, name)
        if o is None or n is None:
            continue
        ch = diff_fields(o, n, fields)
        if name == "git":
            of, nf = _git_files(o), _git_files(n)
            if of != nf:
                ch.append({"field": "changed_files", "before": sorted(of - nf), "after": sorted(nf - of)})
            else:
                for bucket in ("staged", "unstaged", "untracked", "conflicted"):
                    ob, nb = sorted(o.get(bucket) or []), sorted(n.get(bucket) or [])
                    if ob != nb:
                        ch.append({"field": bucket, "before": ob, "after": nb})
            oc, nc = (o.get("last_commit") or {}).get("sha"), (n.get("last_commit") or {}).get("sha")
            if oc != nc:
                ch.append({"field": "last_commit", "before": oc, "after": nc})
        if ch:
            out["changes"][name] = {"changed": ch}
    # SQLite schema / row count drift for databases present in both
    o, n = collector_data(old, "databases"), collector_data(new, "databases")
    if o is not None and n is not None:
        o_dbs = {d["path"]: d for d in o.get("sqlite", [])}
        tbl_changes = []
        for d in n.get("sqlite", []):
            prev = o_dbs.get(d["path"])
            if not prev:
                continue
            ot, nt = _table_map(prev), _table_map(d)
            for t in sorted(set(nt) - set(ot)):
                tbl_changes.append({"database": d["path"], "table": t, "change": "added"})
            for t in sorted(set(ot) - set(nt)):
                tbl_changes.append({"database": d["path"], "table": t, "change": "removed"})
            for t in sorted(set(ot) & set(nt)):
                ocols = [c["name"] for c in ot[t].get("columns", [])]
                ncols = [c["name"] for c in nt[t].get("columns", [])]
                if ocols != ncols:
                    tbl_changes.append({"database": d["path"], "table": t, "change": "columns",
                                        "added": [c for c in ncols if c not in ocols], "removed": [c for c in ocols if c not in ncols]})
                if ot[t].get("row_count") != nt[t].get("row_count"):
                    tbl_changes.append({"database": d["path"], "table": t, "change": "row_count",
                                        "before": ot[t].get("row_count"), "after": nt[t].get("row_count")})
        if tbl_changes:
            out["changes"]["databases.tables"] = {"changed": tbl_changes}
    out["summary"] = summarize_diff(out)
    return out


def summarize_diff(diff: dict[str, Any]) -> dict[str, Any]:
    s: dict[str, Any] = {}
    for name, ch in diff["changes"].items():
        entry = {}
        for k in ("added", "removed", "changed"):
            if ch.get(k):
                entry[k] = len(ch[k])
        s[name] = entry
    s["total_changes"] = sum(sum(v.values()) for v in s.values() if isinstance(v, dict))
    return s


def render_diff_text(diff: dict[str, Any]) -> str:
    lines: list[str] = []
    for st in diff.get("collector_status", []):
        lines.append(f"! collector {st['collector']}: {st['before']} -> {st['after']}")
    for name, ch in diff["changes"].items():
        added_lbl, removed_lbl = LABELS.get(name, ("added", "removed"))
        lines.append(f"[{name}]")
        for item in ch.get("added", []):
            lines.append(f"  + {added_lbl}: {_describe(name, item)}")
        for item in ch.get("removed", []):
            lines.append(f"  - {removed_lbl}: {_describe(name, item)}")
        for item in ch.get("changed", []):
            if "key" in item:
                lines.append(f"  ~ {item['key']}: {item['field']} {item['before']!r} -> {item['after']!r}")
            elif "table" in item:
                extra = {k: v for k, v in item.items() if k not in ("database", "table", "change")}
                lines.append(f"  ~ {item['database']}::{item['table']} {item['change']} {extra}")
            else:
                lines.append(f"  ~ {item['field']}: {item['before']!r} -> {item['after']!r}")
    if not lines:
        return "no differences"
    lines.append(f"total changes: {diff['summary']['total_changes']}")
    return "\n".join(lines)


def _describe(name: str, item: dict) -> str:
    if name == "processes":
        return f"{item.get('name')} (pid {item.get('pid')})"
    if name == "network":
        proc = f" by {item.get('process') or item.get('pid')}" if item.get("pid") or item.get("process") else ""
        return f"{item.get('protocol')} {item.get('address')}:{item.get('port')}{proc}"
    if name == "services":
        return f"{item.get('name')} [{item.get('status')}]"
    if name.startswith("dependencies.installed") or name == "runtimes":
        return f"{item.get('name')} {item.get('version')}"
    if name == "dependencies.issues":
        return f"{item.get('name')}: {item.get('issue')} ({item.get('severity')})"
    if name == "dependencies.declared":
        return f"{item.get('name')} {item.get('spec') or ''} [{item.get('kind')}] in {item.get('source')}"
    if name == "environment":
        return f"{item.get('name')}={item.get('value')}"
    if name == "databases.servers":
        return f"{item.get('engine')} on port {item.get('port')}"
    if name == "databases.sqlite":
        return f"{item.get('path')} ({len(item.get('tables', []))} tables)"
    return str(item)
