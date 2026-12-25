from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def run(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, "-m", "decision_distiller", *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=cwd, timeout=120)
    if check and proc.returncode != 0:
        raise AssertionError(f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
    return proc


@pytest.fixture(scope="module")
def workspace(tmp_path_factory):
    d = tmp_path_factory.mktemp("dd_cli")
    run("generate", "expense", "--rows", "600", "--seed", "1", "--out", str(d / "hist.csv"))
    run("train", str(d / "hist.csv"), "--label", "decision", "--rationale", "rationale", "--id", "report_id",
        "--folds", "3", "--out", str(d / "model.json"))
    return d


def test_version_and_help():
    assert "decision-distiller" in run("--version").stdout
    out = run("--help").stdout
    for cmd in ("train", "predict", "explain", "evaluate", "export", "rules", "drift", "audit", "threshold", "mine"):
        assert cmd in out


def test_generate_all(tmp_path):
    for name in ("expense", "gl_coding", "credit_limit", "payment_hold"):
        out = run("generate", name, "--rows", "50", "--out", str(tmp_path / f"{name}.jsonl")).stdout
        assert "wrote 50 rows" in out
        assert len((tmp_path / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()) == 50


def test_train_json_and_model_file(workspace, tmp_path):
    out = run("train", str(workspace / "hist.csv"), "--label", "decision", "--id", "report_id", "--folds", "3",
              "--criterion", "entropy", "--class-weight", "balanced", "--target-accuracy", "0.9",
              "--out", str(tmp_path / "m.json"), "--json").stdout
    data = json.loads(out)
    assert data["cv_accuracy"] > 0.8 and data["tree"]["leaves"] >= 2
    model = json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))
    assert model["params"]["criterion"] == "entropy" and model["params"]["class_weight"] == "balanced"
    assert json.loads((workspace / "model.json").read_text(encoding="utf-8"))["metrics"]["rationale"]["suggestions"]


