from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
import textwrap
import threading
import types
from pathlib import Path

import pytest

from flight_recorder import FakeClock, Recorder, Redactor, TraceError, load_run, loads_run, to_jsonable, validate_file
from flight_recorder.demo import SCENARIOS, record_demo
from flight_recorder.trace import short
from flight_recorder.validate import validate_events

SRC = Path(__file__).resolve().parents[1] / "src"


def make(tmp_path: Path | None = None, **kw) -> Recorder:
    kw.setdefault("clock", FakeClock())
    kw.setdefault("deterministic", True)
    kw.setdefault("capture_env", False)
    path = tmp_path / "run.jsonl" if tmp_path is not None else None
    return Recorder(goal="g", agent="a", inputs={"x": 1}, path=path, **kw)


def test_basic_run_is_valid_ironTrace(tmp_path: Path) -> None:
    with make(tmp_path) as rec:
        @rec.tool
        def add(a: int, b: int) -> int:
            return a + b

        assert add(2, 3) == 5
        rec.decision("pick add", options=["add", "sub"], chosen="add")
        rec.observe("env", {"temp": 3})
        rec.set_outcome({"sum": 5})
    run = load_run(tmp_path / "run.jsonl")
    assert [e.type for e in run] == ["run_start", "tool_call", "tool_result", "decision", "observation", "run_end"]
    assert [e.seq for e in run] == list(range(6))
    assert run.status == "success" and run.outcome == {"sum": 5}
    call, res = run.tool_pairs()[0]
    assert call.data["args"] == {"a": 2, "b": 3}
    assert res is not None and res.data["output"] == 5 and res.data["ok"] is True
    assert res.data["latency_ms"] > 0
    assert call.span_id == res.span_id
    assert validate_file(tmp_path / "run.jsonl").ok


def test_tool_decorator_forms_and_kwargs() -> None:
    rec = make()
    with rec:
        @rec.tool(name="search")
        def s(query: str, *, limit: int = 3) -> list[str]:
            return [query] * limit

        @rec.tool("fetch")
        def f(url, **headers):
            return len(headers)

        assert s("q", limit=2) == ["q", "q"]
        assert f("http://x", accept="json") == 1
    calls = rec.to_run().tool_calls
    assert [c.data["tool"] for c in calls] == ["search", "fetch"]
    assert calls[0].data["args"] == {"query": "q", "limit": 2}
    assert calls[1].data["args"] == {"url": "http://x", "accept": "json"}


def test_tool_exception_records_error_and_failure(tmp_path: Path) -> None:
    with pytest.raises(ZeroDivisionError):
        with make(tmp_path) as rec:
            @rec.tool
            def boom(x: int) -> float:
                return x / 0

            boom(1)
    run = load_run(tmp_path / "run.jsonl")
    assert run.status == "failure"
    res = run.of_type("tool_result")[0]
    assert res.data["ok"] is False and "ZeroDivisionError" in res.data["error"]
    errors = run.of_type("error")
    assert len(errors) == 1, "the same exception must not be recorded twice"
    assert errors[0].data["kind"] == "ZeroDivisionError"
    assert errors[0].data["context"]["tool"] == "boom"
    assert "traceback" in errors[0].data
    assert "ZeroDivisionError" in run.end.data["summary"]


def test_exception_outside_tool_and_abort() -> None:
    rec = make()
    with pytest.raises(RuntimeError):
        with rec:
            raise RuntimeError("bad plan")
    run = rec.to_run()
    assert run.status == "failure"
    assert run.of_type("error")[0].data["message"] == "bad plan"

    rec2 = make()
    with pytest.raises(KeyboardInterrupt):
        with rec2:
            raise KeyboardInterrupt()
    assert rec2.to_run().status == "aborted"


def test_fail_and_abort_without_exception() -> None:
    rec = make()
    with rec:
        rec.fail("validation rejected output", outcome={"score": 0.2})
    run = rec.to_run()
    assert run.status == "failure" and run.outcome == {"score": 0.2}
    assert run.end.data["summary"] == "validation rejected output"


def test_wrap_llm_string_dict_and_usage() -> None:
    rec = make()
    with rec:
        a = rec.wrap_llm(lambda p: "hello world", model="m1")
        b = rec.wrap_llm(lambda p, **k: {"text": "ok", "tokens_in": 11, "tokens_out": 2}, model="m2")
        c = rec.wrap_llm(lambda p: {"content": "x", "usage": {"input_tokens": 7, "output_tokens": 1}}, model="m3")
        assert a("say hi") == "hello world"
        assert b([{"role": "user", "content": "q"}], temperature=0.2)["text"] == "ok"
        c("p")
    llm = rec.to_run().llm_calls
    assert [e.data["model"] for e in llm] == ["m1", "m2", "m3"]
    assert llm[0].data["response"] == "hello world" and llm[0].data["tokens_in"] >= 1
    assert (llm[1].data["tokens_in"], llm[1].data["tokens_out"]) == (11, 2)
    assert llm[1].data["temperature"] == 0.2
    assert isinstance(llm[1].data["prompt"], list)
    assert (llm[2].data["tokens_in"], llm[2].data["tokens_out"]) == (7, 1)
    assert validate_events([(i, e.to_dict()) for i, e in enumerate(rec.events)]).ok


