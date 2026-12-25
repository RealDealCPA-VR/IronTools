"""Storage, replay, diff, stats, timeline, HTML and validator tests."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from flight_recorder import (
    DivergenceError,
    FakeClock,
    Recorder,
    Replayer,
    RunStore,
    aggregate_stats,
    build_tree,
    diff_runs,
    load_run,
    render_html,
    render_timeline,
    replay,
    run_stats,
)
from flight_recorder.demo import invoice_agent, invoice_agent_reversed, record_demo
from flight_recorder.validate import validate_text


@pytest.fixture
def runs(examples_dir: Path) -> dict[str, Path]:
    d = examples_dir / "runs"
    return {k: d / f"demo-invoice-{k}.jsonl" for k in ("success", "failure", "variant")}


# ------------------------------------------------------------------ storage
def test_store_records_and_queries(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "store")
    for sc in ("success", "failure", "variant"):
        record_demo(sc, store=store)
    assert len(store) == 3
    assert [r.run_id for r in store.query(status="success")] == ["demo-invoice-success", "demo-invoice-variant"]
    assert [r.run_id for r in store.query(has_errors=True)] == ["demo-invoice-failure"]
    longest = store.query(order_by="duration_ms", descending=True, limit=1)[0]
    assert longest.run_id == "demo-invoice-variant"
    assert store.query(goal_contains="INVOICES")
    assert store.query(min_duration_ms=10_000) == []
    rec = store.get("demo-invoice-success")
    assert rec is not None and rec.n_tool_calls == 4 and rec.n_llm_calls == 3 and rec.tokens_in > 0
    assert store.load("demo-invoice-fail").status == "failure"  # unique prefix
    with pytest.raises(KeyError):
        store.resolve("demo-invoice")  # ambiguous
    with pytest.raises(ValueError):
        store.query(order_by="drop table")


def test_store_reindex_import_delete(tmp_path: Path, runs: dict[str, Path]) -> None:
    store = RunStore(tmp_path / "s")
    rec = store.import_run(runs["success"])
    assert Path(store.resolve(rec.run_id)).exists()
    (tmp_path / "s" / "loose").mkdir()
    (tmp_path / "s" / "loose" / "v.jsonl").write_bytes(runs["variant"].read_bytes())
    (tmp_path / "s" / "loose" / "junk.jsonl").write_text("not json\n", encoding="utf-8")
    recs = store.reindex()
    assert {r.run_id for r in recs} == {"demo-invoice-success", "demo-invoice-variant"}
    assert store.delete("demo-invoice-success", remove_file=True)
    assert store.get("demo-invoice-success") is None
    assert not store.delete("nope")


# ------------------------------------------------------------------- replay
def test_replay_identical_agent_has_no_divergence(runs: dict[str, Path]) -> None:
    report = replay(runs["success"], invoice_agent)
    assert report.ok and report.matched == report.interactions == 7
    assert report.first_divergence_seq is None
    assert report.replay_run is not None
    assert diff_runs(load_run(runs["success"]), report.replay_run).counts["changed"] == 0


def test_replay_reproduces_recorded_failure(runs: dict[str, Path]) -> None:
    report = replay(runs["failure"], invoice_agent)
    assert report.ok
    assert report.replay_status == "failure"
    err = report.replay_run.of_type("error")[0]
    assert err.data["kind"] == "ValueError" and "corrupt" in err.data["message"]


def test_replay_strict_detects_first_divergence(runs: dict[str, Path]) -> None:
    rep = Replayer(runs["success"], mode="strict")
    with pytest.raises(DivergenceError) as info:
        rep.run(invoice_agent_reversed)
    assert info.value.divergence.kind == "different_args"
    assert info.value.divergence.recorded_seq == 7
    report = rep.report()
    assert not report.ok and report.first_divergence_seq == 7
    assert report.replay_status == "failure"


def test_replay_lenient_continues_and_matches_outcome(runs: dict[str, Path]) -> None:
    report = replay(runs["success"], invoice_agent_reversed, mode="lenient")
    assert report.first_divergence_seq == 7
    assert report.matched == 7
    assert report.replay_status == "success" and report.outcome_match
    assert any(d.kind == "out_of_order" for d in report.divergences)
    assert not report.ok  # divergences still make the check fail


def test_replay_detects_extra_and_missing_calls(runs: dict[str, Path]) -> None:
    def extra(rec, inputs):
        out = invoice_agent(rec, inputs)
        rec.tool(lambda path: [], name="list_files")("./other")
        return out

    rep = replay(runs["success"], extra, mode="strict")
    assert rep.divergences[0].kind == "extra_call" and rep.first_divergence_seq is None

    def short_agent(rec, inputs):
        return rec.tool(lambda path: [], name="list_files")(inputs["dir"])

    rep2 = replay(runs["success"], short_agent)
    kinds = [d.kind for d in rep2.divergences]
    assert kinds.count("missing_call") == 6 and rep2.first_divergence_seq == 7


def test_replay_live_fallback(tmp_path: Path) -> None:
    with Recorder(goal="g", agent="a", inputs={}, clock=FakeClock(), deterministic=True) as rec:
        rec.tool(lambda x: x + 1, name="inc")(1)
    calls = []

    def agent(r, inputs):
        inc = r.tool(lambda x: calls.append(x) or x + 1, name="inc")
        return [inc(1), inc(5)]

    report = replay(rec.to_run(), agent, mode="lenient", live_fallback=True)
    assert report.replay_outcome == [2, 6]
    assert calls == [5] and report.live_calls == 1
    assert report.divergences[0].kind == "extra_call"


def test_replay_serves_llm_with_recorded_tokens(runs: dict[str, Path], tmp_path: Path) -> None:
    out = tmp_path / "replay.jsonl"
    report = replay(runs["success"], invoice_agent, path=out)
    assert out.exists()
    original = load_run(runs["success"]).llm_calls
    replayed = load_run(out).llm_calls
    assert [(e.data["tokens_in"], e.data["response"]) for e in replayed] == \
        [(e.data["tokens_in"], e.data["response"]) for e in original]
    assert report.ok


def test_invalid_mode() -> None:
    with pytest.raises(ValueError):
        Replayer(Path("x"), mode="sloppy")


# --------------------------------------------------------------------- diff
def test_diff_identical_and_variant(runs: dict[str, Path]) -> None:
    a = load_run(runs["success"])
    assert diff_runs(a, a).identical
    d = diff_runs(a, load_run(runs["variant"]))
    assert not d.identical
    assert d.counts["added"] == 3 and d.counts["removed"] == 0
    paths = {c.path for c in d.run_changes}
    assert {"inputs.dir", "outcome.total"} <= paths
    first = d.first_difference
    assert first is not None and first.sig == "tool:list_files"
    assert any(c.path == "args.path" for c in first.changes)
    text = d.render()
    assert "inputs.dir" in text and "+ tool read_file" in text
    assert json.loads(json.dumps(d.to_dict()))["counts"]["added"] == 3


def test_diff_failure_shows_status_and_removed_steps(runs: dict[str, Path]) -> None:
    d = diff_runs(load_run(runs["success"]), load_run(runs["failure"]))
    assert ("status", "success", "failure") in [(c.path, c.a, c.b) for c in d.run_changes]
    assert any(e.op == "removed" and e.sig == "tool:write_report" for e in d.entries)
    assert any(e.op == "added" and e.sig == "error:ValueError" for e in d.entries)


# -------------------------------------------------------------------- stats
def test_run_and_aggregate_stats(runs: dict[str, Path]) -> None:
    s = run_stats(load_run(runs["success"]))
    assert s["tool_calls"] == 4 and s["tool_errors"] == 0
    assert s["tools"]["read_file"]["calls"] == 2
    assert s["llm"]["demo-llm"]["calls"] == 3
    assert s["tokens"]["total"] == s["tokens"]["in"] + s["tokens"]["out"] > 0
    agg = aggregate_stats(load_run(p) for p in runs.values())
    assert agg["runs"] == 3 and agg["statuses"] == {"failure": 1, "success": 2}
    assert agg["tools"]["read_file"]["errors"] == 1
    assert agg["errors"] == {"ValueError": 1}
    assert 0 < agg["tool_error_rate"] < 1
    assert agg["success_rate"] == round(2 / 3, 4)


# ----------------------------------------------------------------- timeline
def test_tree_structure(runs: dict[str, Path]) -> None:
    tree = build_tree(load_run(runs["success"]))
    kinds = [c.kind for c in tree.children]
    assert kinds[0] == "observation" and kinds[-1] == "end"
    span = next(c for c in tree.children if c.kind == "span")
    assert span.label.startswith("extract_amounts") and span.duration_ms and span.ok
    assert [c.kind for c in span.children].count("tool") == 2
    assert [c.kind for c in span.children].count("llm") == 2
    fail_tree = build_tree(load_run(runs["failure"]))
    fspan = next(c for c in fail_tree.children if c.kind == "span")
    bad_tool = [c for c in fspan.children if c.kind == "tool"][-1]
    assert bad_tool.ok is False and bad_tool.children[0].kind == "error"


def test_render_timeline_unicode_ascii_depth(runs: dict[str, Path]) -> None:
    run = load_run(runs["success"])
    u = render_timeline(run)
    assert "├─" in u and "extract_amounts" in u and "200.00" in u
    a = render_timeline(run, charset="ascii", show_outputs=False)
    assert "├" not in a and "|- " in a and "-> '200.00'" not in a and "→ '200.00'" in u
    d = render_timeline(run, charset="ascii", max_depth=1)
    assert "nested" in d and "read_file" not in d
    assert "\x1b[" in render_timeline(run, color=True)


# --------------------------------------------------------------------- html
def test_html_is_self_contained_and_escaped(tmp_path: Path) -> None:
    with Recorder(goal="<script>alert(1)</script>", agent="x", inputs={}, clock=FakeClock(),
                  deterministic=True) as rec:
        rec.observe("evil", "</script><img src=x onerror=alert(1)>")
    page = render_html(rec.to_run())
    assert page.startswith("<!DOCTYPE html>")
    assert "<script>alert(1)</script>" not in page
    assert "</script><img" not in page
    assert "http://" not in page and "https://" not in page, "no external assets"
    assert page.count("<script") == 2
    payload = page.split('id="fr-data">', 1)[1].split("</script>", 1)[0]
    data = json.loads(payload)
    assert data["tree"]["children"][0]["detail"]["content"].startswith("</script>")


# ---------------------------------------------------------------- validator
def _lines(*events: dict) -> str:
    return "\n".join(json.dumps(e) for e in events)


def _ev(seq: int, type_: str, data: dict, **kw) -> dict:
    return {"v": 1, "run_id": "r", "seq": seq, "ts": 1.0 + seq, "type": type_, "data": data, **kw}


def test_validator_accepts_spec_example() -> None:
    text = _lines(
        _ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
        _ev(1, "tool_call", {"tool": "t", "args": {}, "call_id": "c1"}, span_id="s1"),
        _ev(2, "tool_result", {"call_id": "c1", "ok": True, "output": 1, "latency_ms": 1.0}, span_id="s1"),
        _ev(3, "llm_call", {"model": "m", "prompt": "p", "response": "r", "tokens_in": 1, "tokens_out": 1,
                            "latency_ms": 2}),
        _ev(4, "custom_thing", {}),
        _ev(5, "run_end", {"status": "success", "outcome": None}),
    )
    rep = validate_text(text)
    assert rep.ok, rep.render()
    assert [w.code for w in rep.warnings] == ["unknown_type"]
    assert not validate_text(text, strict_types=True).ok


@pytest.mark.parametrize(
    "events, code",
    [
        ([_ev(0, "decision", {"thought": "x"})], "run_start_position"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}})], "missing_run_end"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
          _ev(0, "run_end", {"status": "success", "outcome": 1})], "seq_order"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a"}),
          _ev(1, "run_end", {"status": "success", "outcome": 1})], "missing_data"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
          _ev(1, "run_end", {"status": "done", "outcome": 1})], "bad_status"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
          _ev(1, "tool_result", {"call_id": "zz", "ok": True, "output": 1, "latency_ms": 1}),
          _ev(2, "run_end", {"status": "success", "outcome": 1})], "orphan_result"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
          {**_ev(1, "run_end", {"status": "success", "outcome": 1}), "run_id": "other"}], "run_id_mismatch"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
          _ev(1, "llm_call", {"model": "m", "prompt": "p", "response": "r", "tokens_in": -1, "tokens_out": 1,
                              "latency_ms": 1}),
          _ev(2, "run_end", {"status": "success", "outcome": 1})], "negative_tokens"),
        ([_ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
          _ev(1, "run_end", {"status": "success", "outcome": 1}),
          _ev(2, "decision", {"thought": "late"})], "run_end_position"),
    ],
)
def test_validator_errors(events: list[dict], code: str) -> None:
    rep = validate_text(_lines(*events))
    assert not rep.ok
    assert code in {i.code for i in rep.errors}, rep.render()


def test_validator_warnings_and_bad_json() -> None:
    text = _lines(
        _ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
        _ev(1, "tool_call", {"tool": "t", "args": {}, "call_id": "c1"}, parent_id="ghost"),
        _ev(3, "run_end", {"status": "success", "outcome": 1}),
    )
    rep = validate_text(text)
    assert rep.ok
    assert {"unknown_parent", "seq_gap", "unanswered_call"} <= {w.code for w in rep.warnings}
    bad = validate_text(text + "\n{oops")
    assert "invalid_json" in {i.code for i in bad.errors}


def test_store_wildcards_empty_ref_and_reserved_names(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "store")
    with Recorder(goal="Save 100% of data", agent="a", run_id="run_alpha", store=store,
                  clock=FakeClock(), capture_env=False) as rec:
        rec.set_outcome(1)
    with Recorder(goal="Save 1000 records", agent="a", run_id="runXbeta", store=store,
                  clock=FakeClock(), capture_env=False) as rec2:
        rec2.set_outcome(2)

    assert [r.run_id for r in store.query(goal_contains="100%")] == ["run_alpha"]
    with pytest.raises(KeyError):
        store.resolve("")
    with pytest.raises(KeyError):
        store.resolve("%")
    # '_' must match literally, not as a single-char wildcard matching 'X'
    assert store.resolve("run_").name == "run_alpha.jsonl"
    # Directory ending with .jsonl must not be resolved as a trace file
    fake_dir = tmp_path / "dir.jsonl"
    fake_dir.mkdir()
    with pytest.raises(KeyError):
        store.resolve(str(fake_dir))
    assert store.path_for("CON").name == "_CON.jsonl"
    assert store.path_for("CON.1").name == "_CON.1.jsonl"
    assert store.path_for("nul.foo").name == "_nul.foo.jsonl"
    assert store.path_for("..").name == "run.jsonl"


def test_replay_keyerror_empty_exc_missing_result_and_extra_render(tmp_path: Path) -> None:
    def failing_key(rec, inputs):
        @rec.tool
        def lookup(k: str) -> str:
            raise KeyError(f"missing {k}")

        return lookup(inputs["k"])

    rec = Recorder(goal="g", agent="a", inputs={"k": "mars"}, clock=FakeClock(),
                   deterministic=True, capture_env=False, capture_tracebacks=False)
    with pytest.raises(KeyError):
        rec.run(failing_key)
    rep = replay(rec.to_run(), failing_key)
    assert rep.ok
    assert rep.replay_run is not None
    assert diff_runs(rec.to_run(), rep.replay_run).identical

    # Empty-message ValueError replays as ValueError, not ReplayedToolError
    def empty_val(rec, inputs):
        @rec.tool
        def fail() -> None:
            raise ValueError()

        return fail()

    rec2 = Recorder(goal="g", agent="a", inputs={}, clock=FakeClock(),
                    deterministic=True, capture_env=False, capture_tracebacks=False)
    with pytest.raises(ValueError):
        rec2.run(empty_val)
    rep2 = replay(rec2.to_run(), empty_val)
    assert rep2.ok and rep2.replay_run is not None
    assert rep2.replay_run.of_type("error")[0].data["kind"] == "ValueError"

    # Unanswered tool_call (truncated run) records missing_result divergence
    rec3 = Recorder(goal="g", agent="a", inputs={}, clock=FakeClock(), deterministic=True, capture_env=False)
    rec3.start()
    rec3.emit("tool_call", {"tool": "ping", "args": {}, "call_id": "c1"}, span_id="s1")
    rep3 = replay(rec3.to_run(), lambda r, inp: r.tool(lambda: "ok", name="ping")())
    assert not rep3.ok
    assert any(d.kind == "missing_result" for d in rep3.divergences)

    # Render message for extra_call avoids "recorded seq None"
    with Recorder(goal="g", agent="a", inputs={}, clock=FakeClock(), deterministic=True, capture_env=False) as rec4:
        pass
    rep4 = replay(rec4.to_run(), lambda r, inp: r.tool(lambda: 1, name="extra")())
    rendered = rep4.render()
    assert "seq None" not in rendered and "past end of recording" in rendered


def test_diff_distinguishes_bool_and_int() -> None:
    with Recorder(goal="g", agent="a", inputs={}, clock=FakeClock(), deterministic=True, capture_env=False) as a:
        a.state("flag", True)
        a.set_outcome(1)
    with Recorder(goal="g", agent="a", inputs={}, clock=FakeClock(), deterministic=True, capture_env=False) as b:
        b.state("flag", 1)
        b.set_outcome(True)
    d = diff_runs(a.to_run(), b.to_run())
    assert not d.identical
    assert any(c.path == "outcome" for c in d.run_changes)
    assert d.counts["changed"] == 1


def test_timeline_clamps_negative_llm_offset_and_survives_span_cycles() -> None:
    from flight_recorder import loads_run

    text = _lines(
        _ev(0, "run_start", {"goal": "g", "agent": "a", "inputs": {}}),
        _ev(1, "span_start", {"name": "self", "attrs": {"note": "line1\nline2 " + "x" * 50}},
            span_id="s1", parent_id="s1"),
        _ev(2, "span_start", {"name": "a"}, span_id="sa", parent_id="sb"),
        _ev(3, "span_start", {"name": "b"}, span_id="sb", parent_id="sa"),
        _ev(4, "llm_call", {"model": "m", "prompt": "p", "response": "r",
                            "tokens_in": 1, "tokens_out": 1, "latency_ms": 99999.0}),
        _ev(5, "run_end", {"status": "success", "outcome": None}),
    )
    run = loads_run(text)
    tree = build_tree(run)
    llm_node = next(n for _, n in tree.walk() if n.kind == "llm")
    assert llm_node.offset_ms == 0.0
    rendered = render_timeline(run, charset="ascii")
    assert "+-" not in rendered
    assert "line1\\nline2" in rendered


def test_validator_negative_seq_nonfinite_and_unknown_type_parent() -> None:
    from flight_recorder.validate import validate_events

    rep = validate_events([
        (1, _ev(-1, "run_start", {"goal": "g", "agent": "a", "inputs": {}})),
        (2, {**_ev(0, "custom", {}, parent_id="missing_span"), "ts": float("nan")}),
        (3, _ev(1, "llm_call", {"model": "m", "prompt": "p", "response": "r",
                                "tokens_in": 1, "tokens_out": 1, "latency_ms": float("inf")})),
        (4, _ev(2, "run_end", {"status": "success", "outcome": None})),
    ])
    err_codes = {i.code for i in rep.errors}
    warn_codes = {i.code for i in rep.warnings}
    assert "negative_seq" in err_codes
    assert "bad_type" in err_codes
    assert "bad_data_type" in err_codes
    assert "unknown_parent" in warn_codes
