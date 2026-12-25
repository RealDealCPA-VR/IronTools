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


def test_prompt_text_handles_none_and_null_content():
    assert rt.prompt_text(None) == ""
    assert rt.prompt_text([{"role": "assistant", "content": None}]) == "assistant: "
    assert rt.prompt_text([{"role": "user", "content": [{"type": "text", "text": None}, "ok"]}]) == "user: ok"


def test_numbers_grouped_with_trailing_comma():
    assert rt.numbers("Items: 1,234, 5,678.") == [1234.0, 5678.0]
    assert rt.numbers("1,000,000,") == [1000000.0]
    assert rt.numbers("-1,234, -5,678") == [-1234.0, -5678.0]


def test_format_number_precision_zero_and_nonfinite():
    assert rt.format_number(1e-7, {"decimals": None}) == "0.0000001"
    assert rt.format_number(0.12345678, {"decimals": None}) == "0.12345678"
    assert rt.format_number(-1e-12, {"decimals": None}) == "0"
    assert rt.format_number(-0.001, {"decimals": 2}) == "0.00"
    with pytest.raises(ValueError):
        rt.format_number(float("inf"), {"decimals": 2})
    with pytest.raises(ValueError):
        rt.format_number(1.5, {"decimals": -1})
    big = "1" + "0" * 200
    assert rt.arithmetic(f"{big} and {big}", {}, op="product", source={"kind": "prompt"}, fmt={"decimals": 2}) is None
    assert rt.arithmetic("10 and 20", {}, op="sum", source={"kind": "prompt"}, fmt={"decimals": 2},
                         indices=[-5]) is None


def test_parse_date_rejects_invalid_calendar_dates():
    assert rt.parse_date("2026-02-31", "%Y-%m-%d") is None
    assert rt.parse_date("2026-04-31", "%Y-%m-%d") is None
    assert rt.parse_date("2025-02-29", "%Y-%m-%d") is None
    assert rt.parse_date("2024-02-29", "%Y-%m-%d") == (2024, 2, 29)


def test_json_op_rejects_non_list_pluck_and_bool_index():
    assert rt.json_op('{"x": {}}', {}, source={"kind": "prompt"}, op="pluck", style={}, path=["x"], key="a") is None
    assert rt.json_op('{"x": "abc"}', {}, source={"kind": "prompt"}, op="pluck", style={}, path=["x"], key="a") is None
    with pytest.raises(KeyError):
        rt.get_path(["zero", "one"], [True])


def test_select_slots_requires_all_named_slots_and_bad_regex_abstains():
    assert rt.select({"kind": "slots", "names": ["a", "b"]}, "", {"a": "1"}) is None
    assert rt.match_slots("[unclosed", "abc") is None
    assert rt.extract("abc", {}, source={"kind": "prompt"}, pattern="abc") is None  # no capture group


def test_unicode_words_acronyms_and_empty_json_sort():
    assert {"café", "remboursement"} <= rt.words("Demande de remboursement au café!")
    assert rt.case("HTTPServer", "snake") == "http_server"
    assert rt.sort_list("[]", {}, source={"kind": "prompt"}, in_format={"type": "json"},
                        out_format={"type": "json"}, dedupe=False, order="asc") == "[]"
