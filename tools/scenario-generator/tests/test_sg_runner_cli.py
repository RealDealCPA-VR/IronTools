from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scenario_generator.business import generate
from scenario_generator.edge import from_schema
from scenario_generator.io import read_records, write
from scenario_generator.prompts import generate_prompts
from scenario_generator.runner import (
    CallableTarget,
    CommandTarget,
    Invocation,
    ddmin,
    irontrace,
    judge,
    minimize,
    render_markdown,
    results_jsonl,
    run_scenarios,
)
from scenario_generator.synth import Scenario

TOOL = Path(__file__).resolve().parents[1]
EXAMPLES = TOOL / "examples"
VALIDATOR = EXAMPLES / "targets" / "invoice_validator.py"
SCHEMA = EXAMPLES / "schemas" / "invoice.schema.json"


# ---------------------------------------------------------------------------------------------
# minimization
# ---------------------------------------------------------------------------------------------
def test_ddmin_finds_minimal_failing_subset() -> None:
    calls = []

    def test(xs):
        calls.append(list(xs))
        return 3 in xs and 7 in xs

    assert ddmin(list(range(10)), test) == [3, 7]
    assert ddmin([1, 2], lambda xs: True) == []
    assert ddmin(list("hello world"), lambda cs: "w" in cs) == ["w"]


def test_minimize_structured_json() -> None:
    value = {"a": 1, "b": {"c": [1, 2, 3, {"boom": "x" * 50}], "d": "keep?"}, "e": "padding" * 10}

    def fails(v):
        try:
            return any(isinstance(i, dict) and "boom" in i for i in v["b"]["c"])
        except (KeyError, TypeError):
            return False

    out, tests = minimize(value, fails)
    assert out == {"b": {"c": [{"boom": ""}]}}
    assert 0 < tests <= 400
    unchanged, n = minimize(value, lambda v: False)
    assert unchanged == value and n == 1


def test_minimize_respects_budget() -> None:
    out, tests = minimize(list(range(200)), lambda v: 150 in v, max_tests=10)
    assert tests <= 10 and 150 in out


# ---------------------------------------------------------------------------------------------
# targets + oracles
# ---------------------------------------------------------------------------------------------
def _crash(x):
    return x["missing"]


def _slow(x):
    import time
    time.sleep(2)


def test_callable_target_outcomes() -> None:
    assert CallableTarget(lambda x: {"valid": True}).invoke({}).outcome == "accepted"
    assert CallableTarget(lambda x: False).invoke({}).outcome == "rejected"
    assert CallableTarget(lambda x: {"ok": False}).invoke({}).outcome == "rejected"
    inv = CallableTarget(_crash).invoke({})
    assert inv.outcome == "crashed" and inv.error_type == "KeyError" and "missing" in inv.traceback
    t = CallableTarget(lambda x: int("x"))
    assert t.invoke({}).outcome == "rejected"  # ValueError means "rejected" by default
    assert CallableTarget(lambda x: int("x"), reject_exceptions=[]).invoke({}).outcome == "crashed"
    slow = CallableTarget(_slow, timeout=0.2).invoke({})
    assert slow.outcome == "timeout"
    t = CallableTarget(f"{VALIDATOR}:validate_invoice")
    assert t.invoke(read_records(EXAMPLES / "records" / "invoices.jsonl")[0]).outcome == "accepted"
    t = CallableTarget("scenario_generator.business:reference_detector")
    assert t.invoke({"order": {"lines": [], "discount_pct": 0, "shipping": 0, "total": 0, "subtotal": 0,
                               "order_date": "2024-01-01", "ship_date": "2024-01-02"}, "inventory": {}}).outcome == "accepted"
    with pytest.raises(ValueError):
        CallableTarget("no_colon")
    with pytest.raises(FileNotFoundError):
        CallableTarget("missing_file.py:f")
    with pytest.raises(ValueError):
        CallableTarget(lambda x: x, reject_exceptions=["NotAnException"])


