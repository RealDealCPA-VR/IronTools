"""Cross-tool IronTrace v1 conformance test suite.

Verifies:
1. Canonical JSON Schema Draft 2020-12 (`docs/irontrace.v1.schema.json`) validity and
   rejection of malformed events using a pure-stdlib schema evaluator.
2. Every IronTrace producer (`flight-recorder`, `knowledge-compiler`,
   `scenario-generator`, `decision-distiller`) and every zero-code `flight-recorder`
   importer (`otel`, `openai`, `anthropic`, `gemini`, `claude-code`, `langgraph`) emits
   traces that pass both the JSON Schema and `flight_recorder.validate.validate_file`
   with 0 errors and 0 warnings, and are consumed cleanly by all 7 downstream consumers.
3. Every IronTrace consumer (`flight-recorder`, `skill-compiler`,
   `workflow-distiller`, `exception-engine`, `objective-verifier`,
   `context-optimizer`, `gui-mapper`) handles:
   - valid canonical traces
   - UTF-8 BOM prefixed traces
   - crash-truncated final JSONL lines
   - incomplete runs missing `run_end`
   - forward-compatible unknown top-level fields, unknown `data` fields, and unknown
     event types
   - failed `tool_result` events with `ok: false, output: null`
4. Every committed example IronTrace `.jsonl` file in the repository (plus the example
   in `docs/IRONTRACE.md`) validates with 0 errors and 0 warnings.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "docs" / "irontrace.v1.schema.json"
IRONTRACE_DOC_PATH = ROOT / "docs" / "IRONTRACE.md"

PRODUCER_TOOLS = (
    "flight-recorder",
    "knowledge-compiler",
    "scenario-generator",
    "decision-distiller",
)
CONSUMER_TOOLS = (
    "flight-recorder",
    "skill-compiler",
    "workflow-distiller",
    "exception-engine",
    "objective-verifier",
    "context-optimizer",
    "gui-mapper",
)


def _ensure_tool_paths() -> None:
    tools_dir = ROOT / "tools"
    if not tools_dir.is_dir():
        return
    for tool_dir in sorted(tools_dir.iterdir()):
        src = tool_dir / "src"
        if src.is_dir():
            s = str(src.resolve())
            if s not in sys.path:
                sys.path.insert(0, s)


_ensure_tool_paths()


# ---------------------------------------------------------------------------
# Pure-stdlib Draft 2020-12 JSON Schema validator (subset used by IronTrace)
# ---------------------------------------------------------------------------
def _resolve_ref(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    if not ref.startswith("#/"):
        raise ValueError(f"unsupported external $ref: {ref!r}")
    node: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        node = node[part]
    if not isinstance(node, dict):
        raise TypeError(f"$ref {ref!r} did not resolve to a schema object")
    return node


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    raise ValueError(f"unknown JSON Schema type: {expected!r}")


def validate_json_schema(
    instance: Any,
    schema: dict[str, Any],
    root: dict[str, Any] | None = None,
    path: str = "$",
) -> list[str]:
    """Validate *instance* against a Draft 2020-12 *schema* using stdlib only."""
    root = schema if root is None else root
    errors: list[str] = []

    if "$ref" in schema:
        target = _resolve_ref(schema["$ref"], root)
        errors.extend(validate_json_schema(instance, target, root, path))

    if "type" in schema:
        allowed = [schema["type"]] if isinstance(schema["type"], str) else list(schema["type"])
        if not any(_matches_type(instance, t) for t in allowed):
            errors.append(f"{path}: expected type {allowed}, got {type(instance).__name__} ({instance!r})")
            return errors

    if "const" in schema:
        expected_const = schema["const"]
        if (type(instance) is bool) != (type(expected_const) is bool) or instance != expected_const:
            errors.append(f"{path}: expected const {expected_const!r}, got {instance!r}")

    if "enum" in schema:
        matched = any(
            (type(instance) is bool) == (type(opt) is bool) and instance == opt
            for opt in schema["enum"]
        )
        if not matched:
            errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if "minLength" in schema and isinstance(instance, str):
        if len(instance) < schema["minLength"]:
            errors.append(f"{path}: string length {len(instance)} < minLength {schema['minLength']}")

    if "minimum" in schema and isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if instance < schema["minimum"]:
            errors.append(f"{path}: value {instance} < minimum {schema['minimum']}")

    if isinstance(instance, dict):
        for req in schema.get("required", ()):
            if req not in instance:
                errors.append(f"{path}: missing required property {req!r}")
        props = schema.get("properties", {})
        for key, prop_schema in props.items():
            if key in instance:
                errors.extend(validate_json_schema(instance[key], prop_schema, root, f"{path}.{key}"))
        addl = schema.get("additionalProperties", True)
        if addl is False:
            extra_keys = sorted(k for k in instance if k not in props)
            if extra_keys:
                errors.append(f"{path}: unexpected additional properties {extra_keys}")
        elif isinstance(addl, dict):
            for key, val in instance.items():
                if key not in props:
                    errors.extend(validate_json_schema(val, addl, root, f"{path}.{key}"))

    if isinstance(instance, list) and "items" in schema and isinstance(schema["items"], dict):
        for idx, item in enumerate(instance):
            errors.extend(validate_json_schema(item, schema["items"], root, f"{path}[{idx}]"))

    if "anyOf" in schema:
        branch_errors = [validate_json_schema(instance, sub, root, path) for sub in schema["anyOf"]]
        if all(branch_errors):
            errors.append(f"{path}: failed all anyOf branches ({branch_errors[0][0]})")

    if "allOf" in schema:
        for sub in schema["allOf"]:
            errors.extend(validate_json_schema(instance, sub, root, path))

    if "if" in schema:
        cond_errors = validate_json_schema(instance, schema["if"], root, path)
        if not cond_errors:
            if "then" in schema:
                errors.extend(validate_json_schema(instance, schema["then"], root, path))
        elif "else" in schema:
            errors.extend(validate_json_schema(instance, schema["else"], root, path))

    return errors


def _load_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _validate_trace_against_schema(path: Path, schema: dict[str, Any]) -> list[str]:
    text = path.read_text(encoding="utf-8-sig")
    all_errors: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        obj = json.loads(line)
        errs = validate_json_schema(obj, schema)
        all_errors.extend(f"{path.name}:{lineno}: {e}" for e in errs)
    return all_errors


# ---------------------------------------------------------------------------
# Canonical fixture builder (exercises every core + extension event type)
# ---------------------------------------------------------------------------
_SCREEN_LOGIN_HTML = (
    "<!doctype html><html><head><title>Acme Login</title></head><body>"
    "<h1>Sign in</h1><button id='login-btn'>Sign in</button></body></html>"
)
_SCREEN_HOME_HTML = (
    "<!doctype html><html><head><title>Acme Home</title></head><body>"
    "<h1>Dashboard</h1><button id='export-btn'>Export CSV</button></body></html>"
)


def _canonical_events(
    *,
    run_id: str = "conformance-r1",
    include_failure: bool = False,
    include_run_end: bool = True,
    forward_compat: bool = False,
) -> list[dict[str, Any]]:
    t0 = 1766600000.0
    events: list[dict[str, Any]] = []

    def emit(
        etype: str,
        data: dict[str, Any],
        *,
        span_id: str | None = None,
        parent_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        ev: dict[str, Any] = {
            "v": 1,
            "run_id": run_id,
            "seq": len(events),
            "ts": round(t0 + len(events) * 0.05, 6),
            "type": etype,
            "data": data,
        }
        if span_id is not None:
            ev["span_id"] = span_id
        if parent_id is not None:
            ev["parent_id"] = parent_id
        if extra:
            ev.update(extra)
        events.append(ev)

    emit(
        "run_start",
        {
            "goal": "Sign in, calculate total, and write summary report",
            "agent": "conformance-agent",
            "inputs": {"workspace": "./work", "batch": "b1"},
            "env": {"python": "3.12", "platform": "linux"},
        },
        extra={"x_producer": "future-sdk/2.0"} if forward_compat else None,
    )
    emit("span_start", {"name": "ui_login", "attrs": {"step": 1}}, span_id="sp1")
    emit("observation", {"source": "gui", "content": {"html": _SCREEN_LOGIN_HTML}}, parent_id="sp1")
    emit("decision", {"thought": "Click sign-in button to reach dashboard", "options": ["click", "wait"], "chosen": "click"}, parent_id="sp1")
    emit(
        "tool_call",
        {"tool": "gui.click", "args": {"selector": "#login-btn"}, "call_id": "c1"},
        span_id="s1",
        parent_id="sp1",
    )
    emit(
        "tool_result",
        {
            "call_id": "c1",
            "ok": True,
            "output": {"clicked": True},
            "latency_ms": 12.4,
            **({"x_driver": "cdp"} if forward_compat else {}),
        },
        span_id="s1",
        parent_id="sp1",
    )
    emit("observation", {"source": "gui", "content": {"html": _SCREEN_HOME_HTML}}, parent_id="sp1")
    emit("span_end", {"name": "ui_login", "ok": True, "duration_ms": 42.0}, span_id="sp1")

    emit(
        "llm_call",
        {
            "model": "local-7b",
            "call_site": "sum_totals",
            "prompt": "Add 120 and 80 and return the integer sum.",
            "response": "200",
            "tokens_in": 16,
            "tokens_out": 2,
            "latency_ms": 185.5,
            "temperature": 0.0,
            **({"x_cost_usd": 0.0001} if forward_compat else {}),
        },
        span_id="s2",
    )
    emit("state_change", {"key": "total", "before": None, "after": 200})

    if forward_compat:
        emit(
            "custom_telemetry",
            {"metric": "memory_rss_mb", "value": 42.5, "tags": ["conformance"]},
            extra={"x_extension_version": 2},
        )

    if include_failure:
        emit(
            "tool_call",
            {"tool": "upload_report", "args": {"dest": "s3://bucket/report.json"}, "call_id": "c2"},
            span_id="s3",
        )
        emit(
            "tool_result",
            {
                "call_id": "c2",
                "ok": False,
                "output": None,
                "error": "TimeoutError: upstream timed out after 5s",
                "latency_ms": 5001.2,
            },
            span_id="s3",
        )
        emit(
            "error",
            {
                "kind": "TimeoutError",
                "message": "upstream timed out after 5s",
                "context": {"tool": "upload_report", "call_id": "c2"},
            },
            span_id="s3",
        )

    if include_run_end:
        emit(
            "run_end",
            {
                "status": "failure" if include_failure else "success",
                "outcome": None if include_failure else {"total": 200},
                "summary": "Upload failed due to timeout" if include_failure else "Completed total calculation (200)",
            },
        )
    return events


def _write_trace(
    path: Path,
    events: list[dict[str, Any]],
    *,
    bom: bool = False,
    truncated_tail: bool = False,
) -> Path:
    lines = [json.dumps(ev, ensure_ascii=False, separators=(",", ":")) for ev in events]
    body = "\n".join(lines) + "\n"
    if truncated_tail:
        body += '{"v":1,"run_id":"conformance-r1","seq":999,"type":"tool_'
    raw = ("\ufeff" if bom else "") + body
    path.write_bytes(raw.encode("utf-8"))
    return path


# ---------------------------------------------------------------------------
# 1. Schema self-checks
# ---------------------------------------------------------------------------
def test_schema_accepts_all_types_and_rejects_violations() -> None:
    schema = _load_schema()
    # Every event in canonical + failure + forward-compat must pass schema
    for ev in _canonical_events(include_failure=True, forward_compat=True):
        assert validate_json_schema(ev, schema) == [], f"valid event rejected: {ev}"

    # Negative cases that schema MUST reject
    base = {
        "v": 1,
        "run_id": "r1",
        "seq": 0,
        "ts": 1766600000.0,
        "type": "run_start",
        "data": {"goal": "g", "agent": "a", "inputs": {}},
    }
    bad_cases = [
        {**base, "v": 2},
        {**base, "v": True},
        {**base, "seq": -1},
        {**base, "seq": False},
        {**base, "ts": "2026-01-01T00:00:00Z"},
        {**base, "run_id": ""},
        {**base, "data": {"goal": "g", "agent": "a"}},  # missing inputs
        {
            "v": 1,
            "run_id": "r1",
            "seq": 1,
            "ts": 1766600001.0,
            "type": "tool_result",
            "data": {"call_id": "c1", "ok": False, "error": "boom", "latency_ms": 1.0},  # missing output
        },
        {
            "v": 1,
            "run_id": "r1",
            "seq": 2,
            "ts": 1766600002.0,
            "type": "llm_call",
            "data": {
                "model": "m",
                "prompt": "p",
                "response": "r",
                "tokens_in": -5,
                "tokens_out": 1,
                "latency_ms": 1.0,
            },
        },
        {
            "v": 1,
            "run_id": "r1",
            "seq": 3,
            "ts": 1766600003.0,
            "type": "run_end",
            "data": {"status": "unknown_status", "outcome": None},
        },
    ]
    for bad in bad_cases:
        errs = validate_json_schema(bad, schema)
        assert errs, f"expected schema violation for {bad!r}"

    # Verify validator rejects 1 vs const: true and True vs const: 1
    assert validate_json_schema(1, {"const": True})
    assert validate_json_schema(True, {"const": 1})


# ---------------------------------------------------------------------------
# 2. All 4 IronTrace producers
# ---------------------------------------------------------------------------
def test_producer_flight_recorder(tmp_path: Path) -> None:
    from flight_recorder import FakeClock, Recorder, validate_file

    schema = _load_schema()
    trace_path = tmp_path / "fr_run.jsonl"
    clock = FakeClock(start=1766600000.0, step=0.01)

    with Recorder(
        goal="Producer conformance check",
        agent="flight-recorder-test",
        inputs={"item": "inv-1"},
        path=trace_path,
        clock=clock,
        deterministic=True,
    ) as rec:
        with rec.span("work", phase="demo"):
            rec.decision("Pick tool", options=["ok_tool", "fail_tool"], chosen="ok_tool")

            @rec.tool
            def ok_tool(x: int) -> int:
                return x * 2

            @rec.tool
            def fail_tool() -> None:
                raise RuntimeError("expected failure")

            val = ok_tool(21)
            rec.state("val", val)
            rec.observe("sensor", {"val": val})
            llm = rec.wrap_llm(lambda p: {"text": "42", "tokens_in": 6, "tokens_out": 2}, model="mock-1b")
            llm("Double 21")
            with pytest.raises(RuntimeError):
                fail_tool()
        rec.set_outcome({"val": 42}, summary="Done with captured failure")

    rep = validate_file(trace_path)
    assert rep.ok, rep.render()
    assert rep.warnings == [], rep.render()
    assert _validate_trace_against_schema(trace_path, schema) == []

    # Verify all 9 core + 2 extension types were produced and failed tool_result has output: null
    objs = [json.loads(ln) for ln in trace_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    seen_types = {o["type"] for o in objs}
    expected_types = {
        "run_start",
        "decision",
        "llm_call",
        "tool_call",
        "tool_result",
        "state_change",
        "observation",
        "error",
        "run_end",
        "span_start",
        "span_end",
    }
    assert expected_types <= seen_types
    failed_results = [o for o in objs if o["type"] == "tool_result" and o["data"]["ok"] is False]
    assert failed_results and failed_results[0]["data"]["output"] is None


def test_producer_knowledge_compiler(tmp_path: Path) -> None:
    from flight_recorder import validate_file
    from knowledge_compiler import RunOptions, TraceWriter, compile_text, run_procedure

    schema = _load_schema()
    doc = (
        "# Conformance Runbook\n\n"
        "## Echo Greeting\n\n"
        "1. Print the greeting.\n\n"
        "```sh\n"
        "echo hello-irontrace\n"
        "```\n"
    )
    bundle = compile_text(doc, path="runbook.md")
    assert bundle.procedures, "expected at least one compiled procedure"
    tw = TraceWriter("kc-conformance-1")
    run_log = run_procedure(bundle.procedures[0], {}, options=RunOptions(), trace=tw)
    assert run_log.ok, run_log.summary()

    trace_path = tmp_path / "kc_run.jsonl"
    tw.write(trace_path)
    rep = validate_file(trace_path)
    assert rep.ok, rep.render()
    assert rep.warnings == [], rep.render()
    assert _validate_trace_against_schema(trace_path, schema) == []


def test_producer_scenario_generator(tmp_path: Path) -> None:
    from flight_recorder import validate_file
    from scenario_generator import CallableTarget, Scenario, irontrace, run_scenarios

    schema = _load_schema()

    def target_fn(val: Any) -> dict[str, Any]:
        if isinstance(val, dict) and val.get("amount", 0) < 0:
            raise RuntimeError("negative amount crash")
        return {"accepted": True, "amount": val.get("amount") if isinstance(val, dict) else 0}

    scenarios = [
        Scenario(id="s-ok", kind="schema", category="valid", input={"amount": 25}, expected={"valid": True}),
        Scenario(id="s-crash", kind="schema", category="boundary", input={"amount": -1}, expected={"valid": True}),
    ]
    report = run_scenarios(scenarios, CallableTarget(target_fn), oracle="auto", minimize_failures=False)
    trace_path = tmp_path / "sg_run.jsonl"
    trace_path.write_text(irontrace(report, goal="Stress-test target_fn"), encoding="utf-8", newline="\n")

    rep = validate_file(trace_path)
    assert rep.ok, rep.render()
    assert rep.warnings == [], rep.render()
    assert _validate_trace_against_schema(trace_path, schema) == []


def test_producer_decision_distiller(tmp_path: Path) -> None:
    from decision_distiller import DecisionModel, build_dataset, generate, irontrace_events, write_irontrace
    from flight_recorder import validate_file

    schema = _load_schema()
    rows = generate("expense", n=80, seed=7)
    ds = build_dataset(rows, label="decision", id_col="report_id", ignore=["rationale"])
    model = DecisionModel.train(ds, prune_mode="none", seed=0, threshold=0.75)
    sample = rows[:8]
    preds = [model.predict(r) for r in sample]
    events = irontrace_events(model, sample, preds, run_id="dd-conformance-1", ts=1766600000.0)

    trace_path = tmp_path / "dd_run.jsonl"
    write_irontrace(trace_path, events)

    rep = validate_file(trace_path)
    assert rep.ok, rep.render()
    assert rep.warnings == [], rep.render()
    assert _validate_trace_against_schema(trace_path, schema) == []


# ---------------------------------------------------------------------------
# 2b. All 6 flight-recorder zero-code trace importers -> schema + validator + 7 consumers
# ---------------------------------------------------------------------------
IMPORTS_DIR = ROOT / "tools" / "flight-recorder" / "examples" / "imports"
IMPORT_FIXTURES: tuple[tuple[str, str], ...] = (
    ("otel", "otel_sample.json"),
    ("openai", "openai_sample.json"),
    ("anthropic", "anthropic_sample.json"),
    ("gemini", "gemini_sample.json"),
    ("claude-code", "claude_code_sample.jsonl"),
    ("langgraph", "langgraph_sample.json"),
)


def _exercise_consumer_on_imported_trace(consumer: str, trace_path: Path, expected_run_id: str) -> None:
    if consumer == "flight-recorder":
        from flight_recorder import load_run, render_timeline, run_stats, validate_file

        run = load_run(trace_path)
        assert run.run_id == expected_run_id
        assert len(run.events) >= 4
        assert run.truncated is False
        stats = run_stats(run)
        assert sum(stats["events"].values()) == len(run.events)
        assert render_timeline(run)
        rep = validate_file(trace_path)
        assert rep.ok and not rep.warnings, rep.render()
        return

    if consumer == "skill-compiler":
        from skill_compiler import load_run

        run = load_run(trace_path)
        assert run.run_id == expected_run_id
        assert len(run.events) >= 4
        assert run.truncated is False
        return

    if consumer == "workflow-distiller":
        from workflow_distiller import collect
        from workflow_distiller.trace import read_events

        events = read_events(trace_path)
        assert len(events) >= 4
        examples, infos = collect([trace_path])
        assert len(infos) == 1
        assert len(examples) >= 1
        return

    if consumer == "exception-engine":
        from exception_engine.parsers import detect_format, parse_file

        raw = trace_path.read_text(encoding="utf-8", errors="replace")
        assert detect_format(raw) == "irontrace"
        errs = parse_file(trace_path)
        assert isinstance(errs, list)
        return

    if consumer == "objective-verifier":
        from objective_verifier.checks import load_trace
        from objective_verifier.crosscheck import claim_from_trace
        from objective_verifier.engine import verify

        events = load_trace(trace_path)
        assert len(events) >= 4
        claim, _warnings = claim_from_trace(trace_path)
        assert claim.status in ("success", "failure", "partial", "unknown")
        res = verify(
            {
                "title": "Imported trace checks",
                "checks": [
                    {"id": "st", "type": "trace_status", "trace": str(trace_path), "status": "success"},
                    {"id": "no_err", "type": "trace_no_errors", "trace": str(trace_path)},
                ],
            },
            root=trace_path.parent,
        )
        assert res.verdict == "ACHIEVED"
        return

    if consumer == "context-optimizer":
        from context_optimizer import ContextOptimizer
        from context_optimizer.model import TRACE
        from context_optimizer.sources import load_file

        src = load_file(trace_path)
        assert src is not None
        assert src.kind == TRACE
        assert isinstance(src.data, list) and len(src.data) >= 4
        sel = ContextOptimizer(seed=0).optimize("summarize agent tool execution", [src], budget=500)
        assert sel.tokens_used <= 500
        return

    if consumer == "gui-mapper":
        from gui_mapper.graph import build_graph, load_session

        steps = load_session(trace_path)
        assert isinstance(steps, list)
        g = build_graph(steps)
        assert len(g.nodes) >= 0
        return

    raise AssertionError(f"unhandled consumer: {consumer}")


@pytest.mark.parametrize(("fmt", "filename"), IMPORT_FIXTURES)
def test_importer_schema_and_validator_conformance(tmp_path: Path, fmt: str, filename: str) -> None:
    from flight_recorder import detect_format, import_file, validate_file

    schema = _load_schema()
    src_path = IMPORTS_DIR / filename
    assert src_path.is_file(), f"missing import fixture: {src_path}"

    assert detect_format(src_path) == fmt

    out_auto = tmp_path / f"{fmt}_auto.jsonl"
    run_auto, resolved_auto, written_auto = import_file(src_path, fmt="auto", output=out_auto)
    assert resolved_auto == fmt
    assert written_auto == out_auto

    out_explicit = tmp_path / f"{fmt}_explicit.jsonl"
    run_explicit, resolved_explicit, written_explicit = import_file(src_path, fmt=fmt, output=out_explicit)
    assert resolved_explicit == fmt
    assert written_explicit == out_explicit

    for label, run_obj, trace_path in (("auto", run_auto, out_auto), ("explicit", run_explicit, out_explicit)):
        rep = validate_file(trace_path)
        assert rep.ok, f"{fmt} ({label}) failed flight_recorder.validate:\n{rep.render()}"
        assert rep.warnings == [], f"{fmt} ({label}) emitted warnings:\n{rep.render()}"
        schema_errs = _validate_trace_against_schema(trace_path, schema)
        assert schema_errs == [], f"{fmt} ({label}) schema errors: {schema_errs}"
        seen_types = {ev.type for ev in run_obj.events}
        assert {"run_start", "llm_call", "tool_call", "tool_result", "run_end"} <= seen_types


@pytest.mark.parametrize(("fmt", "filename"), IMPORT_FIXTURES)
@pytest.mark.parametrize("consumer", CONSUMER_TOOLS)
def test_importer_downstream_consumer_conformance(
    tmp_path: Path, fmt: str, filename: str, consumer: str
) -> None:
    from flight_recorder import import_file

    src_path = IMPORTS_DIR / filename
    trace_path = tmp_path / f"{fmt}_{consumer}.jsonl"
    run_obj, resolved, _ = import_file(src_path, fmt=fmt, output=trace_path)
    assert resolved == fmt
    _exercise_consumer_on_imported_trace(consumer, trace_path, run_obj.run_id)


# ---------------------------------------------------------------------------
# 3. All 7 IronTrace consumers across all 6 conformance scenarios
# ---------------------------------------------------------------------------
def _exercise_consumer(consumer: str, trace_path: Path, scenario: str) -> None:
    if consumer == "flight-recorder":
        from flight_recorder import load_run, render_timeline, run_stats, validate_file

        run = load_run(trace_path)
        assert len(run.events) >= 5
        assert run.run_id == "conformance-r1"
        if scenario in ("missing_run_end", "truncated_tail"):
            assert run.truncated is True
        if scenario == "missing_run_end":
            assert run.status == "incomplete"
        stats = run_stats(run)
        assert sum(stats["events"].values()) == len(run.events)
        assert render_timeline(run)
        if scenario in ("canonical", "utf8_bom", "failed_tool_null_output"):
            rep = validate_file(trace_path)
            assert rep.ok and not rep.warnings, rep.render()
        elif scenario == "forward_compat":
            rep = validate_file(trace_path)
            assert rep.ok, rep.render()
            assert any(w.code == "unknown_type" for w in rep.warnings)
        return

    if consumer == "skill-compiler":
        from skill_compiler import load_run

        run = load_run(trace_path)
        assert run.run_id == "conformance-r1"
        assert len(run.events) >= 5
        if scenario == "missing_run_end":
            assert run.status == "incomplete"
            assert run.truncated is True
        elif scenario == "truncated_tail":
            assert run.truncated is True
        return

    if consumer == "workflow-distiller":
        from workflow_distiller import collect
        from workflow_distiller.trace import read_events

        events = read_events(trace_path)
        assert len(events) >= 5
        examples, infos = collect([trace_path])
        assert len(infos) == 1
        assert len(examples) == 1
        assert examples[0].response == "200"
        if scenario == "missing_run_end":
            assert infos[0].status == "incomplete"
        return

    if consumer == "exception-engine":
        from exception_engine.parsers import detect_format, parse_file

        raw = trace_path.read_text(encoding="utf-8", errors="replace")
        assert detect_format(raw) == "irontrace"
        errs = parse_file(trace_path)
        assert len(errs) >= 1, f"expected extracted error for exception-engine ({scenario})"
        assert any("TimeoutError" in e.exception.exc_type or "timed out" in e.message for e in errs)
        return

    if consumer == "objective-verifier":
        from objective_verifier.checks import load_trace
        from objective_verifier.crosscheck import claim_from_trace
        from objective_verifier.engine import verify

        events = load_trace(trace_path)
        assert len(events) >= 5
        claim, warnings = claim_from_trace(trace_path)
        if scenario == "missing_run_end":
            assert claim.status == "unknown"
            assert warnings
        elif scenario == "failed_tool_null_output":
            res = verify(
                {
                    "title": "No errors check",
                    "checks": [
                        {"id": "no_err", "type": "trace_no_errors", "trace": str(trace_path)},
                        {"id": "called", "type": "trace_tool_called", "trace": str(trace_path), "tool": "upload_report"},
                    ],
                },
                root=trace_path.parent,
            )
            by_id = {c.id: c for c in res.checks}
            assert by_id["no_err"].status == "fail"
            assert by_id["called"].status == "pass"
        else:
            res = verify(
                {
                    "title": "Trace checks",
                    "checks": [
                        {"id": "st", "type": "trace_status", "trace": str(trace_path), "status": "success"},
                        {"id": "no_err", "type": "trace_no_errors", "trace": str(trace_path)},
                    ],
                },
                root=trace_path.parent,
            )
            assert res.verdict == "ACHIEVED"
        return

    if consumer == "context-optimizer":
        from context_optimizer import ContextOptimizer
        from context_optimizer.model import TRACE
        from context_optimizer.sources import load_file

        src = load_file(trace_path)
        assert src is not None
        assert src.kind == TRACE
        assert isinstance(src.data, list) and len(src.data) >= 5
        sel = ContextOptimizer(seed=0).optimize("calculate total and sign in", [src], budget=500)
        assert sel.tokens_used <= 500
        return

    if consumer == "gui-mapper":
        from gui_mapper.graph import build_graph, load_session

        steps = load_session(trace_path)
        assert len(steps) == 2
        assert steps[0].action is not None and steps[0].action["kind"] == "click"
        g = build_graph(steps)
        assert len(g.nodes) == 2
        assert len(g.edges) == 1
        return

    raise AssertionError(f"unhandled consumer: {consumer}")


SCENARIO_CASES = (
    "canonical",
    "utf8_bom",
    "truncated_tail",
    "missing_run_end",
    "forward_compat",
    "failed_tool_null_output",
)


@pytest.mark.parametrize("consumer", CONSUMER_TOOLS)
@pytest.mark.parametrize("scenario", SCENARIO_CASES)
def test_consumer_irontrace_conformance(tmp_path: Path, consumer: str, scenario: str) -> None:
    schema = _load_schema()
    events = _canonical_events(
        include_failure=(scenario == "failed_tool_null_output" or consumer == "exception-engine"),
        include_run_end=(scenario != "missing_run_end"),
        forward_compat=(scenario == "forward_compat"),
    )
    # Every non-truncated event must conform to the canonical JSON Schema
    for ev in events:
        assert validate_json_schema(ev, schema) == [], f"schema failed for {scenario}: {ev}"

    trace_path = _write_trace(
        tmp_path / f"{consumer}_{scenario}.jsonl",
        events,
        bom=(scenario == "utf8_bom"),
        truncated_tail=(scenario == "truncated_tail"),
    )
    _exercise_consumer(consumer, trace_path, scenario)


def test_skill_compiler_end_to_end_on_canonical_traces(tmp_path: Path) -> None:
    """Confirm skill-compiler can also compile valid canonical IronTrace runs end-to-end."""
    from skill_compiler import compile_traces

    paths: list[Path] = []
    for i, batch in enumerate(("b1", "b2")):
        evs = _canonical_events(run_id=f"sc-r{i}")
        evs[0]["data"]["inputs"] = {"workspace": "./work", "batch": batch}
        p = _write_trace(tmp_path / f"run_{i}.jsonl", evs)
        paths.append(p)
    res = compile_traces(paths)
    assert res.program is not None
    assert len(res.program.steps) >= 1


# ---------------------------------------------------------------------------
# 4. All committed example IronTrace files across the repo + docs/IRONTRACE.md
# ---------------------------------------------------------------------------
def _discover_committed_irontrace_files() -> list[Path]:
    found: list[Path] = []
    tools_dir = ROOT / "tools"
    for path in sorted(tools_dir.rglob("*.jsonl")):
        lines = [ln for ln in path.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
        first_obj = None
        for ln in lines:
            try:
                first_obj = json.loads(ln)
                break
            except json.JSONDecodeError:
                continue
        if isinstance(first_obj, dict) and {"v", "run_id", "seq", "type"}.issubset(first_obj):
            found.append(path)
    return found


def test_all_committed_example_irontrace_files_valid() -> None:
    from flight_recorder import validate_file

    schema = _load_schema()
    files = _discover_committed_irontrace_files()
    assert len(files) >= 30, f"expected >= 30 committed IronTrace examples, found {len(files)}"

    failures: list[str] = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        rep = validate_file(path)
        if not rep.ok or rep.warnings:
            failures.append(f"{rel}: flight_recorder validate failed:\n{rep.render()}")
        schema_errs = _validate_trace_against_schema(path, schema)
        if schema_errs:
            failures.append(f"{rel}: schema errors:\n  " + "\n  ".join(schema_errs[:5]))

    assert not failures, "\n\n".join(failures)


def test_irontrace_doc_example_valid() -> None:
    from flight_recorder.validate import validate_text

    schema = _load_schema()
    doc = IRONTRACE_DOC_PATH.read_text(encoding="utf-8")
    m = re.search(r"```jsonl\r?\n(.*?)```", doc, re.S)
    assert m, "could not find ```jsonl example block in docs/IRONTRACE.md"
    snippet = m.group(1)

    rep = validate_text(snippet, path="docs/IRONTRACE.md")
    assert rep.ok and not rep.warnings, rep.render()
    for lineno, line in enumerate(snippet.splitlines(), start=1):
        if line.strip():
            errs = validate_json_schema(json.loads(line), schema)
            assert errs == [], f"docs/IRONTRACE.md example line {lineno}: {errs}"
