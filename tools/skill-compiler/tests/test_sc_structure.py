"""Extraction, loop detection and alignment."""
from __future__ import annotations

from pathlib import Path

from skill_compiler.align import align, consistency, lcs_pairs
from skill_compiler.extract import RawStep, extract_steps, rejection_reasons
from skill_compiler.loops import LoopNode, StepNode, detect_loops, learn_bodies, mentions
from skill_compiler.trace import load_run


def S(tool: str, args: dict, output=None) -> RawStep:
    return RawStep(tool, args, output, 0)


def test_rejection_reasons(trace_factory) -> None:
    ok = load_run(trace_factory("ok", {}, [("tool", "t", {}, 1)], outcome=1))
    assert rejection_reasons(ok) == []
    failed = load_run(trace_factory("f", {}, [("tool", "t", {}, 1)], status="failure"))
    assert "status" in rejection_reasons(failed)[0]
    trunc = load_run(trace_factory("t", {}, [("tool", "t", {}, 1)], end=False))
    assert "truncated" in rejection_reasons(trunc)[0]
    empty = load_run(trace_factory("e", {}, [("llm", "p", "r")]))
    assert rejection_reasons(empty) == []
    assert "no tool calls" in rejection_reasons(empty, include_llm=False)[0]


def test_extract_drops_failed_calls_and_keeps_notes(trace_factory) -> None:
    run = load_run(trace_factory("x", {"q": 1}, [
        ("decision", "look it up"),
        ("tool", "search", {"q": 1}, None, False),
        ("tool", "search", {"q": 1}, ["hit"]),
        ("llm", "summarise hit", "done"),
    ], outcome="done"))
    ts = extract_steps(run)
    assert [s.tool for s in ts.steps] == ["search", "llm"]
    assert ts.dropped_failed == 1 and ts.warnings
    assert ts.steps[0].note == "look it up"  # a dropped failed attempt hands its note to the retry
    assert ts.steps[1].args == {"prompt": "summarise hit"} and ts.steps[1].kind == "llm"
    assert [s.tool for s in extract_steps(run, include_llm=False).steps] == ["search"]


def test_mentions_scalars_and_dicts() -> None:
    assert mentions(S("read", {"path": "./d/a.json"}), "a.json")
    assert mentions(S("label", {"number": 101}), {"number": 101, "title": "Crash"})
    assert mentions(S("llm", {"prompt": "Title: Crash on save"}), {"number": 101, "title": "Crash on save"})
    assert not mentions(S("label", {"number": 1}), {"number": 1})  # trivial values are not evidence


def test_detect_simple_and_multi_step_loops() -> None:
    steps = [S("ls", {"d": "x"}, ["one", "two", "three"]),
             S("read", {"p": "x/one"}), S("llm", {"prompt": "one?"}),
             S("read", {"p": "x/two"}), S("llm", {"prompt": "two?"}),
             S("read", {"p": "x/three"}), S("llm", {"prompt": "three?"}),
             S("write", {"p": "out"})]
    nodes = detect_loops(steps, {})
    assert [n.sig for n in nodes] == ["ls", "loop(read,llm)", "write"]
    loop = nodes[1]
    assert isinstance(loop, LoopNode) and loop.items == ["one", "two", "three"] and loop.source_tool == "ls"
    assert len(loop.iterations) == 3


def test_loop_over_input_list() -> None:
    steps = [S("fetch", {"url": "https://x/one"}), S("fetch", {"url": "https://x/two"}), S("done", {})]
    nodes = detect_loops(steps, {"pages": ["one", "two"]})
    assert [n.sig for n in nodes] == ["loop(fetch)", "done"]
    assert nodes[0].source_tool is None


def test_no_loop_when_items_not_mentioned() -> None:
    steps = [S("ls", {}, ["a", "b"]), S("ping", {}), S("ping", {})]
    assert [n.sig for n in detect_loops(steps, {})] == ["ls", "ping", "ping"]


def test_fold_single_and_empty_iterations() -> None:
    many = [S("ls", {}, ["a1", "b2"]), S("rm", {"f": "a1"}), S("rm", {"f": "b2"}), S("end", {})]
    one = [S("ls", {}, ["zz9"]), S("rm", {"f": "zz9"}), S("end", {})]
    none = [S("ls", {}, []), S("end", {})]
    first = [detect_loops(s, {}) for s in (many, one, none)]
    assert [n.sig for n in first[1]] == ["ls", "rm", "end"]  # undetectable alone
    bodies = learn_bodies(first)
    folded = [detect_loops(s, {}, bodies) for s in (many, one, none)]
    assert all([n.sig for n in f] == ["ls", "loop(rm)", "end"] for f in folded)
    assert folded[2][1].items == [] and folded[1][1].items == ["zz9"]