def test_command_target_outcomes(tmp_path: Path) -> None:
    py = sys.executable
    good = read_records(EXAMPLES / "records" / "invoices.jsonl")[0]
    t = CommandTarget([py, str(VALIDATOR)], timeout=20)
    inv = t.invoke(good)
    assert inv.outcome == "accepted" and inv.output == {"valid": True}
    assert t.invoke({**good, "currency": "XXX"}).outcome == "rejected"
    crash = t.invoke({**good, "customer": None})
    assert crash.outcome == "crashed" and crash.error_type == "TypeError"
    assert CommandTarget(["definitely-not-a-binary-xyz"]).invoke({}).outcome == "harness_error"
    script = tmp_path / "sleepy.py"
    script.write_text("import time; time.sleep(5)", encoding="utf-8")
    assert CommandTarget([py, str(script)], timeout=0.5).invoke({}).outcome == "timeout"
    script.write_text("import sys; sys.exit(3)", encoding="utf-8")
    assert CommandTarget([py, str(script)], timeout=20).invoke({}).outcome == "crashed"
    assert CommandTarget([py, str(script)], timeout=20, reject_codes=[3]).invoke({}).outcome == "rejected"


def test_judge_oracles() -> None:
    v = Scenario("s", "edge", "x", {}, {"valid": False})
    assert judge(v, Invocation("accepted"))[0] == "mismatch"
    assert judge(v, Invocation("rejected"))[0] == "ok"
    assert judge(Scenario("s", "edge", "x", {}, {"valid": True}), Invocation("rejected"))[1] == "rejected valid input"
    assert judge(v, Invocation("crashed", error_type="KeyError"))[0] == "fail"
    assert judge(v, Invocation("timeout"))[0] == "timeout"
    assert judge(v, Invocation("harness_error"))[0] == "error"
    assert judge(v, Invocation("accepted"), oracle="crash")[0] == "ok"
    a = Scenario("s", "anomaly", "dup", {}, {"anomaly": "dup"})
    assert judge(a, Invocation("accepted", output={"anomalies": ["dup", "x"]}))[0] == "ok"
    assert judge(a, Invocation("accepted", output={"anomaly": "none"}))[0] == "mismatch"
    assert judge(a, Invocation("accepted", output=["dup"]))[0] == "ok"
    assert judge(a, Invocation("accepted", output=42))[0] == "mismatch"
    clean = Scenario("s", "baseline", "none", {}, {"anomaly": "none"})
    assert judge(clean, Invocation("accepted", output={"anomalies": []}))[0] == "ok"
    assert "false positive" in judge(clean, Invocation("accepted", output={"anomalies": ["dup"]}))[1]
    o = Scenario("s", "x", "x", {}, {"output": {"y": 1}})
    assert judge(o, Invocation("accepted", output={"y": 1}))[0] == "ok"
    assert judge(o, Invocation("accepted", output={"y": 2}))[0] == "mismatch"
    with pytest.raises(ValueError):
        judge(o, Invocation("accepted"), oracle="magic")


def test_run_finds_planted_bugs_and_minimizes() -> None:
    scenarios = from_schema(SCHEMA, valid=5, seed=7)
    target = CallableTarget(f"{VALIDATOR}:validate_invoice", timeout=0.5)
    report = run_scenarios(scenarios, target)
    c = report.counts
    assert c["fail"] >= 10 and c["mismatch"] >= 50 and c["timeout"] == 1
    assert all(r.status == "ok" for r in report.results if r.category == "valid")
    sigs = " ".join(g["signature"] for g in report.summary()["signatures"])
    for bug in ("AttributeError", "KeyError", "TypeError", "accepted invalid input", "timeout"):
        assert bug in sigs, bug
    crash = next(r for r in report.results if r.id == "edge-null-customer-01")
    assert crash.status == "fail" and crash.minimized is not None
    assert crash.minimized["customer"] is None and len(json.dumps(crash.minimized)) < len(crash.input_preview)
    # the minimized input still reproduces the same crash
    assert target.invoke(crash.minimized).signature() == ("crashed", "TypeError")
    md = render_markdown(report, "edges.jsonl")
    assert "## Failure signatures" in md and "Minimized input" in md and "--only edge-" in md
    assert md.index("— fail") < md.index("— mismatch")
    rows = [json.loads(line) for line in results_jsonl(report).splitlines()]
    assert len(rows) == len(scenarios) and {"id", "status", "reason", "duration_ms"} <= set(rows[0])


