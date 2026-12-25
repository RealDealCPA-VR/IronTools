"""Readers and writers for scenarios: JSONL, JSON and CSV (nested fields flattened)."""
from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path
from typing import Any, Iterable

from .synth import Scenario

FORMATS = ("jsonl", "json", "csv")


def _as_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, Scenario):
        return item.to_dict()
    if isinstance(item, dict):
        return item
    raise TypeError(f"cannot serialise {type(item).__name__}")


def flatten(obj: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dicts/lists into dotted keys (lists use numeric indices)."""
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        if not obj and prefix:
            out[prefix] = "{}"
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        if not obj and prefix:
            out[prefix] = "[]"
        for i, v in enumerate(obj):
            out.update(flatten(v, f"{prefix}.{i}" if prefix else str(i)))
    else:
        out[prefix or "value"] = obj
    return out


def to_jsonl(items: Iterable[Any]) -> str:
    return "".join(json.dumps(_as_dict(i), ensure_ascii=False, sort_keys=False) + "\n" for i in items)


def to_json(items: Iterable[Any]) -> str:
    return json.dumps([_as_dict(i) for i in items], ensure_ascii=False, indent=2) + "\n"


def to_csv(items: Iterable[Any]) -> str:
    rows = [flatten(_as_dict(i)) for i in items]
    if not rows:
        return ""
    cols: list[str] = []
    seen = set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if v is None else json.dumps(v, ensure_ascii=False) if isinstance(v, bool) else v)
                    for k, v in r.items()})
    return buf.getvalue()


def dumps(items: Iterable[Any], fmt: str = "jsonl") -> str:
    items = list(items)
    if fmt == "jsonl":
        return to_jsonl(items)
    if fmt == "json":
        return to_json(items)
    if fmt == "csv":
        return to_csv(items)
    raise ValueError(f"unknown format {fmt!r}; expected one of {FORMATS}")


def write(items: Iterable[Any], out: str | Path | None, fmt: str | None = None) -> str:
    """Write items to ``out`` (format from ``fmt`` or the file extension), or stdout if ``out`` is None."""
    if fmt is None:
        suffix = Path(out).suffix.lower().lstrip(".") if out else "jsonl"
        fmt = {"ndjson": "jsonl"}.get(suffix, suffix if suffix in FORMATS else "jsonl")
    text = dumps(items, fmt)
    if out is None or str(out) == "-":
        sys.stdout.write(text)
    else:
        p = Path(out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    return text


def read_records(path: str | Path) -> list[Any]:
    """Read JSONL, a JSON array/object, or CSV (as dicts of strings)."""
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    if p.suffix.lower() == ".csv":
        return list(csv.DictReader(io.StringIO(text)))
    s = text.strip()
    if not s:
        return []
    if s.startswith("["):
        return json.loads(s)
    try:
        obj = json.loads(s)
        return [obj]
    except json.JSONDecodeError:
        pass
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{p.name}:{i}: invalid JSON line ({exc.msg})") from exc
    return out


def read_scenarios(path: str | Path) -> list[Scenario]:
    """Read scenarios; plain records (no ``input`` key) are wrapped as scenarios."""
    out = []
    for i, rec in enumerate(read_records(path)):
        if isinstance(rec, dict) and "input" in rec and "id" in rec:
            out.append(Scenario.from_dict(rec))
        else:
            out.append(Scenario(id=f"record-{i + 1:04d}", kind="record", category="record", input=rec))
    return out