def test_predict_and_explain(workspace):
    out = run("predict", str(workspace / "model.json"), str(workspace / "hist.csv"),
              "--out", str(workspace / "pred.csv")).stdout
    assert "600 rows" in out and "automated" in out and "accuracy vs 'decision'" in out
    header = (workspace / "pred.csv").read_text(encoding="utf-8").splitlines()[0]
    assert "confidence" in header and "escalated" in header
    run("predict", str(workspace / "model.json"), str(workspace / "hist.csv"), "--trace", str(workspace / "run.jsonl"))
    events = [json.loads(l) for l in (workspace / "run.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[0]["type"] == "run_start" and events[-1]["type"] == "run_end" and len(events) == 602
    assert [e["seq"] for e in events] == list(range(602))
    assert events[1]["type"] == "decision" and "ESCALATE_TO_HUMAN" in events[1]["data"]["options"]
    assert events[1]["data"]["record_id"].startswith("EXP-")
    js = json.loads(run("predict", str(workspace / "model.json"), str(workspace / "hist.csv"), "--json",
                        "--threshold", "0").stdout)
    assert js["summary"]["escalated"] == 0 and len(js["predictions"]) == 600
    rec = json.dumps({"employee_level": "staff", "category": "travel", "amount": "$120", "has_receipt": "no",
                      "days_since_trip": 3})
    text = run("explain", str(workspace / "model.json"), "--record", rec, "--threshold", "0").stdout
    assert "Decision: reject" in text and "has_receipt" in text
    js = json.loads(run("explain", str(workspace / "model.json"), "--data", str(workspace / "hist.csv"),
                        "--row", "3", "--json").stdout)
    assert len(js) == 1 and "confidence" in js[0]
    bad = run("explain", str(workspace / "model.json"), "--record", "{nope", check=False)
    assert bad.returncode == 1 and "error:" in bad.stderr


def test_evaluate(workspace):
    out = run("evaluate", str(workspace / "hist.csv"), "--label", "decision", "--rationale", "rationale",
              "--id", "report_id", "--folds", "3", "--prune", "none").stdout
    assert "3-fold stratified CV" in out and "confusion" in out and "precision" in out
    js = json.loads(run("evaluate", str(workspace / "hist.csv"), "--label", "decision", "--rationale", "rationale",
                        "--id", "report_id", "--folds", "3", "--json").stdout)
    assert js["alpha"] > 0 and 0.8 < js["accuracy"] <= 1.0


def test_exports_and_rules(workspace):
    for fmt in ("python", "json", "rules", "mermaid", "policy"):
        run("export", str(workspace / "model.json"), "--format", fmt, "--out", str(workspace / f"out.{fmt}"))
    assert (workspace / "out.mermaid").read_text(encoding="utf-8").startswith("flowchart TD")
    assert "# Decision policy" in (workspace / "out.policy").read_text(encoding="utf-8")
    # the exported module runs standalone (no package on the path) as a stdin/stdout filter
    policy = workspace / "standalone_policy.py"
    policy.write_text((workspace / "out.python").read_text(encoding="utf-8"), encoding="utf-8")
    rec = {"employee_level": "staff", "category": "travel", "amount": "$120", "has_receipt": "no", "days_since_trip": 3}
    proc = subprocess.run([sys.executable, "-I", str(policy)], input=json.dumps(rec) + "\n", capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["suggested"] == "reject"
    rules = run("rules", str(workspace / "model.json")).stdout
    assert rules.count("IF ") >= 2 and "[conf" in rules
    js = json.loads(run("rules", str(workspace / "model.json"), "--decision", "reject", "--json").stdout)
    assert js and all(r["then"] == "reject" for r in js)
    assert run("export", str(workspace / "model.json"), "--format", "rules").stdout.startswith("IF ")


def test_drift(workspace):
    stable = run("drift", str(workspace / "model.json"), str(workspace / "hist.csv")).stdout
    assert "overall STABLE" in stable
    proc = run("drift", str(workspace / "model.json"), str(EXAMPLES / "expense_new.csv"), "--fail-on-drift",
               check=False)
    assert proc.returncode == 2 and "SIGNIFICANT" in proc.stdout and "category" in proc.stdout
    js = json.loads(run("drift", str(workspace / "model.json"), str(EXAMPLES / "expense_new.csv"), "--json").stdout)
    assert js["features"]["category"]["severity"] == "significant"
    assert "predicted_decisions" in js


def test_audit(workspace):
    out = run("audit", str(workspace / "hist.csv"), "--label", "decision", "--rationale", "rationale", "--id",
              "report_id", "--policy", str(EXAMPLES / "expense_policy.txt"), "--model",
              str(workspace / "model.json")).stdout
    assert "identical cases decided differently" in out and "explicit policy: 7 rule(s)" in out
    assert "[error] manager-entertainment" in out
    js = json.loads(run("audit", str(workspace / "hist.csv"), "--label", "decision", "--rationale", "rationale",
                        "--id", "report_id", "--features", "employee_level", "category", "--json").stdout)
    assert js["inconsistencies"]["features"] == ["employee_level", "category"]
    bad = run("audit", str(workspace / "hist.csv"), "--label", "decision", "--features", "nope", check=False)
    assert bad.returncode == 1 and "unknown feature" in bad.stderr


def test_threshold(workspace, tmp_path):
    out = run("threshold", str(workspace / "model.json"), "--target-accuracy", "0.85").stdout
    assert "cross-validated" in out and "<- recommended" in out
    m = tmp_path / "m.json"
    m.write_text((workspace / "model.json").read_text(encoding="utf-8"), encoding="utf-8")
    js = json.loads(run("threshold", str(m), str(workspace / "hist.csv"), "--target-accuracy", "0.85", "--apply",
                        "--json").stdout)
    assert js["recommended"]["accuracy"] >= 0.85
    assert json.loads(m.read_text(encoding="utf-8"))["threshold"] == js["recommended"]["threshold"]
    none = run("threshold", str(m), "--target-accuracy", "1.01", check=False)
    assert none.returncode == 1 and "no threshold" in none.stdout


def test_mine(workspace):
    out = run("mine", str(workspace / "hist.csv"), "--label", "decision", "--rationale", "rationale",
              "--model", str(workspace / "model.json")).stdout
    assert "reject:" in out and "duplicate" in out
    js = json.loads(run("mine", str(workspace / "hist.csv"), "--label", "decision", "--rationale", "rationale",
                        "--no-tree", "--json").stdout)
    assert js["used_predictions"] is False and js["top_terms"]


def test_errors(tmp_path):
    proc = run("train", str(tmp_path / "missing.csv"), "--label", "x", check=False)
    assert proc.returncode == 1 and "not found" in proc.stderr
    (tmp_path / "d.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    proc = run("train", str(tmp_path / "d.csv"), "--label", "zzz", check=False)
    assert proc.returncode == 1 and "label column" in proc.stderr
    proc = run("train", str(tmp_path / "d.csv"), "--label", "b", "--prune", "sometimes", check=False)
    assert proc.returncode == 1 and "--prune" in proc.stderr


def test_cli_hardening_edge_cases(workspace, tmp_path):
    # Blank label column in predict data must not print bogus 0.000 accuracy
    blank = tmp_path / "blank.csv"
    blank.write_text(
        "report_id,submitted,employee_level,department,category,amount,has_receipt,vendor_status,days_since_trip,international,decision,rationale\n"
        "EXP-1,2025-05-01,staff,sales,meals,$40,yes,preferred,3,false,,\n",
        encoding="utf-8",
    )
    out = run("predict", str(workspace / "model.json"), str(blank)).stdout
    assert "accuracy vs" not in out

    # Non-dict JSON in --record and empty --data return clean CLI errors (no tracebacks)
    empty = tmp_path / "empty.csv"
    empty.write_text("employee_level,category,amount,decision\n", encoding="utf-8")
    for args in (
        ("explain", str(workspace / "model.json"), "--record", "123"),
        ("explain", str(workspace / "model.json"), "--record", '"abc"'),
        ("explain", str(workspace / "model.json"), "--data", str(empty), "--row", "0"),
        ("drift", str(workspace / "model.json"), str(empty)),
        ("train", str(workspace / "hist.csv"), "--label", "decision", "--prune", "-0.1", "--out", str(tmp_path / "x.json")),
        ("train", str(workspace / "hist.csv"), "--label", "decision", "--folds", "1", "--out", str(tmp_path / "x.json")),
        ("train", str(workspace / "hist.csv"), "--label", "decision", "--confidence-level", "1.5", "--out", str(tmp_path / "x.json")),
        ("train", str(workspace / "hist.csv"), "--label", "decision", "--class-weight", "[1, 2]", "--out", str(tmp_path / "x.json")),
        ("audit", str(workspace / "hist.csv"), "--label", "decision", "--bin-numeric", "1"),
    ):
        proc = run(*args, check=False)
        assert proc.returncode == 1 and "error:" in proc.stderr and "Traceback" not in proc.stderr

    # train --threshold 1.0 prints clean message without bogus 0.0% accuracy
    out1 = run("train", str(workspace / "hist.csv"), "--label", "decision", "--id", "report_id",
               "--folds", "3", "--threshold", "1.0", "--out", str(tmp_path / "esc_all.json")).stdout
    assert "all -> ESCALATE_TO_HUMAN" in out1

    # threshold --apply updates metrics['threshold'] so policy markdown stays consistent
    m_copy = tmp_path / "m_apply.json"
    m_copy.write_text((workspace / "model.json").read_text(encoding="utf-8"), encoding="utf-8")
    js = json.loads(run("threshold", str(m_copy), "--target-accuracy", "0.85", "--apply", "--json").stdout)
    saved = json.loads(m_copy.read_text(encoding="utf-8"))
    assert saved["metrics"]["threshold"]["value"] == js["recommended"]["threshold"]
    assert saved["metrics"]["threshold"]["coverage"] == js["recommended"]["coverage"]

    # audit --features on derived date feature displays that feature instead of hiding it
    out_aud = run("audit", str(workspace / "hist.csv"), "--label", "decision", "--rationale", "rationale",
                  "--id", "report_id", "--features", "submitted.dow", "--top", "1").stdout
    assert "submitted.dow=" in out_aud