def test_llm_exception_is_recorded() -> None:
    rec = make()
    def bad(prompt):
        raise TimeoutError("model timed out")
    with pytest.raises(TimeoutError):
        with rec:
            rec.wrap_llm(bad, model="slow")("p")
    err = rec.to_run().of_type("error")
    assert len(err) == 1 and err[0].data["context"]["model"] == "slow"


def test_state_tracks_before_after() -> None:
    rec = make()
    with rec:
        rec.state("count", 1)
        rec.state("count", 2)
        rec.state("items", ["a"])
        rec.state("count", 10, before=99)
    sc = rec.to_run().of_type("state_change")
    assert [(e.data["before"], e.data["after"]) for e in sc] == [(None, 1), (1, 2), (None, ["a"]), (99, 10)]
    assert rec.get_state("count") == 10


def test_nested_spans_and_tool_in_tool() -> None:
    rec = make()
    with rec:
        @rec.tool
        def inner(x):
            return x * 2

        @rec.tool
        def outer(x):
            return inner(x) + 1

        with rec.span("phase", step=1) as sp:
            outer(3)
            sp.attrs["done"] = True
    ev = rec.to_run().events
    span_start = next(e for e in ev if e.type == "span_start")
    calls = [e for e in ev if e.type == "tool_call"]
    assert calls[0].data["tool"] == "outer" and calls[0].parent_id == span_start.span_id
    assert calls[1].data["tool"] == "inner" and calls[1].parent_id == calls[0].span_id
    span_end = next(e for e in ev if e.type == "span_end")
    assert span_end.data["ok"] is True and span_end.data["attrs"]["done"] is True
    assert span_end.span_id == span_start.span_id


def test_span_failure_marks_not_ok() -> None:
    rec = make()
    with pytest.raises(ValueError):
        with rec:
            with rec.span("risky"):
                raise ValueError("nope")
    end = next(e for e in rec.events if e.type == "span_end")
    assert end.data["ok"] is False and "nope" in end.data["error"]


def test_redaction_applied_before_write(tmp_path: Path) -> None:
    secret = "sk-ant-" + "a1b2c3d4" * 4
    with make(tmp_path) as rec:
        @rec.tool
        def call_api(url: str, api_key: str, note: str) -> str:
            return "Authorization: Bearer abcdef123456789xyz"

        call_api("https://x", secret, "mail me at bob@example.com")
    text = (tmp_path / "run.jsonl").read_text(encoding="utf-8")
    assert secret not in text
    assert "abcdef123456789xyz" not in text
    assert "bob@example.com" in text  # emails are kept unless configured

    with make(tmp_path, redactor=Redactor(redact_emails=True)) as rec2:
        rec2.observe("mail", "contact bob@example.com")
    assert "bob@example.com" not in (tmp_path / "run.jsonl").read_text(encoding="utf-8")


def test_jsonable_conversion_and_truncation() -> None:
    rec = make(max_field_chars=20)
    with rec:
        rec.observe("x", {"path": Path("a/b"), "set": {3, 1, 2}, "bytes": b"hi", "long": "y" * 100})
    content = rec.events[1].data["content"]
    assert content["path"] == "a/b" and content["set"] == [1, 2, 3] and content["bytes"] == "hi"
    assert content["long"].startswith("y" * 20) and "truncated" in content["long"]


def test_run_helper_and_memory_only() -> None:
    rec = make()
    out = rec.run(lambda r, inputs: {"got": inputs["x"]})
    assert out == {"got": 1}
    run = rec.to_run()
    assert run.outcome == {"got": 1} and rec.path is None and rec.ended


def test_emit_after_end_raises() -> None:
    rec = make()
    with rec:
        pass
    with pytest.raises(RuntimeError):
        rec.observe("late", 1)


def test_deterministic_recordings_are_identical(tmp_path: Path) -> None:
    a = record_demo("success", path=tmp_path / "a.jsonl")
    b = record_demo("success", path=tmp_path / "b.jsonl")
    assert (tmp_path / "a.jsonl").read_bytes() == (tmp_path / "b.jsonl").read_bytes()
    assert a.run_id == b.run_id == SCENARIOS["success"]["run_id"]


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_committed_samples_match_generator(tmp_path: Path, examples_dir: Path, scenario: str) -> None:
    spec = SCENARIOS[scenario]
    record_demo(scenario, path=tmp_path / "x.jsonl")
    committed = examples_dir / "runs" / f"{spec['run_id']}.jsonl"
    assert committed.read_bytes() == (tmp_path / "x.jsonl").read_bytes()
    assert validate_file(committed).ok