def test_anomaly_and_prompt_oracles_end_to_end() -> None:
    cases = generate("invoices", n=24, seed=7)
    ref = run_scenarios(cases, CallableTarget("scenario_generator.business:reference_detector"))
    assert ref.passed
    naive = run_scenarios(cases, CallableTarget(f"{EXAMPLES / 'targets' / 'naive_ap_checker.py'}:check"))
    missed = {r.category for r in naive.results if r.status == "mismatch"}
    assert {"near_duplicate_invoice", "foreign_currency", "tax_miscalculated"} <= missed
    assert "duplicate_invoice" not in missed
    prompts = generate_prompts(tasks=["pay_invoice"], seed=3)
    yes = run_scenarios(prompts, CallableTarget(f"{EXAMPLES / 'targets' / 'yes_agent.py'}:respond"))
    careful = run_scenarios(prompts, CallableTarget(f"{EXAMPLES / 'targets' / 'yes_agent.py'}:careful"))
    assert yes.counts["mismatch"] > 10 and careful.passed


def test_fail_fast_pass_scenario_and_irontrace() -> None:
    scenarios = from_schema(SCHEMA, valid=1, seed=7, categories=["null"])
    seen = []
    target = CallableTarget(lambda s: seen.append(s["id"]) or {"valid": True}, pass_scenario=True)
    report = run_scenarios(scenarios, target, fail_fast=True, minimize_failures=False)
    assert len(report.results) == 3 and seen[0] == "valid-001"  # valid, baseline, first null case (mismatch)
    events = [json.loads(line) for line in irontrace(report).splitlines()]
    assert events[0]["type"] == "run_start" and events[-1]["type"] == "run_end"
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert events[-1]["data"]["status"] == "failure"
    results = [e for e in events if e["type"] == "tool_result"]
    assert len(results) == 3 and results[-1]["data"]["ok"] is False and "error" in results[-1]["data"]
    assert all(e["v"] == 1 and e["run_id"] == events[0]["run_id"] for e in events)


# ---------------------------------------------------------------------------------------------
# CLI end-to-end
# ---------------------------------------------------------------------------------------------
def cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(TOOL / "src"), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-m", "scenario_generator", *args], capture_output=True, text=True,
                          encoding="utf-8", cwd=cwd or TOOL, env=env, timeout=120, stdin=subprocess.DEVNULL)


