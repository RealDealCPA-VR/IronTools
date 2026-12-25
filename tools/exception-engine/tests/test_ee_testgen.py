from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from exception_engine.models import Cluster, ErrorEvent, ExceptionInfo, Frame
from exception_engine.normalize import annotate
from exception_engine.parsers import parse_file
from exception_engine.store import Store
from exception_engine.testgen import (
    derive_reproduction,
    generate_test,
    literal_call_args,
    parse_tool_map,
    resolve_module,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def run_pytest(test_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(test_dir), "-q", "-p", "no:cacheprovider", "--rootdir", str(test_dir.parent)],
        capture_output=True, text=True, cwd=test_dir.parent, stdin=subprocess.DEVNULL, timeout=120,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def cluster_of(events: list[ErrorEvent]) -> Cluster:
    e = events[0]
    return Cluster(e.fingerprint, e.exc_type, e.template, e.stack_signature, len(events), e.ts, e.ts,
                   [e.source], None, events)


def test_literal_call_args() -> None:
    assert literal_call_args('print(parse_amount("1,234.50"))', "parse_amount") == (["1,234.50"], {})
    assert literal_call_args("x = mod.f(1, [2, 3], key={'a': None})", "f") == ([1, [2, 3]], {"key": {"a": None}})
    assert literal_call_args("return f(-1.5)", "f") == ([-1.5], {})
    assert literal_call_args("f(row['x'])", "f") is None
    assert literal_call_args("f(*args)", "f") is None
    assert literal_call_args("f(**kw)", "f") is None
    assert literal_call_args("g(1)", "f") is None
    assert literal_call_args("if f(1):", "f") == ([1], {})
    assert literal_call_args("self.obj.f(1)", "f") is None
    assert literal_call_args("f(1", "f") is None


def test_resolve_module_handles_packages_and_foreign_paths(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "billing" / "core"
    pkg.mkdir(parents=True)
    (tmp_path / "src" / "billing" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "money.py").write_text("def f():\n    pass\n", encoding="utf-8")
    mod, root = resolve_module("/deploy/releases/42/src/billing/core/money.py", tmp_path)
    assert mod == "billing.core.money" and root == (tmp_path / "src").resolve()
    mod, _ = resolve_module("C:\\build\\billing\\core\\money.py", tmp_path / "src")
    assert mod == "billing.core.money"
    assert resolve_module("/nowhere/zzz.py", tmp_path) is None
    assert resolve_module("<stdin>", tmp_path) is None


def test_frame_repro_requires_toplevel_function(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("class C:\n    def f(self, x):\n        raise ValueError(x)\n", encoding="utf-8")
    e = annotate(ErrorEvent(ExceptionInfo("ValueError", "1", [
        Frame("/a/main.py", 1, "main", "C().f(1)"), Frame("/a/m.py", 3, "f", "raise ValueError(x)")])))
    assert derive_reproduction(e, tmp_path) is None


def test_derive_reproduction_strategies(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    shutil.copytree(EXAMPLES / "demo_project", project)
    log_events = parse_file(EXAMPLES / "app.log")
    val = next(e for e in log_events if e.exc_type == "ValueError")
    r = derive_reproduction(val, project)
    assert r is not None and r.strategy == "frame-literal-args"
    assert r.target == "invoicing:parse_amount" and r.args == ["1,234.50"]
    assert Path(r.import_root) == project.resolve()

    trace_events = parse_file(EXAMPLES / "agent_run.jsonl")
    tool_ev = next(e for e in trace_events if e.context.get("tool") == "parse_amount")
    r = derive_reproduction(tool_ev, project, {"parse_amount": "invoicing:parse_amount"})
    assert r.strategy == "tool-map" and r.kwargs == {"text": "2,500.00"}
    assert derive_reproduction(next(e for e in trace_events if e.context.get("tool") == "read_file"), project) is None

    report_events = parse_file(EXAMPLES / "partner_errors.json")
    rep = next(e for e in report_events if "repro" in e.context)
    r = derive_reproduction(rep, project)
    assert r.strategy == "repro-block" and r.args == ["2,500.00"]


def test_parse_tool_map() -> None:
    assert parse_tool_map(["a=m:f", "b = pkg.m:C.g"]) == {"a": "m:f", "b": "pkg.m:C.g"}
    assert parse_tool_map(None) == {}
    with pytest.raises(ValueError):
        parse_tool_map(["nonsense"])


def test_scaffold_is_valid_and_xfails(tmp_path: Path) -> None:
    e = annotate(ErrorEvent(ExceptionInfo("KeyError", "'customer_id'", [Frame("/srv/x/sync.py", 41, "sync", 'upsert(row["customer_id"])')]),
                            context={"logger": "billing.sync", "weird": 'quote " and """ and \\ backslash'},
                            raw='Traceback """ with quotes \\ '))
    gen = generate_test(cluster_of([e]), tmp_path / "t", project_root=tmp_path)
    assert not gen.reproducible and gen.strategy == "scaffold"
    src = gen.path.read_text(encoding="utf-8")
    compile(src, str(gen.path), "exec")
    assert "pytest.mark.xfail" in src and "sync() in /srv/x/sync.py:41" in src
    proc = run_pytest(gen.path.parent)
    assert proc.returncode == 0, proc.stdout
    assert "1 xfailed" in proc.stdout


def test_generated_test_fails_before_fix_and_passes_after(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLES / "demo_project", project)
    tests = tmp_path / "regressions"
    with Store(tmp_path / "f.db") as store:
        store.add(parse_file(EXAMPLES / "app.log"))
        store.add(parse_file(EXAMPLES / "agent_run.jsonl"))
        store.add(parse_file(EXAMPLES / "partner_errors.json"))
        generated = []
        for c in store.clusters(examples=5):
            if c.short_type == "ValueError":
                generated.append(generate_test(c, tests, project_root=project,
                                               tool_map={"parse_amount": "invoicing:parse_amount"}))
    assert len(generated) == 3
    assert {g.strategy for g in generated} == {"frame-literal-args", "tool-map", "repro-block"}
    for g in generated:
        compile(g.path.read_text(encoding="utf-8"), str(g.path), "exec")

    before = run_pytest(tests)
    assert before.returncode == 1, before.stdout
    assert "3 failed" in before.stdout
    assert "still reproduces" in before.stdout

    shutil.copy(EXAMPLES / "fix" / "invoicing.py", project / "invoicing.py")
    after = run_pytest(tests)
    assert after.returncode == 0, after.stdout
    assert "3 passed" in after.stdout


def test_generated_test_propagates_unexpected_errors(tmp_path: Path) -> None:
    (tmp_path / "mod.py").write_text("def f(x):\n    raise TypeError('different bug')\n", encoding="utf-8")
    e = annotate(ErrorEvent(ExceptionInfo("ValueError", "x"), context={"repro": {"callable": "mod:f", "args": [1]}}))
    gen = generate_test(cluster_of([e]), tmp_path / "t", project_root=tmp_path)
    proc = run_pytest(gen.path.parent)
    assert proc.returncode == 1 and "TypeError" in proc.stdout


def test_generate_requires_examples(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        generate_test(Cluster("abc", "X", "", "", 1), tmp_path)


def test_testgen_blocks_code_injection_and_handles_special_floats(tmp_path: Path) -> None:
    import math

    evil = annotate(ErrorEvent(
        ExceptionInfo('Evil"""\nINJECTED_EXC = 1\n"""', "bad", [
            Frame("/a/b.py\n    INJECTED_FRAME = 1 #", 1, "fn\n    INJECTED_FN = 1", "x()\n    INJECTED_LINE = 1"),
        ]),
        context={"tool": "mytool\n    INJECTED_TOOL = 1 #", "nan_v": float("nan"), "inf_v": float("inf"), "ninf_v": float("-inf")},
    ))
    c = Cluster("fp-1/../evil", evil.exc_type, evil.template, evil.stack_signature, 1, examples=[evil])
    gen = generate_test(c, tmp_path / "t")
    assert gen.path.parent == tmp_path / "t"
    src = gen.path.read_text(encoding="utf-8")
    ns: dict = {}
    exec(compile(src, str(gen.path), "exec"), ns)
    for key in ("INJECTED_EXC", "INJECTED_FRAME", "INJECTED_FN", "INJECTED_LINE", "INJECTED_TOOL"):
        assert key not in ns
    assert math.isnan(ns["CAPTURED_CONTEXT"]["nan_v"])
    assert math.isinf(ns["CAPTURED_CONTEXT"]["inf_v"]) and ns["CAPTURED_CONTEXT"]["inf_v"] > 0
    assert math.isinf(ns["CAPTURED_CONTEXT"]["ninf_v"]) and ns["CAPTURED_CONTEXT"]["ninf_v"] < 0
    proc = run_pytest(gen.path.parent)
    assert proc.returncode == 0 and "1 xfailed" in proc.stdout


def test_resolve_module_src_layout_and_traversal_guard(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "mypkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text("def f():\n    pass\n", encoding="utf-8")
    mod, root = resolve_module("/container/app/mypkg/mod.py", tmp_path)
    assert mod == "mypkg.mod" and root == (tmp_path / "src").resolve()

    outside = tmp_path / "outside.py"
    outside.write_text("def f():\n    pass\n", encoding="utf-8")
    assert resolve_module("../outside.py", pkg) is None


def test_literal_call_args_elif_and_target_validation(tmp_path: Path) -> None:
    assert literal_call_args("elif f(1, k='a'):", "f") == ([1], {"k": "a"})
    for bad in ("foo=:", "=m:f", "foo=m:bad()", "foo=:f"):
        with pytest.raises(ValueError):
            parse_tool_map([bad])

    ev_none = annotate(ErrorEvent(
        ExceptionInfo("ValueError", "x"),
        context={"repro": {"callable": "mod:f", "args": None, "kwargs": None}},
    ))
    r = derive_reproduction(ev_none, tmp_path)
    assert r is not None and r.args == [] and r.kwargs == {}

    ev_bad = annotate(ErrorEvent(ExceptionInfo("ValueError", "x"), context={"repro": {"callable": "mod:bad()"}}))
    assert derive_reproduction(ev_bad, tmp_path) is None

    # Truncation must not slice an escaped backslash in half
    from exception_engine.testgen import _safe_oneline
    escaped = _safe_oneline("a" * 159 + "\\U0001", 160)
    assert escaped.endswith("\\\\") and not escaped.endswith("\\\\\\")