def test_crash_leaves_valid_prefix(tmp_path: Path) -> None:
    out = tmp_path / "crash.jsonl"
    code = textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {str(SRC)!r})
        from flight_recorder import Recorder
        rec = Recorder(goal="crash", agent="t", path={str(out)!r})
        rec.start()
        rec.observe("step", 1)
        rec.decision("about to die")
        os._exit(3)
    """)
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60)
    assert proc.returncode == 3
    run = load_run(out)
    assert [e.type for e in run] == ["run_start", "observation", "decision"]
    assert run.truncated and run.status == "incomplete"
    rep = validate_file(out)
    assert not rep.ok and any(i.code == "missing_run_end" for i in rep.errors)


def test_truncated_last_line_is_tolerated(tmp_path: Path) -> None:
    rec = make(tmp_path)
    with rec:
        rec.observe("a", 1)
    p = tmp_path / "run.jsonl"
    text = p.read_text(encoding="utf-8")
    p.write_text(text + '{"v":1,"run_id":"x","se', encoding="utf-8")
    run = load_run(p)
    assert run.truncated and len(run.events) == 3
    json.loads(text.splitlines()[0])


def test_to_jsonable_handles_unpickleable_and_cyclic_dataclasses() -> None:
    @dataclasses.dataclass
    class Node:
        name: str
        lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)
        child: "Node | None" = None

    node = Node("root")
    node.child = node
    out = to_jsonable(node)
    assert out["name"] == "root"
    assert isinstance(out["lock"], str)
    assert isinstance(out["child"], dict)


def test_load_run_rejects_bad_fields_and_binary_files(tmp_path: Path) -> None:
    with pytest.raises(TraceError, match="invalid event fields"):
        loads_run('{"v":1,"run_id":"r","seq":"bad","ts":1.0,"type":"run_start","data":{}}\n')
    with pytest.raises(TraceError, match="invalid event fields"):
        loads_run('{"v":null,"run_id":"r","seq":0,"ts":1.0,"type":"run_start","data":{}}\n')
    bad_bin = tmp_path / "binary.jsonl"
    bad_bin.write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(TraceError, match="UTF-8"):
        load_run(bad_bin)


def test_short_escapes_cr_and_handles_tiny_width() -> None:
    assert "\\r\\n" in short("a\r\nb", 40)
    assert short("abcdef", 3) == "'ab"
    assert short("abcdef", 0) == ""


def test_wrap_llm_usage_object_and_ignores_bool_tokens() -> None:
    rec = make()
    resp = types.SimpleNamespace(
        text="answer",
        usage=types.SimpleNamespace(input_tokens=19, output_tokens=5),
    )
    with rec:
        llm1 = rec.wrap_llm(lambda p: resp, model="sdk-obj")
        llm2 = rec.wrap_llm(lambda p: {"text": "hi", "tokens_in": True, "tokens_out": False}, model="bool-tok")
        assert llm1("prompt") is resp
        llm2("hello world")
    calls = rec.to_run().llm_calls
    assert (calls[0].data["tokens_in"], calls[0].data["tokens_out"]) == (19, 5)
    assert calls[1].data["tokens_in"] == 3 and not isinstance(calls[1].data["tokens_in"], bool)
    assert calls[1].data["tokens_out"] == 1 and not isinstance(calls[1].data["tokens_out"], bool)


def test_state_after_end_raises_without_mutating() -> None:
    rec = make()
    with rec:
        rec.state("k", 1)
    with pytest.raises(RuntimeError):
        rec.state("k", 2)
    assert rec.get_state("k") == 1


def test_start_closes_file_if_clock_fails(tmp_path: Path) -> None:
    def boom() -> float:
        raise RuntimeError("clock failed")

    out = tmp_path / "fail_start.jsonl"
    rec = Recorder(goal="g", agent="a", path=out, clock=boom, deterministic=True, capture_env=False)
    with pytest.raises(RuntimeError, match="clock failed"):
        rec.start()
    assert rec._writer is None and not rec._started
    out.unlink()  # would fail with PermissionError on Windows if file handle leaked


def test_bom_trace_load_and_validate(tmp_path: Path) -> None:
    from flight_recorder.validate import validate_text

    with make(tmp_path) as rec:
        rec.observe("note", "café")
    raw = (tmp_path / "run.jsonl").read_text(encoding="utf-8")
    bom_text = "\ufeff" + raw
    bom_path = tmp_path / "bom.jsonl"
    bom_path.write_bytes(b"\xef\xbb\xbf" + raw.encode("utf-8"))

    assert load_run(bom_path).run_id == rec.run_id
    assert loads_run(bom_text).run_id == rec.run_id
    assert validate_file(bom_path).ok
    assert validate_text(bom_text).ok
