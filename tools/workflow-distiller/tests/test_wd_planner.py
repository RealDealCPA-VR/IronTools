from __future__ import annotations

import json

import pytest

from workflow_distiller import Plan, analyze, analyze_examples, distill, render_markdown, render_module, render_text, verify_plan
from workflow_distiller.evaluate import agrees, normalize, support
from workflow_distiller.planner import Settings
from workflow_distiller.pricing import Savings, Usage, load_prices, site_savings, usage_of
from workflow_distiller.report import ms
from workflow_distiller.runtime import prompt_text
from workflow_distiller.trace import LLMExample, TraceError, collect, expand, read_events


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


def test_trace_bom_line_numbers_unknown_events_and_malformed_fields(tmp_path):
    bom = tmp_path / "bom.jsonl"
    evs = [
        {"v": 1, "run_id": "r1", "seq": 0, "ts": 1.0, "type": "run_start", "extra_field": 123,
         "data": {"goal": "g", "agent": "a", "inputs": {}}},
        {"v": 1, "run_id": "r1", "seq": 1, "ts": 1.1, "type": "custom_unknown", "data": {"x": 1}},
        {"v": 1, "run_id": "r1", "seq": None, "ts": 1.2, "type": "llm_call",
         "data": {"model": None, "prompt": None, "response": "ok", "call_site": "   "}},
        {"v": 1, "run_id": "r1", "seq": 3, "ts": 1.3, "type": "llm_call", "data": "not-a-dict"},
        {"v": 1, "run_id": "r1", "seq": 4, "ts": 1.4, "type": "run_end", "data": {"status": "success", "outcome": None}},
        {"v": 1, "run_id": "r1", "seq": 5, "ts": 1.5, "type": "trailing_telemetry", "data": {}},
    ]
    bom.write_text("\ufeff" + "\n".join(json.dumps(e) for e in evs) + "\n", encoding="utf-8")
    exs, infos = collect([bom])
    assert len(exs) == 1 and exs[0].model == "unknown" and exs[0].prompt == "" and exs[0].call_site is None
    assert infos[0].status == "success"

    # Blank lines preserve exact 1-based line number on JSON error
    blanks = tmp_path / "blanks.jsonl"
    blanks.write_text(json.dumps(evs[0]) + "\n\n\n{bad json\n" + json.dumps(evs[4]) + "\n", encoding="utf-8")
    with pytest.raises(TraceError, match="line 4:"):
        read_events(blanks)

    # Directory ending in .jsonl is ignored by expand()
    sub = tmp_path / "dir_case"
    (sub / "fake.jsonl").mkdir(parents=True)
    assert expand([sub]) == []


def test_settings_prices_and_plan_validation(tmp_path):
    for bad in ({"threshold": 1.5}, {"threshold": -0.1}, {"min_confidence": 2.0}, {"min_examples": 0},
                {"normalize": "fuzzy"}, {"synthesizers": ["bogus"]}):
        with pytest.raises(ValueError):
            Settings(**bad)
    with pytest.raises(ValueError):
        Plan.from_dict([])  # type: ignore[arg-type]

    p_bom = tmp_path / "prices_bom.json"
    p_bom.write_text('\ufeff{"m": {"input": 1.0, "output": 2.0}}', encoding="utf-8")
    assert load_prices(p_bom)["m"] == {"input": 1.0, "output": 2.0}
    for bad_row in ({"m": {"input": -1, "output": 1}}, {"m": {"input": True, "output": 1}}):
        bp = tmp_path / "bad_p.json"
        bp.write_text(json.dumps(bad_row), encoding="utf-8")
        with pytest.raises(ValueError):
            load_prices(bp)


def test_route_message_list_short_exact_prompt_and_partial_reason():
    msg_exs = [ex(i, prompt_text([{"role": "user", "content": f"Upper-case this word: {w}"}]), w.upper())
               for i, w in enumerate(["alpha", "bravo", "charlie"])]
    plan = analyze_examples(msg_exs)
    site, ans = plan.route([{"role": "user", "content": "Upper-case this word: delta"}])
    assert site is not None and ans == "DELTA"
    assert site.run([{"role": "user", "content": "Upper-case this word: echo"}]) == "ECHO"

    # 0-slot exact literal prompt should not be rejected for being short
    short_plan = analyze_examples([ex(i, "Go", "OK") for i in range(4)])
    assert short_plan.sites[0].replaced

    # Partial accuracy failing min_confidence should not claim "is exact on the examples"
    exs_part = upper_pairs(4)
    exs_part[3].response = "BAD"
    part_plan = analyze_examples(exs_part, Settings(threshold=0.7, min_confidence=0.9))
    assert not part_plan.sites[0].replaced
    assert "exact" not in part_plan.sites[0].reason and "3/4 (75%)" in part_plan.sites[0].reason


def test_codegen_injection_resistance_and_spec_validation(tmp_path):
    exs = [LLMExample(f"r{i}", i, 'm);"""\n    raise AssertionError("PWN_MODEL")\n    """(',
                      f"Prompt text: {w}", "OK", call_site='ok\n}\nraise AssertionError("PWN_SITE")\n_X = {')
           for i, w in enumerate(["alpha", "beta", "gamma"])]
    plan = analyze_examples(exs)
    src = render_module(plan, module='evil"""\nraise AssertionError("PWN_MOD")\n"""')
    ns: dict = {}
    exec(compile(src, "safe_gen.py", "exec"), ns)
    assert ns["route"]("Prompt text: delta").response == "OK"

    # Trailing triple-quotes and backslashes in description/model must also remain valid Python
    from workflow_distiller.codegen import _doc
    import ast
    for tricky in ('ends with """', 'ends with """"', 'ends with \\"', 'C:\\Users\\alice\\temp"'):
        assert ast.literal_eval('"""' + _doc(tricky) + '"""') == tricky

    # Tampered spec key, unknown kind, and non-finite float must be rejected
    bad_plan = plan.to_dict()
    bad_plan["call_sites"][0]["best"]["spec"]["x=1); raise AssertionError('PWN'); (#"] = 1
    with pytest.raises(ValueError, match="invalid parameter"):
        render_module(Plan.from_dict(bad_plan))

    bad_kind = plan.to_dict()
    bad_kind["call_sites"][0]["best"]["spec"] = {"kind": "evil"}
    with pytest.raises(ValueError, match="unknown candidate kind"):
        render_module(Plan.from_dict(bad_kind))

    bad_float = plan.to_dict()
    bad_float["call_sites"][0]["best"]["spec"] = {"kind": "constant", "value": float("inf")}
    with pytest.raises(ValueError, match="non-finite"):
        render_module(Plan.from_dict(bad_float))

    # distill rejects path traversal and invalid Python identifiers
    for bad_mod in ("../escape", "123-bad", "class"):
        with pytest.raises(ValueError, match="invalid Python module name"):
            distill([], tmp_path / "out", module_name=bad_mod)


def test_report_markdown_escaping_and_ms_formatting():
    assert ms(-0.2) == "0 ms"
    assert ms(-1500.0) == "-1.5 s"
    exs = [LLMExample(f"r{i}", i, "m|v1", f"Format ```code``` with `ticks` for {w}", "```\nOK\n```",
                      call_site="site|name`x") for i, w in enumerate(["one", "two", "three"])]
    md = render_markdown(analyze_examples(exs))
    assert "````text" in md and "````\n\n</details>" in md
    assert "m\\|v1" in md and "site\\|name`x" in md
