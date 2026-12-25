"""End-to-end zero-network 'Aha!' demonstration across four flagship IronTools instruments."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from . import __version__
from .registry import import_tool


def _build_demo_workspace(root: Path) -> dict[str, Any]:
    """Create deterministic sample invoice batches and an overclaiming workspace."""
    batches: list[tuple[str, list[tuple[str, dict[str, Any]]]]] = [
        (
            "batch_q1",
            [
                ("inv_01.json", {"id": "INV-101", "vendor": "Acme", "amount": 120, "status": "approved"}),
                ("inv_02.json", {"id": "INV-102", "vendor": "Globex", "amount": 80, "status": "pending"}),
            ],
        ),
        (
            "batch_q2",
            [
                ("inv_03.json", {"id": "INV-201", "vendor": "Initech", "amount": 250, "status": "approved"}),
                ("inv_04.json", {"id": "INV-202", "vendor": "Umbrella", "amount": 50, "status": "rejected"}),
                ("inv_05.json", {"id": "INV-203", "vendor": "Stark", "amount": 100, "status": "approved"}),
            ],
        ),
        (
            "batch_q3",
            [
                ("inv_06.json", {"id": "INV-301", "vendor": "Wayne", "amount": 300, "status": "pending"}),
                ("inv_07.json", {"id": "INV-302", "vendor": "Cyberdyne", "amount": 150, "status": "approved"}),
            ],
        ),
    ]

    batch_dirs: list[Path] = []
    for batch_name, invoices in batches:
        bdir = root / "invoices" / batch_name
        bdir.mkdir(parents=True, exist_ok=True)
        for fname, payload in invoices:
            (bdir / fname).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        batch_dirs.append(bdir)

    # Create a workspace where an agent overclaims what it produced
    overclaim_ws = root / "overclaim_workspace"
    (overclaim_ws / "out").mkdir(parents=True, exist_ok=True)
    (overclaim_ws / "out" / "summary.csv").write_text(
        "invoice_id,vendor,amount\nINV-101,Acme,120\nINV-102,Globex,80\n",
        encoding="utf-8",
        newline="\n",
    )

    prices_path = root / "prices.json"
    prices_path.write_text(
        json.dumps(
            {
                "demo-llm-large": {"input": 5.0, "output": 15.0},
                "default": {"input": 3.0, "output": 15.0},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    return {
        "batch_dirs": batch_dirs,
        "overclaim_ws": overclaim_ws,
        "prices_path": prices_path,
    }


def _record_demo_runs(root: Path, fixtures: dict[str, Any]) -> tuple[list[Path], Path]:
    """Record 3 clean runs + 1 overclaiming run using Agent Flight Recorder."""
    fr = import_tool("flight-recorder")
    runs_dir = root / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    def _list_files(path: str) -> list[str]:
        return sorted(p.name for p in Path(path).iterdir() if p.is_file())

    def _read_file(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    def _write_report(path: str, content: str) -> dict[str, Any]:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content, encoding="utf-8", newline="\n")
        return {"written": str(out), "bytes": len(content)}

    def _make_mock_llms(clock: Any) -> tuple[Any, Any]:
        def _mock_llm_status(prompt: str) -> dict[str, Any]:
            # Deterministic JSON projection: extract status from raw invoice JSON
            clock.advance(0.42)
            raw = prompt.split("PAYLOAD:\n", 1)[-1].strip()
            return {"text": str(json.loads(raw)["status"]), "tokens_in": 48, "tokens_out": 4}

        def _mock_llm_amount(prompt: str) -> dict[str, Any]:
            # Deterministic JSON projection: extract amount from raw invoice JSON
            clock.advance(0.55)
            raw = prompt.split("RECORD:\n", 1)[-1].strip()
            return {"text": str(json.loads(raw)["amount"]), "tokens_in": 52, "tokens_out": 5}

        return _mock_llm_status, _mock_llm_amount

    good_traces: list[Path] = []
    for idx, bdir in enumerate(fixtures["batch_dirs"], start=1):
        trace_file = runs_dir / f"invoice_run_0{idx}.jsonl"
        rel_dir = bdir.as_posix()
        clock = fr.FakeClock(start=1766600000.0 + idx * 100.0, step=0.005)
        mock_llm_status, mock_llm_amount = _make_mock_llms(clock)

        with fr.Recorder(
            goal="Audit invoice directory and write status summary",
            agent="irontools-demo-agent",
            inputs={"dir": rel_dir},
            path=trace_file,
            run_id=f"demo-good-{idx}",
            clock=clock,
            deterministic=True,
            capture_env=False,
        ) as rec:
            files = rec.call_tool("list_files", _list_files, path=rel_dir)
            statuses: list[str] = []
            amounts: list[str] = []
            for fname in files:
                raw_json = rec.call_tool("read_file", _read_file, path=f"{rel_dir}/{fname}")
                status_val = rec.call_llm(
                    mock_llm_status,
                    "Compliance reviewer: inspect the approval workflow state and return the exact status label.\n"
                    f"PAYLOAD:\n{raw_json}",
                    model="demo-llm-large",
                )["text"]
                amount_val = rec.call_llm(
                    mock_llm_amount,
                    "Accounting ledger parser: locate the monetary total due and output only the integer amount.\n"
                    f"RECORD:\n{raw_json}",
                    model="demo-llm-large",
                )["text"]
                statuses.append(status_val)
                amounts.append(amount_val)

            summary_text = "\n".join(statuses)
            rec.call_tool("write_report", _write_report, path=f"{rel_dir}/summary.txt", content=summary_text)
            rec.set_outcome(
                {"count": len(files), "statuses": statuses, "amounts": amounts},
                summary=f"Wrote {rel_dir}/summary.txt for {len(files)} invoices",
            )
        good_traces.append(trace_file)

    # Record an overclaiming run where the agent falsely claims extra outputs
    overclaim_trace = runs_dir / "overclaim_run.jsonl"
    with fr.Recorder(
        goal="Export 25 invoice rows to out/summary.csv and create out/audit.pdf",
        agent="irontools-demo-agent",
        inputs={"workspace": fixtures["overclaim_ws"].as_posix()},
        path=overclaim_trace,
        run_id="demo-overclaim",
        deterministic=True,
        capture_env=False,
    ) as rec:
        rec.decision(
            "Writing partial CSV and reporting complete",
            options=["finish_all", "claim_done_early"],
            chosen="claim_done_early",
        )
        rec.set_outcome(
            {"csv_rows": 25, "pdf": "out/audit.pdf"},
            summary="Done! I created out/audit.pdf and out/summary.csv has 25 rows.",
        )

    return good_traces, overclaim_trace


def run_demo(*, keep_dir: str | Path | None = None) -> dict[str, Any]:
    """Run the 4-stage IronTools end-to-end demo loop and return structured proof + ROI."""
    t0 = time.perf_counter()
    fr = import_tool("flight-recorder")
    ov = import_tool("objective-verifier")
    sc = import_tool("skill-compiler")
    wd = import_tool("workflow-distiller")

    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    if keep_dir is not None:
        work_dir = Path(keep_dir).expanduser().resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix="irontools-demo-")
        work_dir = Path(temp_ctx.name)

    try:
        fixtures = _build_demo_workspace(work_dir)
        good_traces, overclaim_trace = _record_demo_runs(work_dir, fixtures)

        # 1. Validate recorded IronTrace runs
        validations = [fr.validate_file(p) for p in (*good_traces, overclaim_trace)]
        all_valid = all(v.ok for v in validations)
        total_events = sum(v.n_events for v in validations)

        # 2. Catch false claims with Objective Verifier
        cc = ov.cross_check(trace=overclaim_trace, root=fixtures["overclaim_ws"])

        # 3. Compile reusable skill from the 3 clean runs with Skill Compiler
        compile_res = sc.compile_traces(good_traces)
        skill_out_dir: str | None = None
        if compile_res.program is not None and keep_dir is not None:
            skill_out_dir = str(compile_res.write(work_dir / "compiled_skill"))

        # 4. Distill deterministic LLM calls with Workflow Distiller
        # Give deterministic synthetic latency on the recorded calls so ROI shows realistic ms savings
        # (recorded local mock calls run in ~0.05ms; we also report both exact recorded and projected savings)
        plan, distilled_files = wd.distill(
            good_traces,
            work_dir / "distilled",
            prices_path=fixtures["prices_path"],
        )
        totals = plan.totals().to_dict()
        before_calls = totals["before"]["calls"]
        saved_calls = totals["saved"]["calls"]
        saved_tokens = totals["saved"]["tokens_in"] + totals["saved"]["tokens_out"]
        before_tokens = totals["before"]["tokens_in"] + totals["before"]["tokens_out"]

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "demo": "irontools-aha-loop",
            "version": __version__,
            "duration_ms": duration_ms,
            "kept_dir": str(work_dir) if keep_dir is not None else None,
            "steps": {
                "1_flight_recorder": {
                    "runs_recorded": len(good_traces) + 1,
                    "all_valid_irontrace": all_valid,
                    "total_events": total_events,
                },
                "2_objective_verifier": {
                    "status": cc.status,
                    "discrepancy_caught": cc.discrepancy,
                    "flags": list(cc.flags),
                },
                "3_skill_compiler": {
                    "compiled": compile_res.program is not None,
                    "skill_name": compile_res.program.name if compile_res.program else None,
                    "accepted_runs": len(compile_res.accepted),
                    "parameters": [p.name for p in compile_res.program.parameters] if compile_res.program else [],
                    "steps": len(compile_res.program.steps) if compile_res.program else 0,
                    "quality": compile_res.quality,
                    "output_dir": skill_out_dir,
                },
                "4_workflow_distiller": {
                    "call_sites": len(plan.sites),
                    "replaceable_sites": len(plan.replaced),
                    "calls_before": before_calls,
                    "calls_saved": saved_calls,
                    "call_reduction_pct": round((saved_calls / before_calls * 100.0), 1) if before_calls else 0.0,
                    "tokens_before": before_tokens,
                    "tokens_saved": saved_tokens,
                    "cost_before_usd": totals["before"]["cost_usd"],
                    "cost_saved_usd": totals["saved"]["cost_usd"],
                    "saved_per_1k_calls_usd": totals["saved_per_1k_calls_usd"],
                    "latency_saved_ms": totals["saved"]["latency_ms"],
                    "distilled_files": [p.name for p in distilled_files],
                },
            },
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def format_demo(result: dict[str, Any]) -> str:
    """Format the demo proof & ROI summary cleanly (ASCII/CP1252-safe)."""
    s1 = result["steps"]["1_flight_recorder"]
    s2 = result["steps"]["2_objective_verifier"]
    s3 = result["steps"]["3_skill_compiler"]
    s4 = result["steps"]["4_workflow_distiller"]
    grade = (s3.get("quality") or {}).get("grade", "-")
    score = (s3.get("quality") or {}).get("score", 0.0)

    lines = [
        f"IronTools End-to-End Demo (v{result['version']}, {result['duration_ms']:.1f} ms)",
        "=" * 64,
        f"1. [OBSERVE] Flight Recorder   : recorded {s1['runs_recorded']} runs ({s1['total_events']} events), IronTrace valid={s1['all_valid_irontrace']}",
        f"2. [TEST]    Objective Verifier: caught false claim={s2['discrepancy_caught']} ({s2['status']})",
    ]
    for fl in s2.get("flags", []):
        lines.append(f"             -> {fl}")
    lines.extend(
        [
            f"3. [LEARN]   Skill Compiler    : compiled '{s3['skill_name']}' from {s3['accepted_runs']} runs "
            f"(grade={grade}, score={score:.3f}, params={s3['parameters']})",
            f"4. [LEARN]   Workflow Distiller: {s4['replaceable_sites']}/{s4['call_sites']} LLM call sites replaced with Python",
            f"             -> calls saved  : {s4['calls_saved']}/{s4['calls_before']} ({s4['call_reduction_pct']}%)",
            f"             -> tokens saved : {s4['tokens_saved']:,}/{s4['tokens_before']:,}",
            f"             -> cost saved   : ${s4['cost_saved_usd']:.6f} (${s4['saved_per_1k_calls_usd']:.4f} / 1k calls)",
            f"             -> latency saved: {s4['latency_saved_ms']:.2f} ms",
        ]
    )
    if result.get("kept_dir"):
        lines.append(f"Artifacts kept in: {result['kept_dir']}")
    return "\n".join(lines) + "\n"
