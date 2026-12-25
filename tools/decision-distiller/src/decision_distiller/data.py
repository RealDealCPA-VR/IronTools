"""Loading historical decisions, type inference, derived date features and the encoding schema."""
from __future__ import annotations

import csv
import io
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from ._runtime import (  # noqa: F401 - re-exported
    DAYS,
    FALSE_TOKENS,
    MISSING_TOKENS,
    TRUE_TOKENS,
    date_features,
    encode_value,
    is_missing,
    parse_bool,
    parse_date,
    parse_number,
)

DATE_DERIVED = {"dow": "categorical", "month": "numeric", "day": "numeric", "month_end": "categorical",
                "quarter_end": "categorical", "days_to_month_end": "numeric"}


@dataclass
class Column:
    name: str
    kind: str  # numeric | boolean | date | categorical
    missing: int = 0
    distinct: int = 0
    examples: list[str] = field(default_factory=list)


@dataclass
class Feature:
    name: str
    kind: str  # numeric | categorical (booleans become categorical "true"/"false")
    source: str
    derived: str | None = None  # date part


@dataclass
class Schema:
    columns: list[Column]
    features: list[Feature]
    label: str
    rationale: str | None = None
    weight: str | None = None
    id: str | None = None
    date: str | None = None

    def feature(self, name: str) -> Feature:
        for f in self.features:
            if f.name == name:
                return f
        raise KeyError(name)

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)

    def encode(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Turn a raw record into feature values (float, str or None for missing)."""
        out: dict[str, Any] = {}
        cols = {c.name: c for c in self.columns}
        for f in self.features:
            out[f.name] = encode_value(raw.get(f.source), cols[f.source].kind, f.derived)
        return out

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Schema":
        return cls(columns=[Column(**c) for c in d["columns"]], features=[Feature(**f) for f in d["features"]],
                   label=d["label"], rationale=d.get("rationale"), weight=d.get("weight"), id=d.get("id"),
                   date=d.get("date"))


@dataclass
class Dataset:
    schema: Schema
    X: list[dict[str, Any]]
    y: list[str]
    w: list[float]
    rationales: list[str | None]
    ids: list[str]
    raw: list[dict[str, Any]]
    dropped: int = 0

    def __len__(self) -> int:
        return len(self.y)

    @property
    def classes(self) -> list[str]:
        return sorted(set(self.y))

    def subset(self, idx: Sequence[int]) -> "Dataset":
        return Dataset(self.schema, [self.X[i] for i in idx], [self.y[i] for i in idx], [self.w[i] for i in idx],
                       [self.rationales[i] for i in idx], [self.ids[i] for i in idx], [self.raw[i] for i in idx])


# --------------------------------------------------------------------------- IO


def _parse_ndjson(text: str, path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip():
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{i}: invalid JSON: {exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"{path}:{i}: expected a JSON object, got {type(obj).__name__}")
            rows.append(obj)
    return rows


def read_table(path: str | Path) -> list[dict[str, Any]]:
    """Read CSV (header row) or JSONL/JSON (list of objects)."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"data file not found: {path}")
    text = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix in (".jsonl", ".ndjson"):
        return _parse_ndjson(text, path)
    if suffix == ".json":
        stripped = text.lstrip()
        if not stripped:
            return []
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            if not stripped.startswith("["):
                return _parse_ndjson(text, path)
            raise ValueError(f"{path}: invalid JSON: {exc}") from exc
        if not isinstance(data, list):
            raise ValueError(f"{path}: expected a JSON list of records")
        for i, item in enumerate(data, 1):
            if not isinstance(item, dict):
                raise ValueError(f"{path}: record {i} must be a JSON object, got {type(item).__name__}")
        return data
    reader = csv.DictReader(io.StringIO(text, newline=""))
    rows: list[dict[str, Any]] = []
    for i, r in enumerate(reader, 2):
        if None in r:
            raise ValueError(f"{path}:{i}: row has extra columns beyond header")
        rows.append(dict(r))
    return rows


def write_table(rows: Iterable[dict[str, Any]], path: str | Path) -> int:
    rows = list(rows)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    if suffix in (".jsonl", ".ndjson"):
        with open(path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return len(rows)
    if suffix == ".json":
        path.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return len(rows)
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})
    return len(rows)


