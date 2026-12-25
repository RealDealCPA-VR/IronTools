"""Flagship cross-tool pipelines: verify-run, optimize-traces, and context-pack."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from . import __version__
from .formats import CaseResult, Finding, render_sarif, to_github_summary, to_junit_xml
from .registry import import_tool


class PipelineInputError(ValueError):
    """Raised when a pipeline receives invalid inputs (maps to CLI exit code 2)."""


# ---------------------------------------------------------------------------
# Pipeline 1: verify-run (flight-recorder + objective-verifier + exception-engine)
# ---------------------------------------------------------------------------

def verify_run(
    trace: str | Path,
    *,
    root: str | Path | None = None,
    spec: str | Path | None = None,
    objective: str | None = None,
    claim: str | None = None,
    out_dir: str | Path | None = None,
    fail_on_warnings: bool = False,
) -> dict[str, Any]:
    """Run flight-recorder validation, objective-verifier cross-check, and exception-engine analysis."""
    t0 = time.perf_counter()
    trace_path = Path(trace).expanduser()
    if not trace_path.exists() or not trace_path.is_file():
        raise PipelineInputError(f"trace file not found: {trace}")
    if root is not None:
        root_path = Path(root).expanduser()
        if not root_path.exists() or not root_path.is_dir():
            raise PipelineInputError(f"workspace root directory not found: {root}")
    else:
        root_path = None
    if spec is not None and objective is not None:
        raise PipelineInputError("specify either --spec or --objective, not both")
    if spec is not None:
        spec_path = Path(spec).expanduser()
        if not spec_path.exists() or not spec_path.is_file():
            raise PipelineInputError(f"objective spec file not found: {spec}")
    else:
        spec_path = None

    fr = import_tool("flight-recorder")
    ov = import_tool("objective-verifier")
    ee = import_tool("exception-engine")

    # 1. Flight Recorder: validate + load + stats
    validation = fr.validate_file(trace_path)
    validation_dict = validation.to_dict()
    run_obj = None
    run_stats_dict: dict[str, Any] | None = None
    load_error: str | None = None
    try:
        run_obj = fr.load_run(trace_path, tolerant=True)
        run_stats_dict = fr.run_stats(run_obj)
    except Exception as exc:  # noqa: BLE001
        load_error = f"{type(exc).__name__}: {exc}"

    # 2. Objective Verifier: cross-check claims & optional spec/objective
    obj_arg: Any = None
    if spec_path is not None:
        try:
            obj_arg = ov.load_objective(spec_path, root=root_path)
            obj_arg.vars.setdefault("trace", str(trace_path))
        except Exception as exc:  # noqa: BLE001
            raise PipelineInputError(f"invalid objective spec {spec}: {exc}") from exc
    elif objective is not None:
        obj_arg = objective

    crosscheck_dict: dict[str, Any]
    crosscheck_error: str | None = None
    crosscheck_obj = None
    try:
        crosscheck_obj = ov.cross_check(
            claim_text=claim,
            trace=trace_path,
            objective=obj_arg,
            root=root_path,
            allow_python=False,
        )
        crosscheck_dict = crosscheck_obj.to_dict()
    except Exception as exc:  # noqa: BLE001
        crosscheck_error = f"{type(exc).__name__}: {exc}"
        crosscheck_dict = {
            "status": "error",
            "discrepancy": True,
            "claim": {"status": "unknown", "text": "", "source": "trace", "evidence": []},
            "flags": [f"cross-check error: {crosscheck_error}"],
            "trace_warnings": [],
            "unparsed_claims": [],
            "verification": None,
            "claim_verification": None,
        }

    # 3. Exception Engine: parse IronTrace errors & cluster + runbooks
    error_events: list[Any] = []
    clusters_out: list[dict[str, Any]] = []
    try:
        error_events = ee.parse_file(trace_path, fmt="irontrace")
        if error_events:
            store = ee.Store(":memory:")
            try:
                store.add(error_events)
                for cluster in store.clusters():
                    c_dict = cluster.to_dict()
                    rb = ee.build_runbook(cluster)
                    c_dict["runbook"] = {
                        "id": rb.id,
                        "title": rb.title,
                        "summary": rb.summary,
                        "steps": [
                            {"kind": s.kind, "title": s.title, "command": s.command}
                            for s in rb.steps
                        ],
                    }
                    clusters_out.append(c_dict)
            finally:
                store.close()
    except Exception as exc:  # noqa: BLE001
        clusters_out = []
        error_events = []
        crosscheck_dict.setdefault("trace_warnings", []).append(
            f"exception-engine parse warning: {type(exc).__name__}: {exc}"
        )

    # 4. Collect normalized findings & JUnit cases
    trace_resolved = trace_path.resolve()
    if root_path is not None and trace_resolved.is_relative_to(root_path.resolve()):
        trace_uri = trace_resolved.relative_to(root_path.resolve()).as_posix()
    elif trace_path.is_absolute():
        trace_uri = trace_resolved.as_uri()
    else:
        trace_uri = trace_path.as_posix()
    findings: list[Finding] = []
    cases: list[CaseResult] = []

    # Flight recorder validation findings + case
    for issue in validation.issues:
        findings.append(
            Finding(
                rule_id=f"IRONTRACE_{issue.code.upper()}",
                rule_name=f"IronTrace {issue.code}",
                rule_description=f"IronTrace schema validation: {issue.code}",
                level=issue.level,
                message=issue.message,
                uri=trace_uri,
                line=issue.line,
                properties={"source": "flight-recorder", "code": issue.code},
            )
        )
    cases.append(
        CaseResult(
            name="irontrace.schema_validation",
            classname="irontools.flight_recorder",
            passed=validation.ok and load_error is None,
            message="" if validation.ok else f"{len(validation.errors)} schema error(s)",
            details="\n".join(str(i) for i in validation.errors) or (load_error or ""),
            status="passed" if (validation.ok and load_error is None) else "failed",
        )
    )

    # Objective verifier findings + cases
    objective_failed = False
    if crosscheck_obj is not None:
        for vr_label, vr in (
            ("objective", crosscheck_obj.verification),
            ("claim", crosscheck_obj.claim_verification),
        ):
            if vr is None:
                continue
            if vr_label == "objective" and vr.verdict in ("NOT_ACHIEVED", "PARTIAL"):
                objective_failed = True
            for chk in vr.checks:
                chk_passed = chk.status == "pass"
                chk_status = "passed" if chk_passed else ("skipped" if chk.status == "skip" else "failed")
                cases.append(
                    CaseResult(
                        name=f"{vr_label}.{chk.id}",
                        classname=f"irontools.objective_verifier.{chk.type}",
                        passed=chk_passed,
                        duration_s=chk.duration_ms / 1000.0,
                        message=chk.message,
                        details=f"expected={chk.expected!r} observed={chk.observed!r}",
                        status=chk_status,
                    )
                )
                if not chk_passed and chk.status != "skip":
                    findings.append(
                        Finding(
                            rule_id=f"VERIFY_{chk.type.upper()}",
                            rule_name=f"Objective check {chk.type}",
                            rule_description=chk.description or f"Verification check ({chk.type})",
                            level="error" if chk.status == "fail" else "warning",
                            message=chk.message or f"Check {chk.id} {chk.status}",
                            uri=trace_uri,
                            properties={
                                "source": "objective-verifier",
                                "check_id": chk.id,
                                "check_type": chk.type,
                                "status": chk.status,
                            },
                        )
                    )
        if crosscheck_obj.discrepancy:
            flag_msg = "; ".join(crosscheck_obj.flags) or crosscheck_obj.status
            findings.append(
                Finding(
                    rule_id="VERIFY_CLAIM_DISCREPANCY",
                    rule_name="Agent claim discrepancy",
                    rule_description="Agent claim contradicts independent evidence",
                    level="error",
                    message=flag_msg,
                    uri=trace_uri,
                    properties={"source": "objective-verifier", "status": crosscheck_obj.status},
                )
            )
            cases.append(
                CaseResult(
                    name="crosscheck.claim_consistency",
                    classname="irontools.objective_verifier",
                    passed=False,
                    message=flag_msg,
                    details=f"status={crosscheck_obj.status}",
                    status="failed",
                )
            )
        else:
            cases.append(
                CaseResult(
                    name="crosscheck.claim_consistency",
                    classname="irontools.objective_verifier",
                    passed=True,
                    message=f"status={crosscheck_obj.status}",
                    status="passed",
                )
            )
        for tw in crosscheck_obj.trace_warnings:
            findings.append(
                Finding(
                    rule_id="VERIFY_TRACE_WARNING",
                    rule_name="Trace consistency warning",
                    rule_description="Internal trace consistency warning",
                    level="warning",
                    message=tw,
                    uri=trace_uri,
                    properties={"source": "objective-verifier"},
                )
            )
    else:
        cases.append(
            CaseResult(
                name="crosscheck.execution",
                classname="irontools.objective_verifier",
                passed=False,
                message=crosscheck_error or "cross-check failed",
                status="error",
            )
        )
        findings.append(
            Finding(
                rule_id="VERIFY_CROSSCHECK_ERROR",
                rule_name="Cross-check error",
                rule_description="Could not cross-check trace",
                level="error",
                message=crosscheck_error or "cross-check failed",
                uri=trace_uri,
                properties={"source": "objective-verifier"},
            )
        )

    # Exception engine findings + cases
    run_status = run_obj.status if run_obj is not None else "unknown"
    unrecovered_error = any(
        "no successful tool call afterwards" in w for w in crosscheck_dict.get("trace_warnings", [])
    )
    run_failed = run_status in ("failure", "aborted")

    for cluster in clusters_out:
        level = "error" if (run_failed or unrecovered_error) else "warning"
        findings.append(
            Finding(
                rule_id=f"EXCEPTION_{cluster['exc_type'].upper()}",
                rule_name=f"Exception {cluster['exc_type']}",
                rule_description=f"Clustered operational failure ({cluster['exc_type']})",
                level=level,
                message=f"[{cluster['count']}x] {cluster['exc_type']}: {cluster['template']}",
                uri=trace_uri,
                properties={
                    "source": "exception-engine",
                    "fingerprint": cluster["fingerprint"],
                    "runbook_id": cluster["runbook"]["id"],
                },
            )
        )
    cases.append(
        CaseResult(
            name="exceptions.no_unhandled_failures",
            classname="irontools.exception_engine",
            passed=not (clusters_out and (run_failed or unrecovered_error)),
            message="" if not clusters_out else f"{len(error_events)} error event(s) in {len(clusters_out)} cluster(s)",
            details="\n".join(f"{c['exc_type']}: {c['template']} ({c['count']}x)" for c in clusters_out),
            status="passed" if not (clusters_out and (run_failed or unrecovered_error)) else "failed",
        )
    )

    # 5. Compute unified verdict & exit code
    discrepancy = bool(crosscheck_dict.get("discrepancy"))
    has_warnings = (
        len(validation.warnings) > 0
        or bool(crosscheck_dict.get("trace_warnings"))
        or any(f.normalized_level() == "warning" for f in findings)
    )
    passed = (
        validation.ok
        and load_error is None
        and crosscheck_error is None
        and not discrepancy
        and not objective_failed
        and not run_failed
        and not (clusters_out and unrecovered_error)
        and not (fail_on_warnings and has_warnings)
    )
    verdict = "PASS" if passed else "FAIL"
    exit_code = 0 if passed else 1
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    artifacts: dict[str, Any] = {}
    report: dict[str, Any] = {
        "pipeline": "verify-run",
        "version": __version__,
        "trace": str(trace_path),
        "root": str(root_path) if root_path is not None else None,
        "fail_on_warnings": fail_on_warnings,
        "verdict": verdict,
        "passed": passed,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "run": {
            "run_id": run_obj.run_id if run_obj is not None else None,
            "goal": run_obj.goal if run_obj is not None else None,
            "agent": run_obj.agent if run_obj is not None else None,
            "status": run_status,
            "events": len(run_obj.events) if run_obj is not None else validation.n_events,
            "stats": run_stats_dict,
            "load_error": load_error,
        },
        "validation": validation_dict,
        "crosscheck": crosscheck_dict,
        "exceptions": {
            "total_events": len(error_events),
            "clusters": clusters_out,
        },
        "findings": [
            {
                "rule_id": f.rule_id,
                "rule_name": f.rule_name,
                "rule_description": f.rule_description,
                "level": f.normalized_level(),
                "message": f.message,
                "uri": f.uri,
                "line": f.line,
                "properties": f.properties,
            }
            for f in findings
        ],
        "cases": [
            {
                "name": c.name,
                "classname": c.classname,
                "passed": c.passed,
                "status": c.status,
                "duration_s": c.duration_s,
                "message": c.message,
                "details": c.details,
            }
            for c in cases
        ],
        "artifacts": artifacts,
    }

    if out_dir is not None:
        out_path = Path(out_dir).expanduser().resolve()
        out_path.mkdir(parents=True, exist_ok=True)
        if run_obj is not None:
            html_file = out_path / "timeline.html"
            html_file.write_text(fr.render_html(run_obj), encoding="utf-8", newline="\n")
            artifacts["timeline_html"] = str(html_file)
        json_file = out_path / "verify-report.json"
        md_file = out_path / "verify-summary.md"
        artifacts["report_json"] = str(json_file)
        artifacts["summary_md"] = str(md_file)
        json_file.write_text(
            json.dumps(report, indent=2, default=str, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        md_file.write_text(format_verify_run(report, "md"), encoding="utf-8", newline="\n")

    return report


def format_verify_run(report: dict[str, Any], fmt: str = "text") -> str:
    """Format a ``verify_run`` report as text, json, md, sarif, junit, or github-summary."""
    fmt_norm = fmt.strip().lower()
    if fmt_norm == "json":
        return json.dumps(report, indent=2, default=str, ensure_ascii=False) + "\n"

    findings = [
        Finding(
            rule_id=str(f["rule_id"]),
            message=str(f["message"]),
            level=str(f.get("level", "error")),
            uri=f.get("uri"),
            line=f.get("line"),
            rule_name=f.get("rule_name"),
            rule_description=f.get("rule_description"),
            properties=dict(f.get("properties") or {}),
        )
        for f in report.get("findings", [])
    ]
    cases = [CaseResult(**c) for c in report.get("cases", [])]

    if fmt_norm == "sarif":
        return render_sarif(findings, tool_name="IronTools verify-run", tool_version=__version__)

    if fmt_norm == "junit":
        suite = f"irontools.verify-run.{report['run'].get('run_id') or 'trace'}"
        return to_junit_xml(suite, cases, duration_s=float(report.get("duration_ms", 0.0)) / 1000.0)

    val = report["validation"]
    cc = report["crosscheck"]
    exc = report["exceptions"]
    run = report["run"]

    if fmt_norm in ("github-summary", "md"):
        metrics = {
            "Trace": Path(report["trace"]).name,
            "Run ID": run.get("run_id") or "-",
            "Run Status": run.get("status") or "unknown",
            "IronTrace Valid": "yes" if val.get("ok") else f"no ({val.get('errors')} errors)",
            "Claim Cross-Check": cc.get("status", "unknown"),
            "Exceptions": f"{exc.get('total_events', 0)} events ({len(exc.get('clusters', []))} clusters)",
            "Duration": f"{report.get('duration_ms', 0.0):.1f} ms",
        }
        sections: list[tuple[str, str]] = []
        if cc.get("flags"):
            sections.append(("Discrepancies", "\n".join(f"- {fl}" for fl in cc["flags"])))
        if exc.get("clusters"):
            lines = []
            for c in exc["clusters"]:
                lines.append(
                    f"- **{c['exc_type']}** (`{c['fingerprint']}`, {c['count']}x): "
                    f"{c['template']} — runbook: *{c['runbook']['title']}*"
                )
            sections.append(("Exception Clusters", "\n".join(lines)))
        if report.get("artifacts"):
            sections.append(
                (
                    "Artifacts",
                    "\n".join(f"- `{k}`: `{v}`" for k, v in report["artifacts"].items()),
                )
            )
        return to_github_summary(
            f"IronTools Run Verification: {Path(report['trace']).name}",
            status=report["verdict"],
            metrics=metrics,
            findings=findings,
            sections=sections,
        )

    # Plain CP1252-safe text format
    lines = [
        f"[{report['verdict']}] verify-run: {report['trace']}",
        f"  run_id     : {run.get('run_id') or '-'} (status={run.get('status')}, events={run.get('events')})",
        f"  irontrace  : {'valid' if val.get('ok') else 'INVALID'} ({val.get('errors')} errors, {val.get('warnings')} warnings)",
        f"  crosscheck : {cc.get('status')} (discrepancy={cc.get('discrepancy')})",
        f"  exceptions : {exc.get('total_events')} error event(s) in {len(exc.get('clusters', []))} cluster(s)",
    ]
    if cc.get("flags"):
        lines.append("  flags:")
        for fl in cc["flags"]:
            lines.append(f"    - {fl}")
    if exc.get("clusters"):
        lines.append("  clusters:")
        for c in exc["clusters"]:
            lines.append(f"    - [{c['count']}x] {c['exc_type']}: {c['template']} (runbook: {c['runbook']['id']})")
    if report.get("artifacts"):
        lines.append("  artifacts:")
        for k, v in report["artifacts"].items():
            lines.append(f"    - {k}: {v}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Pipeline 2: optimize-traces (workflow-distiller + skill-compiler + optional decision-distiller)
# ---------------------------------------------------------------------------

def _collect_trace_files(traces_path: Path) -> list[Path]:
    if traces_path.is_file():
        return [traces_path]
    return sorted(p for p in traces_path.rglob("*.jsonl") if p.is_file())


def optimize_traces(
    traces_dir: str | Path,
    *,
    prices: str | Path | None = None,
    decisions: str | Path | None = None,
    label: str | None = None,
    out_dir: str | Path | None = None,
    min_examples: int = 2,
    threshold: float = 1.0,
) -> dict[str, Any]:
    """Run workflow-distiller + skill-compiler (+ optional decision-distiller) for a unified ROI report."""
    t0 = time.perf_counter()
    traces_path = Path(traces_dir).expanduser()
    if not traces_path.exists():
        raise PipelineInputError(f"traces path not found: {traces_dir}")
    trace_files = _collect_trace_files(traces_path)
    if not trace_files:
        raise PipelineInputError(f"no .jsonl trace files found under: {traces_dir}")

    prices_path: Path | None = None
    if prices is not None:
        prices_path = Path(prices).expanduser()
        if not prices_path.is_file():
            raise PipelineInputError(f"prices file not found: {prices}")

    decisions_path: Path | None = None
    if decisions is not None:
        decisions_path = Path(decisions).expanduser()
        if not decisions_path.is_file():
            raise PipelineInputError(f"decisions CSV file not found: {decisions}")
        if not label:
            raise PipelineInputError("--decisions requires --label <column>")
    elif label is not None:
        raise PipelineInputError("--label requires --decisions <csv>")

    wd = import_tool("workflow-distiller")
    sc = import_tool("skill-compiler")

    out_path: Path | None = None
    artifacts: dict[str, Any] = {}
    if out_dir is not None:
        out_path = Path(out_dir).expanduser().resolve()
        out_path.mkdir(parents=True, exist_ok=True)

    # 1. Workflow Distiller
    wd_settings = wd.Settings(threshold=threshold, min_examples=min_examples)
    if out_path is not None:
        plan, written = wd.distill(
            trace_files,
            out_path / "distilled",
            settings=wd_settings,
            prices_path=prices_path,
        )
        artifacts["distilled_files"] = [str(p) for p in written]
    else:
        plan = wd.analyze(trace_files, settings=wd_settings, prices_path=prices_path)

    totals = plan.totals().to_dict()
    before_calls = totals["before"]["calls"]
    saved_calls = totals["saved"]["calls"]
    call_reduction_pct = round((saved_calls / before_calls * 100.0), 1) if before_calls else 0.0
    before_tokens = totals["before"]["tokens_in"] + totals["before"]["tokens_out"]
    saved_tokens = totals["saved"]["tokens_in"] + totals["saved"]["tokens_out"]
    token_reduction_pct = round((saved_tokens / before_tokens * 100.0), 1) if before_tokens else 0.0

    workflow_summary: dict[str, Any] = {
        "call_sites": len(plan.sites),
        "replaceable_sites": len(plan.replaced),
        "kept_sites": len(plan.kept),
        "before_calls": before_calls,
        "saved_calls": saved_calls,
        "call_reduction_pct": call_reduction_pct,
        "before_tokens": before_tokens,
        "saved_tokens": saved_tokens,
        "token_reduction_pct": token_reduction_pct,
        "saved_cost_usd": totals["saved"]["cost_usd"],
        "before_cost_usd": totals["before"]["cost_usd"],
        "saved_per_1k_calls_usd": totals["saved_per_1k_calls_usd"],
        "saved_latency_ms": totals["saved"]["latency_ms"],
        "totals": totals,
        "sites": [
            {
                "id": s.id,
                "name": s.name,
                "model": s.model,
                "decision": s.decision,
                "n_examples": s.n_examples,
                "reason": s.reason,
                "synthesizer": (s.best or {}).get("synthesizer") if s.best else None,
            }
            for s in plan.sites
        ],
    }

    # 2. Skill Compiler
    skill_summary: dict[str, Any]
    try:
        compile_res = sc.compile_traces(trace_files)
        compiled = compile_res.program is not None
        skill_dir_str: str | None = None
        if compiled and out_path is not None:
            written_dir = compile_res.write(out_path / "skill")
            skill_dir_str = str(written_dir)
            artifacts["skill_dir"] = skill_dir_str
        skill_summary = {
            "compiled": compiled,
            "name": compile_res.program.name if compile_res.program else None,
            "accepted_traces": len(compile_res.accepted),
            "rejected_traces": len(compile_res.rejected),
            "parameters": [p.name for p in compile_res.program.parameters] if compile_res.program else [],
            "steps": len(compile_res.program.steps) if compile_res.program else 0,
            "quality": compile_res.quality,
            "reasons": list(compile_res.reasons),
            "output_dir": skill_dir_str,
        }
    except Exception as exc:  # noqa: BLE001
        skill_summary = {
            "compiled": False,
            "name": None,
            "accepted_traces": 0,
            "rejected_traces": len(trace_files),
            "parameters": [],
            "steps": 0,
            "quality": {},
            "reasons": [f"{type(exc).__name__}: {exc}"],
            "output_dir": None,
        }

    # 3. Optional Decision Distiller
    decision_summary: dict[str, Any] | None = None
    if decisions_path is not None and label is not None:
        dd = import_tool("decision-distiller")
        try:
            ds = dd.load_dataset(decisions_path, label=label)
            model = dd.DecisionModel.train(ds, seed=0)
            m_dict = model.to_dict()
            metrics = m_dict.get("metrics", {})
            thresh_info = metrics.get("threshold", {})
            rules = dd.extract_rules(model)
            if out_path is not None:
                model_json = out_path / "decision_model.json"
                model.save(model_json)
                policy_py = out_path / "decision_policy.py"
                policy_py.write_text(dd.to_python(model), encoding="utf-8", newline="\n")
                artifacts["decision_model_json"] = str(model_json)
                artifacts["decision_policy_py"] = str(policy_py)
            decision_summary = {
                "dataset": str(decisions_path),
                "label": label,
                "rows": metrics.get("rows", 0),
                "classes": list(model.classes),
                "cv_accuracy": (metrics.get("cv") or {}).get("accuracy"),
                "threshold": model.threshold,
                "coverage": thresh_info.get("coverage"),
                "automated_accuracy": thresh_info.get("automated_accuracy"),
                "rules_count": len(rules),
            }
        except Exception as exc:  # noqa: BLE001
            raise PipelineInputError(f"decision-distiller failed on {decisions}: {exc}") from exc

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    report: dict[str, Any] = {
        "pipeline": "optimize-traces",
        "version": __version__,
        "traces_dir": str(traces_path),
        "trace_count": len(trace_files),
        "duration_ms": duration_ms,
        "workflow_distiller": workflow_summary,
        "skill_compiler": skill_summary,
        "decision_distiller": decision_summary,
        "artifacts": artifacts,
    }

    if out_path is not None:
        roi_json = out_path / "roi-report.json"
        roi_md = out_path / "roi-report.md"
        artifacts["roi_json"] = str(roi_json)
        artifacts["roi_md"] = str(roi_md)
        roi_json.write_text(
            json.dumps(report, indent=2, default=str, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        roi_md.write_text(format_optimize_traces(report, "md"), encoding="utf-8", newline="\n")

    return report


def format_optimize_traces(report: dict[str, Any], fmt: str = "text") -> str:
    """Format an ``optimize_traces`` ROI report as text, json, or md."""
    fmt_norm = fmt.strip().lower()
    if fmt_norm == "json":
        return json.dumps(report, indent=2, default=str, ensure_ascii=False) + "\n"

    wd = report["workflow_distiller"]
    sc = report["skill_compiler"]
    dd = report.get("decision_distiller")

    if fmt_norm == "md":
        lines = [
            "# IronTools Trace Optimization ROI Report",
            "",
            f"- **Traces analyzed:** `{report['trace_count']}` (`{report['traces_dir']}`)",
            f"- **Duration:** `{report['duration_ms']:.1f} ms`",
            "",
            "## Workflow Distiller (LLM -> Deterministic Code)",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Call sites replaceable | `{wd['replaceable_sites']} / {wd['call_sites']}` |",
            f"| LLM calls eliminated | `{wd['saved_calls']} / {wd['before_calls']}` (`{wd['call_reduction_pct']}%`) |",
            f"| Tokens saved | `{wd['saved_tokens']:,} / {wd['before_tokens']:,}` (`{wd['token_reduction_pct']}%`) |",
            f"| Cost saved | `${wd['saved_cost_usd']:.6f}` (`${wd['saved_per_1k_calls_usd']:.4f}` / 1k calls) |",
            f"| Latency saved | `{wd['saved_latency_ms']:.1f} ms` |",
            "",
            "## Skill Compiler",
            "",
        ]
        if sc["compiled"]:
            grade = (sc.get("quality") or {}).get("grade", "-")
            score = (sc.get("quality") or {}).get("score", 0.0)
            lines.append(
                f"- **Compiled skill:** `{sc['name']}` (grade `{grade}`, score `{score:.3f}`, "
                f"{sc['steps']} steps, params `{sc['parameters']}`, "
                f"{sc['accepted_traces']} accepted / {sc['rejected_traces']} rejected)"
            )
        else:
            lines.append(f"- **Skill not compiled:** {'; '.join(sc.get('reasons') or ['no aligned traces'])}")
        if dd is not None:
            lines.extend(
                [
                    "",
                    "## Decision Distiller",
                    "",
                    f"- **Dataset:** `{dd['dataset']}` ({dd['rows']} rows, label `{dd['label']}`)",
                    f"- **CV Accuracy:** `{(dd['cv_accuracy'] or 0.0) * 100:.1f}%` | "
                    f"**Coverage:** `{(dd['coverage'] or 0.0) * 100:.1f}%` at threshold `{dd['threshold']:.3f}` | "
                    f"**Rules:** `{dd['rules_count']}`",
                ]
            )
        return "\n".join(lines) + "\n"

    lines = [
        f"IronTools optimize-traces ({report['trace_count']} trace(s))",
        "  [workflow-distiller]",
        f"    call sites   : {wd['replaceable_sites']}/{wd['call_sites']} replaceable ({wd['kept_sites']} kept)",
        f"    calls saved  : {wd['saved_calls']}/{wd['before_calls']} ({wd['call_reduction_pct']}%)",
        f"    tokens saved : {wd['saved_tokens']:,}/{wd['before_tokens']:,} ({wd['token_reduction_pct']}%)",
        f"    cost saved   : ${wd['saved_cost_usd']:.6f} (${wd['saved_per_1k_calls_usd']:.4f} per 1k calls)",
        f"    latency saved: {wd['saved_latency_ms']:.1f} ms",
        "  [skill-compiler]",
    ]
    if sc["compiled"]:
        grade = (sc.get("quality") or {}).get("grade", "-")
        score = (sc.get("quality") or {}).get("score", 0.0)
        lines.append(
            f"    compiled     : {sc['name']} (grade={grade}, score={score:.3f}, "
            f"steps={sc['steps']}, params={sc['parameters']})"
        )
        lines.append(f"    traces       : {sc['accepted_traces']} accepted, {sc['rejected_traces']} rejected")
    else:
        lines.append(f"    compiled     : no ({'; '.join(sc.get('reasons') or ['not aligned'])})")
    if dd is not None:
        lines.extend(
            [
                "  [decision-distiller]",
                f"    dataset      : {dd['dataset']} ({dd['rows']} rows, label={dd['label']})",
                f"    automation   : {(dd['coverage'] or 0.0) * 100:.1f}% coverage at {(dd['automated_accuracy'] or 0.0) * 100:.1f}% accuracy (threshold={dd['threshold']:.3f}, rules={dd['rules_count']})",
            ]
        )
    if report.get("artifacts"):
        lines.append(f"  artifacts      : {out_summary(report['artifacts'])}")
    return "\n".join(lines) + "\n"


def out_summary(artifacts: dict[str, Any]) -> str:
    parts: list[str] = []
    for k, v in artifacts.items():
        if isinstance(v, list):
            parts.append(f"{k}=[{len(v)} files]")
        else:
            parts.append(f"{k}={v}")
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Pipeline 3: context-pack (code-indexer -> context-optimizer)
# ---------------------------------------------------------------------------

def _lang_for_path(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".py": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".go": "go",
        ".rs": "rust",
        ".java": "java",
        ".cs": "csharp",
        ".md": "markdown",
        ".json": "json",
        ".toml": "toml",
    }.get(ext, "")


def context_pack(
    repo_dir: str | Path,
    *,
    query: str,
    symbol: str | None = None,
    budget: int = 4000,
    limit: int = 12,
    strategy: str = "optimizer",
) -> dict[str, Any]:
    """Index a repo with code-indexer, expand symbol graph neighborhood, and pack via context-optimizer."""
    t0 = time.perf_counter()
    repo_path = Path(repo_dir).expanduser().resolve()
    if not repo_path.exists() or not repo_path.is_dir():
        raise PipelineInputError(f"repository directory not found: {repo_dir}")
    if not query or not query.strip():
        raise PipelineInputError("--query must be non-empty")
    if budget <= 0:
        raise PipelineInputError(f"--budget must be positive (got {budget})")

    ci = import_tool("code-indexer")
    co = import_tool("context-optimizer")

    idx = ci.CodeIndex(":memory:")
    try:
        stats = idx.index([repo_path])
        searcher = ci.Searcher(idx)
        graph = ci.Graph(idx)

        hits = searcher.search(query, limit=max(limit, 1))
        seed_ids: list[int] = [h.symbol_id for h in hits[:5]]
        matched_symbols: list[dict[str, Any]] = []

        if symbol:
            found_syms = graph.find(symbol)
            for s in found_syms:
                if s.id not in seed_ids:
                    seed_ids.insert(0, s.id)
                matched_symbols.append(s.to_dict())

        callers = graph.callers(seed_ids, depth=1) if seed_ids else []
        callees = graph.callees(seed_ids, depth=1) if seed_ids else []
        impact = graph.impact(sym_ids=seed_ids, depth=2) if seed_ids else {
            "symbols": [],
            "modules": [],
            "dependents": [],
            "tests": [],
        }

        # Collect ranked candidate relative file paths from hits + explicit symbol + graph neighborhood
        ranked_rel_paths: list[str] = []
        seen_paths: set[str] = set()

        def _add_rel(rel: str | None) -> None:
            if not rel:
                return
            norm = rel.replace("\\", "/")
            if norm not in seen_paths:
                seen_paths.add(norm)
                ranked_rel_paths.append(norm)

        for sym_d in matched_symbols:
            _add_rel(sym_d.get("path"))
        for h in hits:
            _add_rel(h.path)
        for edge in callers + callees:
            _add_rel(edge.get("path"))
        for imp_sym in impact.get("symbols", []):
            _add_rel(imp_sym.get("path"))
        for dep in impact.get("dependents", []):
            _add_rel(dep.get("path"))
    finally:
        idx.close()

    # Build context-optimizer Sources from discovered files (or fallback to all repo files)
    sources: list[Any] = []
    source_paths: list[str] = []
    for order, rel in enumerate(ranked_rel_paths):
        fpath = repo_path / rel
        if fpath.is_file():
            try:
                text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            lang = _lang_for_path(fpath)
            kind = (
                "code"
                if lang in ("python", "javascript", "typescript", "go", "rust", "java", "csharp")
                else ("markdown" if lang == "markdown" else "text")
            )
            sources.append(co.Source(path=rel, kind=kind, text=text, lang=lang, order=order))
            source_paths.append(rel)

    if not sources:
        sources = co.load_sources([repo_path], base=repo_path)
        source_paths = [s.path for s in sources]

    # Augment task with symbol/hit identifiers so CELF prioritizes the graph neighborhood
    extra_terms: list[str] = []
    if symbol:
        extra_terms.append(symbol)
    for h in hits[:5]:
        if h.name not in extra_terms:
            extra_terms.append(h.name)
    opt_task = query if not extra_terms else f"{query} {' '.join(extra_terms)}"

    optimizer = co.ContextOptimizer()
    if sources:
        selection = optimizer.optimize(opt_task, sources, budget=budget, mode="budget", strategy=strategy)
        packed_md = optimizer.pack(selection, header=True)
        tokens_used = selection.tokens_used
        total_tokens = selection.total_tokens
        selected_chunks = [
            {
                "id": ch.id,
                "source": ch.source,
                "symbol": ch.symbol,
                "start_line": ch.start_line,
                "end_line": ch.end_line,
                "level": selection.levels.get(ch.id, 0),
            }
            for ch in selection.chunks
        ]
        used_strategy = selection.strategy
    else:
        packed_md = ""
        tokens_used = 0
        total_tokens = 0
        selected_chunks = []
        used_strategy = strategy

    savings_pct = round((1.0 - (tokens_used / total_tokens)) * 100.0, 1) if total_tokens > 0 else 0.0
    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "pipeline": "context-pack",
        "version": __version__,
        "repo": str(repo_path),
        "query": query,
        "symbol": symbol,
        "budget": budget,
        "strategy": used_strategy,
        "duration_ms": duration_ms,
        "index": {
            "files_indexed": stats.added + stats.updated + stats.unchanged,
            "symbols_indexed": stats.symbols,
            "hits": [h.to_dict() for h in hits],
            "matched_symbols": matched_symbols,
            "callers_count": len(callers),
            "callees_count": len(callees),
            "impacted_modules": impact.get("modules", []),
            "candidate_files": source_paths,
        },
        "context": {
            "tokens_used": tokens_used,
            "total_tokens": total_tokens,
            "budget": budget,
            "savings_pct": savings_pct,
            "chunks_selected": len(selected_chunks),
            "chunks": selected_chunks,
            "packed": packed_md,
        },
    }


def format_context_pack(report: dict[str, Any], fmt: str = "text") -> str:
    """Format a ``context_pack`` result as text, json, or md."""
    fmt_norm = fmt.strip().lower()
    if fmt_norm == "json":
        return json.dumps(report, indent=2, default=str, ensure_ascii=False) + "\n"

    ctx = report["context"]
    ix = report["index"]
    if fmt_norm == "md":
        header = (
            f"<!-- irontools context-pack | query={report['query']!r} | "
            f"tokens={ctx['tokens_used']}/{ctx['budget']} (saved {ctx['savings_pct']}%) -->\n\n"
        )
        return header + (ctx["packed"].rstrip() + "\n" if ctx["packed"] else "(no context selected)\n")

    lines = [
        f"IronTools context-pack: {report['repo']}",
        f"  query          : {report['query']}" + (f" (symbol={report['symbol']})" if report.get("symbol") else ""),
        f"  indexed        : {ix['files_indexed']} file(s), {ix['symbols_indexed']} symbol(s), {len(ix['hits'])} hit(s)",
        f"  graph          : {ix['callers_count']} caller(s), {ix['callees_count']} callee(s), {len(ix['impacted_modules'])} impacted module(s)",
        f"  packed context : {ctx['chunks_selected']} chunk(s), {ctx['tokens_used']}/{ctx['budget']} tokens (full={ctx['total_tokens']}, saved {ctx['savings_pct']}%)",
    ]
    if ctx["chunks"]:
        lines.append("  selected chunks:")
        for ch in ctx["chunks"]:
            sym = f" ({ch['symbol']})" if ch.get("symbol") else ""
            lines.append(f"    - {ch['source']}:{ch['start_line']}-{ch['end_line']}{sym} [level={ch['level']}]")
    return "\n".join(lines) + "\n"
