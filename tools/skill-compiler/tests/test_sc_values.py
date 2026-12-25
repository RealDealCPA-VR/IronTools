from __future__ import annotations

import pytest

from skill_compiler.values import (
    Context,
    EvalError,
    candidates,
    describe,
    evaluate,
    refs_in,
    same,
    template_candidates,
    sources,
    truthy,
)


def ctx() -> Context:
    c = Context(params={"dir": "./inv", "limit": 5, "flag": True})
    c.set_output("s1", ["a.json", "b.json"])
    c.set_output("s2", {"path": "/out/report.txt", "items": [{"id": 101, "name": "alpha"}]})
    c.set_output("s3", "200.00")
    c.collections["L1.s4"] = ["120.50", "79.50"]
    return c


def test_evaluate_all_forms() -> None:
    c = ctx()
    c.item, c.index = {"id": 7, "name": "x"}, 1
    assert evaluate({"const": [1, 2]}, c) == [1, 2]
    assert evaluate({"ref": "params.dir"}, c) == "./inv"
    assert evaluate({"ref": "s2", "path": ["items", 0, "name"]}, c) == "alpha"
    assert evaluate({"ref": "item", "path": ["id"]}, c) == 7
    assert evaluate({"ref": "index"}, c) == 1
    assert evaluate({"template": [{"ref": "params.dir"}, {"lit": "/"}, {"ref": "s1", "path": [1]}]}, c) == "./inv/b.json"
    assert evaluate({"template": [{"lit": "n="}, {"ref": "params.limit"}]}, c) == "n=5"
    assert evaluate({"join": {"ref": "L1.s4"}, "sep": ", "}, c) == "120.50, 79.50"
    assert evaluate({"len": {"ref": "s1"}}, c) == 2
    assert evaluate({"num": {"ref": "s3"}, "as": "float"}, c) == 200.0
    assert evaluate({"num": {"ref": "s3"}, "as": "int"}, c) == 200
    assert evaluate({"basename": {"ref": "s2", "path": ["path"]}}, c) == "report.txt"
    assert evaluate({"dirname": {"ref": "s2", "path": ["path"]}}, c) == "/out"
    assert evaluate({"object": {"a": {"ref": "params.flag"}}, }, c) == {"a": True}
    assert evaluate({"array": [{"const": 1}, {"ref": "params.limit"}]}, c) == [1, 5]


@pytest.mark.parametrize("expr", [
    {"ref": "params.nope"}, {"ref": "s9"}, {"ref": "item"}, {"ref": "s1", "path": [5]},
    {"ref": "s2", "path": ["missing"]}, {"len": {"ref": "params.limit"}}, {"num": {"ref": "params.dir"}},
    {"join": {"ref": "s3"}}, {"bogus": 1},
])
def test_evaluate_errors(expr: dict) -> None:
    with pytest.raises(EvalError):
        evaluate(expr, ctx())


def test_exact_candidates_prefer_params_and_paths() -> None:
    c = ctx()
    assert candidates("./inv", c)[0] == {"ref": "params.dir"}
    assert candidates(101, c)[0] == {"ref": "s2", "path": ["items", 0, "id"]}
    assert candidates(["a.json", "b.json"], c)[0] == {"ref": "s1"}


def test_trivial_values_not_bound_to_outputs() -> None:
    c = Context(params={})
    c.set_output("s1", {"ok": True, "count": 1})
    assert candidates(True, c) == []
    assert candidates(1, c) == []


def test_numeric_len_and_join_candidates() -> None:
    c = ctx()
    assert {"num": {"ref": "s3"}, "as": "float"} in candidates(200.0, c)
    assert {"len": {"ref": "s1"}} in candidates(2, c)
    assert candidates("120.50, 79.50", c)[0] == {"join": {"ref": "L1.s4"}, "sep": ", "}


def test_template_candidates_cover_and_boundaries() -> None:
    c = ctx()
    t = candidates("./inv/report-200.00.txt", c)
    assert {"template": [{"ref": "params.dir"}, {"lit": "/report-"}, {"ref": "s3"}, {"lit": ".txt"}]} in t
    # "5" (params.limit) must not match inside "250" or "v5x"
    assert template_candidates("total 250 v5x", sources(c)) == []
    assert template_candidates("limit 5 items", sources(c)) == [
        {"template": [{"lit": "limit "}, {"ref": "params.limit"}, {"lit": " items"}]}]


def test_basename_candidate() -> None:
    c = Context(params={"src": "/etc/app/config.yaml", "dest": "/backups"})
    assert {"template": [{"ref": "params.dest"}, {"lit": "/"}, {"basename": {"ref": "params.src"}}]} in \
        candidates("/backups/config.yaml", c)


def test_helpers() -> None:
    assert same(1, 1.0) and not same(True, 1) and same({"a": [1]}, {"a": [1]})
    assert truthy("yes") and not truthy("false") and not truthy("") and not truthy(0)
    expr = {"template": [{"ref": "params.dir"}, {"lit": "\n"}, {"join": {"ref": "L1.s4"}, "sep": ","}]}
    assert refs_in(expr) == {"params.dir", "L1.s4"}
    assert describe(expr) == "\"{params.dir}\\n{join(L1.s4, ',')}\""
    assert describe({"num": {"ref": "s3"}, "as": "int"}) == "int(s3)"


def test_same_distinguishes_nested_bool_and_int() -> None:
    assert not same({"flag": True}, {"flag": 1})
    assert not same({"flag": False}, {"flag": 0})
    assert not same([True, 2], [1, 2])
    assert same({"flag": True, "n": 1}, {"flag": True, "n": 1.0})


def test_index_rejects_bool_and_num_rejects_non_finite() -> None:
    c = ctx()
    with pytest.raises(EvalError):
        evaluate({"ref": "s1", "path": [True]}, c)
    for bad in ("inf", "-inf", "nan", "NaN"):
        with pytest.raises(EvalError):
            evaluate({"num": {"const": bad}, "as": "int"}, c)
        with pytest.raises(EvalError):
            evaluate({"num": {"const": bad}, "as": "float"}, c)
    assert evaluate({"template": []}, c) == ""
    with pytest.raises(EvalError):
        evaluate({"template": "not-a-list"}, c)


def test_dirname_root_file_and_comma_non_numbers() -> None:
    c = Context(params={"root_file": "/file.txt", "csv": "1,2,3", "amount": "1,200.50"})
    assert evaluate({"dirname": {"ref": "params.root_file"}}, c) == "/"
    assert {"num": {"ref": "params.csv"}, "as": "int"} not in candidates(123, c)
    assert {"num": {"ref": "params.amount"}, "as": "float"} in candidates(1200.5, c)


def test_sources_large_output_preserves_params_and_derived() -> None:
    c = Context(params={"src": "/etc/app/config.yaml", "dest": "/backups"})
    c.set_output("s1", {f"k{i}": f"val-{i}" for i in range(60)})
    c.set_output("s2", [f"item-{i}" for i in range(60)])
    # Huge deeply-nested output that would otherwise exceed MAX_SOURCES
    c.set_output("s3", {f"g{i}": [f"v{i}_{j}" for j in range(60)] for i in range(60)})
    srcs = sources(c)
    exprs = [s.expr for s in srcs]
    assert {"ref": "params.src"} in exprs
    assert {"basename": {"ref": "params.src"}} in exprs
