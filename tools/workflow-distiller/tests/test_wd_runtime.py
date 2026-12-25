from __future__ import annotations

import json

import pytest

from workflow_distiller import runtime as rt


def test_prompt_text_flattens_messages():
    msgs = [{"role": "system", "content": "Be brief."},
            {"role": "user", "content": [{"type": "text", "text": "Hi"}, {"type": "text", "text": "!"}]}]
    assert rt.prompt_text(msgs) == "system: Be brief.\nuser: Hi!"
    assert rt.prompt_text("plain") == "plain"


@pytest.mark.parametrize("text,expected", [
    ("total 1,234.50 and 7", [1234.5, 7.0]),
    ("ORD-123 costs -4.5", [-4.5]),          # digits glued to a word are not numbers
    ("1,2,3", [1.0, 2.0, 3.0]),
    ("v1.2 nothing", []),
])
def test_numbers(text, expected):
    assert rt.numbers(text) == expected


@pytest.mark.parametrize("value,fmt,expected", [
    (37.5, {"decimals": 2}, "37.50"),
    (2.675, {"decimals": 2}, "2.68"),                       # half-up, not banker's
    (1234.5, {"decimals": 2, "grouping": True, "prefix": "EUR "}, "EUR 1,234.50"),
    (18.0, {"decimals": None}, "18"),
    (0.125, {"decimals": None}, "0.125"),
    (1234567.0, {"decimals": None, "grouping": True}, "1,234,567"),
    (12.5, {"decimals": 0, "suffix": "%"}, "13%"),
])
def test_format_number(value, fmt, expected):
    assert rt.format_number(value, fmt) == expected


def test_arithmetic_ops():
    src = {"kind": "prompt"}
    fmt = {"decimals": None}
    assert rt.arithmetic("a 10 b 4", {}, op="diff", source=src, fmt=fmt) == "6"
    assert rt.arithmetic("a 10 b 4", {}, op="rdiff", source=src, fmt=fmt) == "-6"
    assert rt.arithmetic("200 and 15", {}, op="percent_of", source=src, fmt=fmt) == "30"
    assert rt.arithmetic("50 of 200", {}, op="share", source=src, fmt=fmt) == "25"
    assert rt.arithmetic("80 to 100", {}, op="pct_change", source=src, fmt=fmt) == "25"
    assert rt.arithmetic("1 2 3 4", {}, op="mean", source=src, fmt=fmt) == "2.5"
    assert rt.arithmetic("x 3 y 9 z 5", {}, op="diff", source=src, fmt=fmt, indices=[1, 0]) == "6"
    assert rt.arithmetic("only 3", {}, op="ratio", source=src, fmt=fmt) is None
    assert rt.arithmetic("3 and 0", {}, op="ratio", source=src, fmt=fmt) is None


def test_selectors():
    p = 'Classify "hello world" quickly.\nText: the body'
    assert rt.select({"kind": "quoted", "index": 0}, p, {}) == "hello world"
    assert rt.select({"kind": "after", "marker": ": "}, p, {}) == "the body"
    assert rt.select({"kind": "last_line"}, p, {}) == "Text: the body"
    assert rt.select({"kind": "slot", "name": "x"}, p, {"x": "X"}) == "X"
    assert rt.select({"kind": "slots", "names": ["a", "b"], "sep": "|"}, p, {"a": "1", "b": "2"}) == "1|2"
    assert rt.select({"kind": "quoted", "index": 3}, p, {}) is None


def test_json_ops():
    doc = {"id": 7, "user": {"name": "Ann"}, "items": [{"sku": "a"}, {"sku": "b"}]}
    prompt = "Record:\n" + json.dumps(doc)
    src = {"kind": "prompt"}
    assert rt.json_op(prompt, {}, source=src, op="get", style={}, path=["user", "name"]) == "Ann"
    assert rt.json_op(prompt, {}, source=src, op="pluck", style={}, path=["items"], key="sku") == '["a", "b"]'
    out = rt.json_op(prompt, {}, source=src, op="project", style={"separators": [",", ":"]},
                     fields=[["who", ["user", "name"]], ["id", ["id"]]])
    assert out == '{"who":"Ann","id":7}'
    assert rt.json_op(prompt, {}, source=src, op="get", style={}, path=["missing"]) is None
    assert rt.json_op("no json here", {}, source=src, op="get", style={}, path=["id"]) is None


@pytest.mark.parametrize("op,text,expected", [
    ("upper", "ab-1", "AB-1"), ("lower", "AbC", "abc"), ("title", "hello big world", "Hello Big World"),
    ("snake", "Hello World-Again", "hello_world_again"), ("kebab", "fooBar baz", "foo-bar-baz"),
    ("camel", "make it so", "makeItSo"), ("pascal", "make it so", "MakeItSo"), ("strip_punct", ' "hi!" ', "hi"),
])
def test_case(op, text, expected):
    assert rt.case(text, op) == expected


def test_dates():
    assert rt.parse_date("March 5, 2026", "%B %d, %Y") == (2026, 3, 5)
    assert rt.parse_date("05/03/2026", "%d/%m/%Y") == (2026, 3, 5)
    assert rt.parse_date("Sept 5, 2026", "%b %d, %Y") is None
    assert rt.parse_date("2026-13-01", "%Y-%m-%d") is None
    assert rt.format_date((2026, 3, 5), "%B %-d, %Y") == "March 5, 2026"
    assert rt.format_date((2026, 3, 5), "%d.%m.%y") == "05.03.26"
    assert rt.date_format("x", {"d": "20260305"}, source={"kind": "slot", "name": "d"}, in_format="%Y%m%d",
                          out_format="%Y-%m-%d") == "2026-03-05"


def test_sort_and_fill():
    src = {"kind": "slot", "name": "l"}
    assert rt.sort_list("", {"l": "b, a, B, c"}, source=src, in_format={"type": "split", "sep": ", "},
                        out_format={"type": "join", "sep": ", "}, dedupe=True, order="asc", key="casefold") == "a, b, c"
    assert rt.sort_list("", {"l": "[10, 9, 100]"}, source=src, in_format={"type": "json"},
                        out_format={"type": "json", "numbers": True}, dedupe=False, order="desc",
                        key="number") == "[100, 10, 9]"
    parts = [{"lit": "Dear "}, {"slot": "n", "op": "title"}, {"lit": "!"}]
    assert rt.fill("", {"n": "ann lee"}, parts=parts) == "Dear Ann Lee!"
    assert rt.fill("", {}, parts=parts) is None


def test_apply_abstains_on_bad_spec_or_input():
    assert rt.apply({"kind": "nope"}, "p", {}) is None
    assert rt.apply({"kind": "arithmetic", "op": "sum"}, "p", {}) is None  # missing params
    assert rt.apply({"kind": "constant", "value": "ok"}, "anything", {}) == "ok"
    assert rt.apply({"kind": "lookup", "source": {"kind": "prompt"}, "table": {"a": "b"}}, "zzz", {}) is None