# --------------------------------------------------------------------------- inference


def infer_kind(values: Iterable[Any]) -> str:
    present = [v for v in values if not is_missing(v)]
    if not present:
        return "categorical"
    if all(isinstance(v, bool) or parse_bool(v) is not None for v in present) and \
            any(isinstance(v, bool) or (isinstance(v, str) and not v.strip().isdigit()) for v in present):
        return "boolean"
    if all(parse_number(v) is not None for v in present):
        return "numeric"
    if all(parse_date(v) is not None for v in present):
        return "date"
    return "categorical"


def infer_schema(rows: list[dict[str, Any]], label: str, *, rationale: str | None = None, weight: str | None = None,
                 id_col: str | None = None, ignore: Iterable[str] = (), date_col: str | None = None,
                 kinds: dict[str, str] | None = None) -> Schema:
    if not rows:
        raise ValueError("no rows")
    names: list[str] = []
    for r in rows:
        for k in r:
            if k not in names:
                names.append(k)
    if label not in names:
        raise ValueError(f"label column {label!r} not found; columns: {', '.join(names)}")
    for opt, what in ((rationale, "rationale"), (weight, "weight"), (id_col, "id")):
        if opt and opt not in names:
            raise ValueError(f"{what} column {opt!r} not found")
    skip = {label, rationale, weight, id_col, *ignore} - {None}
    columns, features = [], []
    valid_kinds = {"numeric", "boolean", "date", "categorical"}
    for name in names:
        values = [r.get(name) for r in rows]
        kind = (kinds or {}).get(name) or infer_kind(values)
        if kind not in valid_kinds:
            raise ValueError(f"column {name!r}: invalid kind {kind!r}; expected one of {', '.join(sorted(valid_kinds))}")
        present = [v for v in values if not is_missing(v)]
        norm_present = [str(v).strip() for v in present]
        col = Column(name, kind, missing=len(values) - len(present), distinct=len(set(norm_present)),
                     examples=list(dict.fromkeys(norm_present))[:3])
        columns.append(col)
        if name in skip:
            continue
        if kind == "date":
            for part, fkind in DATE_DERIVED.items():
                features.append(Feature(f"{name}.{part}", fkind, name, part))
        elif kind == "numeric":
            features.append(Feature(name, "numeric", name))
        else:
            if kind == "categorical" and col.distinct > max(50, 0.5 * len(present)) and len(present) > 20:
                continue  # free text / identifiers carry no reusable signal
            features.append(Feature(name, "categorical", name))
    return Schema(columns, features, label, rationale, weight, id_col, date_col)


def build_dataset(rows: list[dict[str, Any]], label: str, *, schema: Schema | None = None, **kwargs: Any) -> Dataset:
    schema = schema or infer_schema(rows, label, **kwargs)
    X, y, w, rats, ids, raw = [], [], [], [], [], []
    dropped = 0
    for i, r in enumerate(rows):
        lab = r.get(schema.label)
        if is_missing(lab):
            dropped += 1
            continue
        X.append(schema.encode(r))
        y.append(str(lab).strip())
        wt = parse_number(r.get(schema.weight)) if schema.weight else 1.0
        w.append(wt if wt is not None and wt > 0 else 1.0)
        rv = r.get(schema.rationale) if schema.rationale else None
        rats.append(None if is_missing(rv) else str(rv))
        ids.append(str(r.get(schema.id)) if schema.id and not is_missing(r.get(schema.id)) else str(i))
        raw.append(r)
    return Dataset(schema, X, y, w, rats, ids, raw, dropped)


def load_dataset(path: str | Path, label: str, **kwargs: Any) -> Dataset:
    return build_dataset(read_table(path), label, **kwargs)