def test_lcs_and_alignment_with_optional_steps() -> None:
    assert lcs_pairs(list("abcd"), list("acd")) == [(0, 0), (2, 1), (3, 2)]
    t0 = [StepNode(S(x, {})) for x in ["read", "check", "write", "notify"]]
    t1 = [StepNode(S(x, {})) for x in ["read", "check", "write"]]
    t2 = [StepNode(S(x, {})) for x in ["read", "audit", "check", "write", "notify"]]
    slots = align([t0, t1, t2])
    assert [s.sig for s in slots] == ["read", "audit", "check", "write", "notify"]
    assert [sorted(s.present()) for s in slots] == [[0, 1, 2], [2], [0, 1, 2], [0, 1, 2], [0, 2]]
    assert consistency(slots, 3) == 3 / 5


def test_extract_on_real_example(examples_dir: Path) -> None:
    run = load_run(examples_dir / "traces" / "invoice" / "demo-invoice-success.jsonl")
    ts = extract_steps(run)
    assert [s.tool for s in ts.steps] == ["list_files", "read_file", "llm", "read_file", "llm", "llm", "write_report"]
    assert ts.steps[0].note == "List the invoice directory before reading anything"


def test_trace_utf8_bom_and_malformed_seq(tmp_path: Path) -> None:
    import json
    import pytest
    from skill_compiler.trace import TraceError, parse_run

    events = [
        {"v": 1, "run_id": "bom1", "seq": 0, "ts": 1.0, "type": "run_start", "data": {"goal": "Test", "agent": "a", "inputs": {}}},
        {"v": 1, "run_id": "bom1", "seq": 1, "ts": 2.0, "type": "run_end", "data": {"status": "success", "outcome": 1}},
    ]
    raw = "\n".join(json.dumps(e) for e in events) + "\n"
    p = tmp_path / "bom.jsonl"
    p.write_bytes(b"\xef\xbb\xbf" + raw.encode("utf-8"))
    assert load_run(p).run_id == "bom1"
    assert parse_run("\ufeff" + raw).run_id == "bom1"

    bad = json.dumps({"v": 1, "run_id": "x", "seq": None, "ts": 1.0, "type": "run_start", "data": {}}) + "\n" + json.dumps(events[1])
    with pytest.raises(TraceError):
        parse_run(bad)


def test_extract_reused_call_id_and_missing_tool() -> None:
    import json
    from skill_compiler.trace import parse_run

    events = [
        {"v": 1, "run_id": "r", "seq": 0, "ts": 1.0, "type": "run_start", "data": {"goal": "g", "agent": "a", "inputs": {}}},
        {"v": 1, "run_id": "r", "seq": 1, "ts": 2.0, "type": "tool_call", "data": {"tool": "fetch", "args": {"k": "a"}, "call_id": "c1"}},
        {"v": 1, "run_id": "r", "seq": 2, "ts": 3.0, "type": "tool_result", "data": {"call_id": "c1", "ok": True, "output": "first"}},
        {"v": 1, "run_id": "r", "seq": 3, "ts": 4.0, "type": "tool_call", "data": {"tool": "fetch", "args": {"k": "b"}, "call_id": "c1"}},
        {"v": 1, "run_id": "r", "seq": 4, "ts": 5.0, "type": "tool_result", "data": {"call_id": "c1", "ok": True, "output": "second"}},
        {"v": 1, "run_id": "r", "seq": 5, "ts": 6.0, "type": "tool_call", "data": {"tool": "", "args": {}, "call_id": "c2"}},
        {"v": 1, "run_id": "r", "seq": 6, "ts": 7.0, "type": "tool_result", "data": {"call_id": "c2", "ok": True, "output": "ignored"}},
        {"v": 1, "run_id": "r", "seq": 7, "ts": 8.0, "type": "run_end", "data": {"status": "success", "outcome": "second"}},
    ]
    ts = extract_steps(parse_run("\n".join(json.dumps(e) for e in events)))
    assert [(s.tool, s.output) for s in ts.steps] == [("fetch", "first"), ("fetch", "second")]
    assert ts.dropped_failed == 1


def test_fold_empty_input_list_loop() -> None:
    many = [S("fetch", {"url": "https://x/one"}), S("fetch", {"url": "https://x/two"}), S("done", {})]
    empty = [S("done", {})]
    first = [detect_loops(many, {"pages": ["one", "two"]}), detect_loops(empty, {"pages": []})]
    bodies = learn_bodies(first)
    folded = [detect_loops(many, {"pages": ["one", "two"]}, bodies), detect_loops(empty, {"pages": []}, bodies)]
    assert [n.sig for n in folded[1]] == ["loop(fetch)", "done"]
    assert isinstance(folded[1][0], LoopNode) and folded[1][0].items == []
    # Input-list loop must not mistakenly fold a 1-element list output from an unrelated tool
    unrelated = [S("other", {}, ["item1"]), S("fetch", {"url": "https://x/item1"})]
    assert [n.sig for n in detect_loops(unrelated, {}, bodies)] == ["other", "fetch"]
