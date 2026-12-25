from __future__ import annotations

import datetime as dt

import pytest

from decision_distiller.data import (
    build_dataset,
    date_features,
    infer_kind,
    infer_schema,
    is_missing,
    load_dataset,
    parse_bool,
    parse_date,
    parse_number,
    read_table,
    write_table,
)


@pytest.mark.parametrize("raw,expected", [
    ("1200", 1200.0), ("1,200.50", 1200.5), ("$1,200", 1200.0), ("12%", 12.0), ("(500)", -500.0),
    ("-3.5", -3.5), ("1e3", 1000.0), (7, 7.0), (2.5, 2.5), ("€99", 99.0),
])
def test_parse_number(raw, expected):
    assert parse_number(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw", ["abc", "12abc", "", "1,2,3x", True, None, "2025-01-01", "$"])
def test_parse_number_rejects(raw):
    assert parse_number(raw) is None


def test_bool_date_missing():
    assert parse_bool("Yes") is True and parse_bool("f") is False and parse_bool("maybe") is None
    assert parse_date("2025-03-31") == dt.date(2025, 3, 31)
    assert parse_date("2025-03-31T10:20:00Z") == dt.date(2025, 3, 31)
    assert parse_date("03/31/2025") == dt.date(2025, 3, 31)
    assert parse_date("31.03.2025") == dt.date(2025, 3, 31)
    assert parse_date("not a date") is None and parse_date("2025") is None
    for m in ("", "NA", "n/a", "null", None, float("nan"), "?"):
        assert is_missing(m)
    assert not is_missing("none")  # a legitimate category value (e.g. po_match = none)
    assert not is_missing(0)


def test_date_features():
    f = date_features(dt.date(2025, 3, 30))  # Sunday, 1 day before quarter end
    assert f["dow"] == "Sun" and f["month"] == 3.0 and f["day"] == 30.0
    assert f["month_end"] == "true" and f["quarter_end"] == "true" and f["days_to_month_end"] == 1.0
    g = date_features(dt.date(2024, 2, 10))
    assert g["month_end"] == "false" and g["days_to_month_end"] == 19.0  # leap year


def test_infer_kind():
    assert infer_kind(["1", "2,000", "", "$3"]) == "numeric"
    assert infer_kind(["yes", "no", "NA"]) == "boolean"
    assert infer_kind(["1", "0", "1"]) == "numeric"  # 0/1 stays numeric
    assert infer_kind(["2025-01-01", "2025-02-03"]) == "date"
    assert infer_kind(["a", "b", "1"]) == "categorical"
    assert infer_kind([None, ""]) == "categorical"


def _rows():
    return [{"id": str(i), "amount": f"${100 * i:,}", "ok": "yes" if i % 2 else "no", "when": f"2025-01-{i + 1:02d}",
             "dept": "a" if i < 5 else "b", "note": f"free text {i}", "label": "x" if i < 5 else "y",
             "w": "2" if i == 0 else ""} for i in range(10)]


def test_schema_and_encoding():
    ds = build_dataset(_rows(), "label", rationale="note", id_col="id", weight="w")
    names = [f.name for f in ds.schema.features]
    assert "amount" in names and "ok" in names and "dept" in names
    assert "when.dow" in names and "when.month_end" in names
    assert "note" not in names and "id" not in names and "label" not in names and "w" not in names
    # weight column was inferred numeric but is excluded from features
    x0 = ds.X[0]
    assert x0["amount"] == 0.0 and x0["ok"] == "false" and x0["when.dow"] == "Wed"
    assert ds.w[0] == 2.0 and ds.w[1] == 1.0
    assert ds.rationales[3] == "free text 3" and ds.ids[3] == "3"
    enc = ds.schema.encode({"amount": "", "ok": "maybe", "when": "garbage", "dept": " b "})
    assert enc["amount"] is None and enc["ok"] is None and enc["when.dow"] is None and enc["dept"] == "b"
    # schema round trip
    from decision_distiller.data import Schema
    s2 = Schema.from_dict(ds.schema.to_dict())
    assert s2.encode(_rows()[3]) == ds.schema.encode(_rows()[3])


def test_unlabelled_rows_dropped_and_errors():
    rows = _rows()
    rows[2]["label"] = ""
    ds = build_dataset(rows, "label")
    assert len(ds) == 9 and ds.dropped == 1
    with pytest.raises(ValueError, match="label column"):
        infer_schema(rows, "nope")
    with pytest.raises(ValueError, match="rationale column"):
        infer_schema(rows, "label", rationale="nope")


def test_high_cardinality_text_column_skipped():
    rows = [{"memo": f"unique memo {i}", "v": str(i % 3), "label": "a" if i % 2 else "b"} for i in range(60)]
    schema = infer_schema(rows, "label")
    assert [f.name for f in schema.features] == ["v"]


def test_read_write_roundtrip(tmp_path):
    rows = _rows()
    for ext in ("csv", "jsonl"):
        p = tmp_path / f"d.{ext}"
        assert write_table(rows, p) == 10
        back = read_table(p)
        assert len(back) == 10 and back[3]["dept"] == "a"
    (tmp_path / "list.json").write_text('[{"a": 1, "label": "x"}, {"a": 2, "label": "y"}]', encoding="utf-8")
    assert len(read_table(tmp_path / "list.json")) == 2
    ds = load_dataset(tmp_path / "d.jsonl", "label")
    assert len(ds) == 10
    with pytest.raises(FileNotFoundError):
        read_table(tmp_path / "missing.csv")
    (tmp_path / "bad.jsonl").write_text('{"a": 1}\n{oops\n', encoding="utf-8")
    with pytest.raises(ValueError, match="bad.jsonl:2"):
        read_table(tmp_path / "bad.jsonl")


def test_parse_number_and_bool_edge_cases():
    import math

    for bad in ("(500", "500)", "($100", "1e500", "-1e500", float("nan"), float("inf"), float("-inf")):
        assert parse_number(bad) is None
    z = parse_number("(0)")
    assert z == 0.0 and math.copysign(1.0, z) == 1.0
    for bad_bool in (42, -1, 2.0, 0.5, float("nan"), float("inf")):
        assert parse_bool(bad_bool) is None
    assert parse_bool(1) is True and parse_bool(0) is False
    assert infer_kind(["yes", 2, 3]) == "categorical"
    assert infer_kind([True, 50, 100]) == "categorical"
    assert parse_date("2025-03-31T10:20:00z") == dt.date(2025, 3, 31)
    assert parse_date("2025-03-31 10:20") == dt.date(2025, 3, 31)


def test_csv_multiline_json_array_and_malformed_inputs(tmp_path):
    import json

    ml = tmp_path / "multiline.csv"
    ml.write_text('id,note,label\n1,"line one\nline two",approve\n2,ok,reject\n', encoding="utf-8")
    rows = read_table(ml)
    assert len(rows) == 2 and rows[0]["note"] == "line one\nline two"

    extra = tmp_path / "extra.csv"
    extra.write_text("a,b\n1,2,3\n", encoding="utf-8")
    with pytest.raises(ValueError, match="extra columns"):
        read_table(extra)

    js_path = tmp_path / "out.json"
    assert write_table([{"a": 1, "label": "x"}, {"a": 2, "label": "y"}], js_path) == 2
    parsed = json.loads(js_path.read_text(encoding="utf-8"))
    assert isinstance(parsed, list) and len(parsed) == 2
    assert read_table(js_path) == parsed

    (tmp_path / "scalar.jsonl").write_text("123\n", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        read_table(tmp_path / "scalar.jsonl")

    (tmp_path / "nonobj.json").write_text("[1, 2]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        read_table(tmp_path / "nonobj.json")

    (tmp_path / "obj.json").write_text('{"a": 1}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="JSON list"):
        read_table(tmp_path / "obj.json")

    with pytest.raises(ValueError, match="invalid kind"):
        infer_schema([{"a": 1, "y": "x"}], "y", kinds={"a": "float"})
