from __future__ import annotations

import json

import pytest

from workflow_distiller import Plan, analyze, analyze_examples, render_markdown, render_text, verify_plan
from workflow_distiller.evaluate import agrees, normalize, support
from workflow_distiller.planner import Settings
from workflow_distiller.pricing import Savings, Usage, load_prices, site_savings, usage_of
from workflow_distiller.trace import LLMExample, TraceError, collect, read_events


def ex(i, prompt, response, model="m", tin=100, tout=10, lat=500.0):
    return LLMExample(f"r{i}", 1, model, prompt, response, tin, tout, lat)


def upper_pairs(n=4):
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"][:n]
    return [ex(i, f"Upper-case this word: {w}", w.upper()) for i, w in enumerate(words)]


def test_threshold_controls_partial_candidates():
    exs = upper_pairs(4)
    exs[3].response = "WRONG"
    plan = analyze_examples(exs)
    site = plan.sites[0]
    assert not site.replaced
    assert "3/4" in site.reason and "threshold 100%" in site.reason
    relaxed = analyze_examples(exs, Settings(threshold=0.75))
    assert relaxed.sites[0].replaced
    assert relaxed.sites[0].savings.after.calls == 1  # the call the rule gets wrong is still paid for


def test_min_examples_and_confidence():
    plan = analyze_examples(upper_pairs(2), Settings(min_examples=3))
    assert not plan.sites[0].replaced and "at least 3" in plan.sites[0].reason
    strict = analyze_examples(upper_pairs(4), Settings(min_confidence=0.95))
    assert not strict.sites[0].replaced and "confidence" in strict.sites[0].reason


def test_normalisation_modes():
    assert normalize("  Yes. ", "loose") == "yes"
    assert agrees("YES", "yes.", "loose") and not agrees("YES", "yes", "strip")
    assert not agrees(None, "x")
    with pytest.raises(ValueError):
        normalize("x", "fuzzy")
    exs = [ex(i, f"Is {w} a fruit? Answer yes or no.", r) for i, (w, r) in
           enumerate([("apple", "Yes."), ("pear", "yes"), ("plum", "YES ")])]
    assert not analyze_examples(exs).sites[0].replaced
    assert analyze_examples(exs, Settings(normalize="loose")).sites[0].replaced


def test_support_curve():
    assert support(1) == 0.5 and support(4) == 0.8 and support(0) == 0.0


def test_pricing_and_savings(tmp_path):
    prices = load_prices(None)
    assert prices["default"] == {"input": 3.0, "output": 15.0}
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"_note": "x", "big": {"input": 10, "output": 30}}), encoding="utf-8")
    prices = load_prices(p)
    exs = [ex(0, "a", "b", model="big", tin=1_000_000, tout=100_000), ex(1, "a", "b", model="other", tin=0, tout=0)]
    u = usage_of(exs, prices)
    assert u.calls == 2 and u.cost_usd == pytest.approx(10 + 3)
    s = site_savings(exs, True, 1.0, prices)
    assert s.after.calls == 0 and s.saved.cost_usd == pytest.approx(13)
    kept = site_savings(exs, False, 1.0, prices)
    assert kept.saved.calls == 0 and kept.saved.cost_usd == 0
    assert Savings.from_dict(s.to_dict()).saved.calls == 2
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"x": {"input": 1}}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_prices(bad)
    assert Usage.from_dict(Usage(1, 2, 3, 4.0, 5.0).to_dict()).tokens_out == 3


def test_plan_roundtrip_and_route(make_traces):
    d = make_traces({f"r{i}": [(f"Upper-case this word: {w}", w.upper()),
                               (f"Write a limerick about {w} the cat.", f"There once was a cat named {w}... #{i * 7}")]
                     for i, w in enumerate(["tom", "felix", "garfield"])})
    plan = analyze([d])
    assert len(plan.sites) == 2 and len(plan.replaced) == 1
    again = Plan.from_dict(json.loads(plan.dumps()))
    assert again.to_dict() == plan.to_dict()
    site, out = again.route("Upper-case this word: kitty")
    assert site is not None and out == "KITTY"
    assert again.route("Write a limerick about rex the cat.") == (None, None)
    assert again.route("Upper-case this word: kitty", model="other-model") == (None, None)
    with pytest.raises(ValueError):
        Plan.from_dict({"call_sites": []})


def test_totals_and_reports(make_traces):
    d = make_traces({f"r{i}": [(f"Upper-case this word: {w}", w.upper())] for i, w in enumerate("abcde")})
    plan = analyze([d])
    t = plan.totals()
    assert t.before.calls == 5 and t.after.calls == 0 and t.saved.calls == 5
    md = render_markdown(plan)
    assert "# Workflow Distiller report" in md and "| Before |" in md and "✅ replace" in md
    assert "transform" in md
    txt = render_text(plan)
    assert "REPLACE" in txt and "5/5 calls" in txt


def test_verify_plan_detects_disagreement():
    train = upper_pairs(4)
    plan = analyze_examples(train)
    held = [ex(10, "Upper-case this word: golf", "GOLF"), ex(11, "Upper-case this word: hotel", "hotel!"),
            ex(12, "Something unrelated entirely", "x")]
    rep = verify_plan(plan, held)
    assert rep.total == 3 and rep.answered == 2 and rep.agreed == 1 and rep.to_llm == 1
    assert not rep.ok and rep.agreement == 0.5
    assert "FAIL" in rep.render()
    assert rep.to_dict()["sites"][0]["mismatches"][0]["expected"] == "hotel!"


def test_trace_reading(tmp_path):
    p = tmp_path / "t.jsonl"
    ok = {"v": 1, "run_id": "x", "seq": 1, "type": "llm_call",
          "data": {"model": "m", "prompt": [{"role": "user", "content": "hi"}], "response": {"a": 1}}}
    p.write_text(json.dumps(ok) + "\n" + '{"v": 1, "trunc', encoding="utf-8")
    exs, infos = collect([p])
    assert exs[0].prompt == "user: hi" and exs[0].response == '{"a": 1}'
    assert infos[0].status == "incomplete"
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n" + json.dumps(ok) + "\n", encoding="utf-8")
    with pytest.raises(TraceError):
        read_events(bad)
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(TraceError):
        read_events(empty)