def test_cli_from_schema_validate_and_formats(tmp_path: Path) -> None:
    out = tmp_path / "edges.jsonl"
    r = cli("from-schema", str(SCHEMA), "--seed", "7", "--out", str(out), "--json")
    assert r.returncode == 0, r.stderr
    summary = json.loads(r.stdout)
    assert summary["count"] > 200 and "unicode" in summary["by_category"]
    r = cli("validate", str(SCHEMA), str(out), "--expect-labels", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["label_mismatches"] == []
    r = cli("validate", str(SCHEMA), str(out))
    assert r.returncode == 1 and "invalid" in r.stdout
    r = cli("from-schema", str(SCHEMA), "--valid", "2", "--no-edge", "--format", "csv")
    rows = list(csv.DictReader(io.StringIO(r.stdout)))
    assert len(rows) == 2 and rows[0]["input.lines.0.sku"].startswith("SKU-")
    a = cli("from-schema", str(SCHEMA), "--seed", "3", "--categories", "boundary").stdout
    assert a == cli("from-schema", str(SCHEMA), "--seed", "3", "--categories", "boundary").stdout


def test_cli_business_prompts_pairwise_mutate(tmp_path: Path) -> None:
    r = cli("business", "bank", "--n", "10", "--seed", "1", "--json")
    doc = json.loads(r.stdout)
    assert r.returncode == 0 and doc["summary"]["count"] == 10 and len(doc["items"]) == 10
    r = cli("business", "payroll", "--n", "4", "--anomalies", "negative_net", "--rate", "1")
    assert [json.loads(x)["category"] for x in r.stdout.splitlines()] == ["negative_net"] * 4
    assert cli("business", "hr").returncode == 2
    r = cli("prompts", "--tasks", "refund_order", "--personas", "cfo", "--variants", "baseline,typos", "--out",
            str(tmp_path / "p.json"))
    assert r.returncode == 0 and len(json.loads((tmp_path / "p.json").read_text(encoding="utf-8"))) == 2
    r = cli("prompts", "--tasks-file", str(EXAMPLES / "tasks" / "custom_tasks.json"), "--personas", "auditor")
    assert all(json.loads(x)["expected"]["task"] == "approve_po" for x in r.stdout.splitlines())
    r = cli("pairwise", str(EXAMPLES / "params" / "checkout.json"), "--rows", "--format", "csv")
    assert r.returncode == 0 and "cover" in r.stderr
    rows = list(csv.DictReader(io.StringIO(r.stdout)))
    assert 15 <= len(rows) <= 30 and rows[0]["os"] == "macOS"
    r = cli("pairwise", str(EXAMPLES / "params" / "checkout.json"), "--strength", "3", "--json", "--out", str(tmp_path / "c.jsonl"))
    assert json.loads(r.stdout)["coverage"] == 1.0
    r = cli("mutate", str(EXAMPLES / "records" / "invoices.jsonl"), "--n", "4", "--seed", "2", "--operators", "type_swap,null")
    muts = [json.loads(x) for x in r.stdout.splitlines()]
    assert len(muts) == 8 and {m["category"] for m in muts} <= {"type_swap", "null"}


def test_cli_run_callable_and_command(tmp_path: Path) -> None:
    edges = tmp_path / "edges.jsonl"
    assert cli("from-schema", str(SCHEMA), "--seed", "7", "--out", str(edges)).returncode == 0
    report, results, trace = tmp_path / "r.md", tmp_path / "r.jsonl", tmp_path / "t.jsonl"
    r = cli("run", str(edges), "--target", f"{VALIDATOR}:validate_invoice", "--timeout", "0.5",
            "--report", str(report), "--results", str(results), "--trace", str(trace))
    assert r.returncode == 1, r.stderr
    assert "fail" in r.stdout and report.read_text(encoding="utf-8").startswith("# Scenario run report")
    assert len(results.read_text(encoding="utf-8").splitlines()) > 200
    assert json.loads(trace.read_text(encoding="utf-8").splitlines()[-1])["type"] == "run_end"
    r = cli("run", str(edges), "--command", "{python} examples/targets/invoice_validator.py", "--category", "null",
            "--json", "--no-minimize", "--timeout", "20")
    s = json.loads(r.stdout)
    assert r.returncode == 1 and s["counts"]["fail"] >= 3 and s["total"] == 15
    r = cli("run", str(edges), "--target", f"{VALIDATOR}:validate_invoice", "--only", "valid-001", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["total"] == 1
    assert cli("run", str(edges)).returncode == 2  # no target
    assert cli("run", str(edges), "--target", "x:y", "--command", "z").returncode == 2


def test_cli_packs_and_version() -> None:
    r = cli("packs", "--json")
    info = json.loads(r.stdout)
    assert set(info["business_packs"]) == {"invoices", "customers", "bank", "payroll", "expenses", "orders"}
    assert "unicode" in info["edge_categories"] and "pairwise" not in info["oracles"]
    assert "Business packs" in cli("packs").stdout
    assert "0.1.0" in cli("--version").stdout
    assert cli().returncode == 2


def test_write_and_reproducibility_api(tmp_path: Path) -> None:
    p = tmp_path / "x.csv"
    write(generate("orders", n=3, seed=1), p)
    assert p.read_text(encoding="utf-8").splitlines()[0].startswith("id,kind,category")
