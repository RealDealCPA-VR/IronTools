"""End-to-end compilation on the example traces and synthetic traces."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from skill_compiler import CompileOptions, MockTools, compile_traces, run_program
from skill_compiler.codegen import py_expr, read_fixtures, read_program
from skill_compiler.executor import SkillRuntimeError, check_fixture
from skill_compiler.program import LoopSpec, Program
from skill_compiler.values import describe


def load_module(pkg: Path):
    spec = importlib.util.spec_from_file_location(f"sk_{pkg.name.replace('-', '_')}", pkg / "skill.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def traces(examples_dir: Path) -> Path:
    return examples_dir / "traces"


def args_of(program: Program) -> dict[str, dict[str, str]]:
    return {st.var: {k: describe(v) for k, v in st.args.items()} for st, _ in program.walk()}


def test_invoice_skill(traces: Path, tmp_path: Path) -> None:
    res = compile_traces([traces / "invoice"])
    assert res.ok, res.reasons
    assert res.accepted == ["demo-invoice-success", "demo-invoice-variant"]
    assert "demo-invoice-failure" in res.rejected
    p = res.program
    assert [x.name for x in p.parameters] == ["dir"]
    loop = p.steps[1]
    assert isinstance(loop, LoopSpec) and loop.over == {"ref": "s1"} and loop.iterations == [2, 3]
    a = args_of(p)
    assert a["s2"]["path"] == '"{params.dir}/{item}"'
    assert a["s3"]["prompt"].endswith('JSON:\\n{s2}"')
    assert "join(L1.s3, ', ')" in a["s4"]["prompt"]
    assert a["s5"]["content"] == '"Invoices: {len(s1)}\\nTotal: {s4} USD\\n"'
    assert describe(p.returns) == "{files: len(s1), report: s5['path'], total: float(s4)}"
    assert p.quality["coverage"] == 1.0 and p.quality["generality"] == 1.0
    assert all(c.ok and c.outcome_ok for c in res.checks)


def test_backup_skill_optional_step_and_condition(traces: Path) -> None:
    res = compile_traces([traces / "backup"])
    assert res.ok, res.reasons
    p = res.program
    params = {x.name: x for x in p.parameters}
    assert params["src"].required and params["dest_dir"].required and not params["channel"].required
    notify = p.steps[3]
    assert notify.tool == "notify" and notify.optional and notify.condition == {"ref": "params.channel"}
    assert notify.presence == [0, 2]
    a = args_of(p)
    assert a["s3"]["path"] == '"{params.dest_dir}/{basename(params.src)}"'
    assert a["s4"]["message"] == "\"Backed up {params.src} to {s3['path']} ({s2})\""


def test_triage_skill_dict_items_and_folded_single_iteration(traces: Path) -> None:
    res = compile_traces([traces / "triage"])
    assert res.ok, res.reasons
    loop = res.program.steps[1]
    assert isinstance(loop, LoopSpec)
    assert sorted(loop.iterations) == [1, 2, 3]
    a = args_of(res.program)
    assert a["s3"] == {"label": "s2", "number": "item['number']", "repo": "params.repo"}
    assert describe(res.program.returns) == "{labelled: len(s1), labels: L1.s2}"


@pytest.mark.parametrize("task", ["invoice", "backup", "triage"])
def test_generated_code_matches_interpreter(traces: Path, tmp_path: Path, task: str) -> None:
    res = compile_traces([traces / task])
    pkg = res.write(tmp_path)
    mod = load_module(pkg)
    for fx in read_fixtures(pkg):
        tools_a, tools_b = MockTools(fx["calls"]), MockTools(fx["calls"])
        out_interp = run_program(res.program, fx["params"], tools_a)
        out_code = mod.run(fx["params"], tools_b)
        assert out_interp == out_code
        assert tools_a.made == tools_b.made and not tools_b.remaining
    assert read_program(pkg).to_dict() == res.program.to_dict()
    assert (pkg / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: ")


def test_generated_skill_runs_with_real_tools(traces: Path, tmp_path: Path) -> None:
    """The compiled invoice skill works on a directory it has never seen."""
    pkg = compile_traces([traces / "invoice"]).write(tmp_path)
    mod = load_module(pkg)
    files = {"q1.json": {"amount": "10.00"}, "q2.json": {"amount": "2.50"}, "q3.json": {"amount": "7.25"},
             "q4.json": {"amount": "0.25"}}
    written = {}

    def llm(prompt: str) -> str:
        if prompt.startswith("Extract"):
            return json.loads(prompt.split("\n", 1)[1])["amount"]
        nums = [float(x) for x in prompt.split(":", 1)[1].split(",")]
        return f"{sum(nums):.2f}"

    tools = {
        "list_files": lambda path: sorted(files),
        "read_file": lambda path: json.dumps(files[path.rsplit("/", 1)[1]]),
        "llm": llm,
        "write_report": lambda path, content: written.setdefault(path, content) and {"path": path},
    }
    out = mod.run({"dir": "/data/q"}, tools)
    assert out == {"files": 4, "report": "/data/q/report.txt", "total": 20.0}
    assert written["/data/q/report.txt"] == "Invoices: 4\nTotal: 20.00 USD\n"
    with pytest.raises(mod.SkillError):
        mod.run({}, tools)
    with pytest.raises(mod.SkillError):
        mod.run({"dir": "x"}, {})


def test_single_trace_still_generalizes(traces: Path) -> None:
    res = compile_traces([traces / "invoice" / "demo-invoice-success.jsonl"])
    assert res.ok
    assert [x.name for x in res.program.parameters] == ["dir"]
    assert res.program.quality["score"] < compile_traces([traces / "invoice"]).program.quality["score"]


def test_unexplained_values_become_parameters(trace_factory) -> None:
    t1 = trace_factory("a", {"city": "Paris"}, [("tool", "weather", {"city": "Paris", "units": "metric"}, {"t": 18}),
                                                ("tool", "send", {"to": "ann@example.com", "text": "18"}, "ok")],
                       outcome="ok")
    t2 = trace_factory("b", {"city": "Oslo"}, [("tool", "weather", {"city": "Oslo", "units": "metric"}, {"t": 4}),
                                               ("tool", "send", {"to": "bob@example.com", "text": "4"}, "ok")],
                       outcome="ok")
    res = compile_traces([t1, t2])
    assert res.ok, res.reasons
    p = res.program
    names = {x.name: x for x in p.parameters}
    assert names["send_to"].origin == "promoted" and names["send_to"].examples == ["ann@example.com", "bob@example.com"]
    assert p.steps[0].args["units"] == {"const": "metric"}
    assert describe(p.steps[1].args["text"]) == "\"{s1['t']}\""  # the number rendered as text
    assert p.quality["generality"] < 1.0
    assert any("promoted" in w for w in p.warnings)


def test_condition_parameter_when_no_input_explains(trace_factory) -> None:
    common = [("tool", "build", {"target": "app"}, "ok")]
    t1 = trace_factory("a", {"target": "app"}, common + [("tool", "deploy", {"env": "prod"}, "done")], outcome="ok")
    t2 = trace_factory("b", {"target": "app"}, common, outcome="ok")
    t3 = trace_factory("c", {"target": "app"}, common + [("tool", "deploy", {"env": "prod"}, "done")], outcome="ok")
    res = compile_traces([t1, t2, t3])
    assert res.ok, res.reasons
    dep = res.program.steps[1]
    assert dep.optional and dep.condition == {"ref": "params.include_s2"}
    param = res.program.param("include_s2")
    assert param.origin == "condition" and param.default is True and not param.required
    assert [fx["params"]["include_s2"] for fx in res.fixtures] == [True, False, True]


def test_rejections(trace_factory) -> None:
    bad = compile_traces([trace_factory("f", {}, [("tool", "t", {}, 1)], status="failure")])
    assert not bad.ok and bad.program is None and "need at least 1" in bad.reasons[0]
    a = trace_factory("a", {}, [("tool", "a1", {}, 1), ("tool", "a2", {}, 2), ("tool", "a3", {}, 3)])
    b = trace_factory("b", {}, [("tool", "b1", {}, 1), ("tool", "b2", {}, 2), ("tool", "a3", {}, 3)])
    res = compile_traces([a, b])
    assert not res.ok and any("inconsistent step sequences" in r for r in res.reasons)
    assert res.quality["consistency"] == pytest.approx(0.2)
    few = compile_traces([a], CompileOptions(min_traces=2))
    assert not few.ok and "need at least 2" in few.reasons[0]
    unreadable = compile_traces([trace_factory("ok", {}, [("tool", "t", {}, 1)]), Path("missing-file.jsonl")])
    assert "missing-file.jsonl" in unreadable.rejected


def test_self_check_detects_wrong_program(traces: Path) -> None:
    res = compile_traces([traces / "backup"])
    prog = res.program
    prog.steps[0].args["path"] = {"const": "/etc/other"}
    assert not check_fixture(prog, res.fixtures[0]).ok
    with pytest.raises(SkillRuntimeError):
        run_program(prog, {}, MockTools([]))


def test_py_expr_round_trip() -> None:
    from skill_compiler.values import Context, evaluate

    expr = {"object": {"a": {"template": [{"lit": "x{y}'\"\n"}, {"ref": "params.p"}]},
                       "b": {"join": {"ref": "s1"}, "sep": "; "}, "c": {"num": {"ref": "s2"}, "as": "int"},
                       "d": {"basename": {"ref": "params.p"}}, "e": {"array": [{"len": {"ref": "s1"}}]}}}
    ctx = Context(params={"p": "dir/f.txt"})
    ctx.set_output("s1", ["u", 2])
    ctx.set_output("s2", "41")
    code = py_expr(expr)
    helpers = {}
    exec(  # noqa: S102 - generated helper definitions under test
        "import json\n"
        "def _s(v): return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)\n"
        "def _num(v, k):\n    n = float(str(v))\n    return int(n) if k == 'int' else n\n"
        "def _basename(v): return str(v).replace('\\\\', '/').rstrip('/').rsplit('/', 1)[-1]\n", helpers)
    value = eval(code, {**helpers, "params": ctx.params, "s1": ["u", 2], "s2": "41"})  # noqa: S307
    assert value == evaluate(expr, ctx)
    assert py_expr({"template": []}) == "''"


def test_codegen_escapes_windows_paths_and_triple_quotes(trace_factory, tmp_path: Path) -> None:
    import ast
    from skill_compiler.gate import run_tests

    goal = 'Clean C:\\Users\\alice\\temp and handle """triple""" & trailing"'
    t = trace_factory(
        "win",
        {"path": r"C:\Users\alice\file.txt"},
        [("tool", "clean", {"p": r"C:\Users\alice\file.txt"}, "ok")],
        outcome="ok",
        goal=goal,
    )
    res = compile_traces([t], CompileOptions(name="clean-win-paths"))
    assert res.ok, res.reasons
    pkg = res.write(tmp_path)
    code = (pkg / "skill.py").read_text(encoding="utf-8")
    ast.parse(code)
    gate = run_tests(pkg, timeout=120)
    assert gate.ok, gate.output


def test_path_traversal_name_rejected(trace_factory) -> None:
    t = trace_factory("ok", {"x": "a"}, [("tool", "run", {"x": "a"}, "done")], outcome="done")
    for bad in ("../../evil", "a/b", "a\\b", ".hidden", "has space", "foo..bar"):
        with pytest.raises(ValueError):
            compile_traces([t], CompileOptions(name=bad))


def test_condition_param_avoids_input_name_collision(trace_factory) -> None:
    t1 = trace_factory("a", {"include_s2": "always", "target": "app"},
                       [("tool", "build", {"target": "app", "tag": "always"}, "ok"),
                        ("tool", "deploy", {"env": "prod"}, "done")], outcome="ok")
    t2 = trace_factory("b", {"include_s2": "always", "target": "app"},
                       [("tool", "build", {"target": "app", "tag": "always"}, "ok")], outcome="ok")
    res = compile_traces([t1, t2])
    assert res.ok, res.reasons
    dep = res.program.steps[1]
    assert dep.optional and dep.condition == {"ref": "params.include_s2_2"}


def test_mock_tools_distinguishes_bool_from_int() -> None:
    from skill_compiler.executor import MockMismatch

    mt = MockTools([{"tool": "set_flag", "args": {"enabled": True}, "output": "ok"}])
    with pytest.raises(MockMismatch):
        mt["set_flag"](enabled=1)


def test_compile_empty_input_list_loop_end_to_end(trace_factory, tmp_path: Path) -> None:
    from skill_compiler.gate import run_tests

    t1 = trace_factory("two", {"pages": ["one", "two"]}, [
        ("tool", "fetch", {"url": "https://x/one"}, "r1"),
        ("tool", "fetch", {"url": "https://x/two"}, "r2"),
        ("tool", "done", {}, "ok"),
    ], outcome="ok", goal="Fetch pages")
    t2 = trace_factory("zero", {"pages": []}, [
        ("tool", "done", {}, "ok"),
    ], outcome="ok", goal="Fetch pages")
    res = compile_traces([t1, t2])
    assert res.ok, res.reasons
    pkg = res.write(tmp_path)
    assert run_tests(pkg, timeout=120).ok
