from __future__ import annotations

import importlib.util
import json

import pytest

from model_profiler import (
    CostModel,
    CostRate,
    ItemResult,
    Weights,
    aggregate,
    build_routing_table,
    compare_models,
    pareto_front,
    route_from_file,
    run_benchmark,
)
from model_profiler.metrics import ALL
from model_profiler.report import render_html, render_json, render_markdown, svg_grouped_bars


def _r(model, item, cat, passed, lat, tin=10, tout=20, ok=True):
    return ItemResult(model=model, item_id=item, category=cat, ok=ok, passed=passed, score=float(passed),
                      latency_ms=lat, tokens_in=tin, tokens_out=tout, tokens_per_sec=tout / (lat / 1000) if lat else 0.0)


@pytest.fixture()
def synthetic():
    rs = []
    for i in range(20):
        rs.append(_r("fast", f"m{i}", "math", i < 10, 100 + i))
        rs.append(_r("slow", f"m{i}", "math", i < 19, 1000 + i))
        rs.append(_r("fast", f"c{i}", "code", i < 15, 100))
        rs.append(_r("slow", f"c{i}", "code", i < 16, 1000))
    rs.append(_r("fast", "c-err", "code", False, 0, ok=False))
    return rs


def test_aggregate_metrics(synthetic):
    cost = CostModel({"slow": CostRate(per_1k_out=1.0)}, default=CostRate(per_hour=36.0))
    m = aggregate(synthetic, cost_model=cost)
    fm = m[("fast", "math")]
    assert fm.n == 20 and fm.accuracy == 0.5 and fm.acc_low < 0.5 < fm.acc_high
    assert fm.latency_p50_ms == pytest.approx(109.5)
    fc = m[("fast", "code")]
    assert fc.n == 21 and fc.n_ok == 20 and fc.failure_rate == pytest.approx(1 / 21)
    assert m[("slow", "math")].cost_per_item == pytest.approx(0.02)
    assert m[("fast", "math")].cost_per_item == pytest.approx(109.5 / 3_600_000 * 36)
    assert m[("slow", ALL)].n == 40
    assert m[("slow", ALL)].cost_per_correct == pytest.approx(0.02 * 40 / 35)
    assert CostModel.from_dict(cost.to_dict()).rate("slow").per_1k_out == 1.0


def test_compare_models(synthetic):
    cmp = compare_models(synthetic, "slow", "fast")
    assert cmp["math"].diff == pytest.approx(0.45) and cmp["math"].significant
    assert not cmp["code"].significant
    assert cmp[ALL].n == 40  # c-err only exists for fast
    with pytest.raises(KeyError):
        compare_models(synthetic, "slow", "ghost")
    only = compare_models(synthetic, "slow", "fast", category="code")
    assert set(only) == {"code", ALL}


def test_pareto_front():
    pts = [("a", 0.9, 1000), ("b", 0.8, 100), ("c", 0.7, 500), ("d", 0.9, 1200)]
    assert sorted(pareto_front(pts)) == ["a", "b"]
    assert pareto_front([("x", 0.5, 10)]) == ["x"]


def test_weights_parse():
    w = Weights.parse("quality=2, latency=0.5,cost=1")
    assert (w.quality, w.latency, w.cost) == (2, 0.5, 1)
    assert Weights.parse(None) == Weights()
    with pytest.raises(ValueError):
        Weights.parse("speed=1")


def test_routing_quality_vs_latency(synthetic):
    m = aggregate(synthetic)
    quality_only = build_routing_table(m, weights=Weights(quality=1, latency=0), results=synthetic)
    assert quality_only.route("math") == "slow" and quality_only.routes["math"].significant is True
    assert quality_only.route("code") == "slow"
    assert "not statistically significant" in quality_only.routes["code"].reason
    speedy = build_routing_table(m, weights=Weights(quality=1, latency=0.5), results=synthetic)
    assert speedy.route("code") == "fast"  # 75% at 1/10 the latency beats 80%
    assert speedy.route("math") == "slow"  # 95% vs 50% is worth the wait
    gated = build_routing_table(m, weights=Weights(quality=1, latency=5), min_accuracy=0.9)
    assert gated.route("math") == "slow"
    assert "accuracy >= 0.9" in gated.routes["math"].reason
    nobody = build_routing_table(m, min_accuracy=0.99)
    assert "no model reaches" in nobody.routes["code"].reason
    assert quality_only.route("unknown") == quality_only.default
    assert quality_only.route("unknown", default="x") == "x"
    assert quality_only.routes["math"].fallbacks == ["fast"]


def test_routing_exports(tmp_path, synthetic):
    table = build_routing_table(aggregate(synthetic), results=synthetic)
    jpath, ppath = tmp_path / "routes.json", tmp_path / "route_helper.py"
    table.save_json(jpath)
    table.save_python(ppath)
    data = json.loads(jpath.read_text(encoding="utf-8"))
    assert set(data["routes"]) == {"math", "code"} and data["default"] == table.default
    assert route_from_file(jpath, "math") == table.route("math")
    assert route_from_file(jpath, "nope") == table.default
    spec = importlib.util.spec_from_file_location("route_helper", ppath)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.route("math") == table.route("math")
    assert mod.route("zzz") == table.default and mod.route("zzz", "fallback") == "fallback"
    assert mod.fallbacks("code") and mod.categories() == ["code", "math"]


def test_reports(synthetic):
    m = aggregate(synthetic)
    table = build_routing_table(m, results=synthetic)
    meta = {"run_id": "r<1>", "status": "complete", "started": 1766600000}
    md = render_markdown(m, synthetic, meta=meta, routing=table)
    assert "# Model Capability Profile" in md and "| math |" in md and "## Routing table" in md
    assert "**" in md and "Sample failures" in md and "c-err" in md
    html = render_html(m, synthetic, meta=meta, routing=table)
    assert html.startswith("<!DOCTYPE html>") and html.count("<svg") == 2
    assert "r&lt;1&gt;" in html and "<script" not in html and "http://" not in html.replace(
        'xmlns="http://www.w3.org/2000/svg"', "")
    data = json.loads(render_json(m, meta=meta, routing=table))
    assert data["routing"]["routes"]["math"]["model"] in ("fast", "slow")
    assert svg_grouped_bars([], [], {}).startswith("<svg")


def test_end_to_end_mock_routing_prefers_specialists(tmp_path):
    s = run_benchmark(["mock:swift-3b", "mock:atlas-8b", "mock:sage-14b"], suites=["reasoning", "tool_call"],
                      out=str(tmp_path / "r"), allow_exec=False)
    m = aggregate(s.results)
    table = build_routing_table(m, weights=Weights(quality=1, latency=0), results=s.results)
    assert table.route("reasoning") == "mock:sage-14b"
    assert m[("mock:swift-3b", "reasoning")].accuracy < m[("mock:sage-14b", "reasoning")].accuracy
