"""Reproducible, deterministic, stdlib-only offline scale benchmarks for IronTools.

Measures real end-to-end throughput across four representative subsystems:
  1. code-indexer        — multi-file repository indexing (files/sec) & hybrid search latency (ms)
  2. flight-recorder     — IronTrace generation, validation, and loading (events/sec)
  3. context-optimizer   — CELF budget packing latency (ms) & input throughput (tokens/sec)
  4. workflow-distiller  — trace analysis, template induction & synthesizer latency (ms)

Usage:
  python benchmarks/run_benchmarks.py [--scale small|medium] [--json] [--markdown] [--out PATH]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BENCHMARK_VERSION = 1

SCALES: dict[str, dict[str, int]] = {
    "small": {
        "code_py_files": 28,
        "code_ts_files": 12,
        "code_queries": 12,
        "trace_steps": 125,  # 502 events
        "context_files": 28,
        "context_runs": 4,
        "context_budget": 1200,
        "distill_runs": 12,
    },
    "medium": {
        "code_py_files": 110,
        "code_ts_files": 40,
        "code_queries": 25,
        "trace_steps": 625,  # 2,502 events
        "context_files": 90,
        "context_runs": 6,
        "context_budget": 2400,
        "distill_runs": 36,
    },
}


def _ensure_tool_paths() -> None:
    for tool in ("code-indexer", "flight-recorder", "context-optimizer", "workflow-distiller"):
        src = str((ROOT / "tools" / tool / "src").resolve())
        if Path(src).is_dir() and src not in sys.path:
            sys.path.insert(0, src)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


# ---------------------------------------------------------------------------
# 1. code-indexer benchmark
# ---------------------------------------------------------------------------
def _generate_synthetic_repo(repo_dir: Path, n_py: int, n_ts: int) -> None:
    pkg = repo_dir / "ledger"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text('"""Synthetic ledger service."""\n', encoding="utf-8", newline="\n")
    (pkg / "common.py").write_text(
        '"""Shared ledger helpers."""\n'
        "from __future__ import annotations\n\n"
        "def normalize_currency(code: str) -> str:\n"
        '    """Normalize an ISO currency code."""\n'
        "    return code.strip().upper()\n\n"
        "def round_money(amount: float) -> float:\n"
        '    """Round monetary amount to cents."""\n'
        "    return round(float(amount), 2)\n",
        encoding="utf-8",
        newline="\n",
    )
    domains = ("invoice", "payment", "reconcile", "payroll", "tax", "vendor", "audit")
    for i in range(max(0, n_py - 2)):
        dom = domains[i % len(domains)]
        prev_mod = f"mod_{i - 1:03d}" if i > 0 else "common"
        prev_call = f"process_{domains[(i - 1) % len(domains)]}_{i - 1:03d}(amount)" if i > 0 else "round_money(amount)"
        import_line = (
            f"from .mod_{i - 1:03d} import process_{domains[(i - 1) % len(domains)]}_{i - 1:03d}\n"
            if i > 0
            else "from .common import normalize_currency, round_money\n"
        )
        content = (
            f'"""Module {i:03d} handling {dom} workflows."""\n'
            "from __future__ import annotations\n\n"
            f"{import_line}\n"
            f"class {dom.title()}Service{i:03d}:\n"
            f'    """Service handling {dom} validation and settlement."""\n\n'
            "    def __init__(self, currency: str = 'USD') -> None:\n"
            "        self.currency = currency\n\n"
            "    def compute_total(self, amount: float, rate: float = 0.08) -> float:\n"
            f'        """Compute taxed total for {dom} record {i}."""\n'
            f"        base = {prev_call}\n"
            "        return round(base * (1.0 + rate), 2)\n\n"
            "    def verify_balance(self, debit: float, credit: float) -> bool:\n"
            f'        """Verify debit matches credit in {prev_mod} pipeline."""\n'
            "        return abs(debit - credit) < 0.01\n\n"
            f"def process_{dom}_{i:03d}(amount: float) -> float:\n"
            f'    """Process a single {dom} ledger entry."""\n'
            f"    svc = {dom.title()}Service{i:03d}()\n"
            "    return svc.compute_total(amount)\n"
        )
        (pkg / f"mod_{i:03d}.py").write_text(content, encoding="utf-8", newline="\n")

    web = repo_dir / "web"
    web.mkdir(parents=True, exist_ok=True)
    for i in range(n_ts):
        dom = domains[i % len(domains)]
        imp = f"import {{ format{domains[(i - 1) % len(domains)].title()}{i - 1:03d} }} from './view_{i - 1:03d}';\n" if i > 0 else ""
        body_call = f"format{domains[(i - 1) % len(domains)].title()}{i - 1:03d}(amount)" if i > 0 else "amount.toFixed(2)"
        ts_src = (
            f"{imp}"
            f"export interface {dom.title()}Row{i:03d} {{\n"
            "  id: string;\n"
            "  amount: number;\n"
            "  currency: string;\n"
            "}\n\n"
            f"export function format{dom.title()}{i:03d}(amount: number): string {{\n"
            f"  const label = {body_call};\n"
            f"  return `{dom}-{i:03d}: ${{label}}`;\n"
            "}\n"
        )
        (web / f"view_{i:03d}.ts").write_text(ts_src, encoding="utf-8", newline="\n")
    fixed_ts = 1766600000.0
    for f in sorted(repo_dir.rglob("*")):
        if f.is_file():
            os.utime(f, (fixed_ts, fixed_ts))


def bench_code_indexer(cfg: dict[str, int]) -> dict[str, Any]:
    from code_indexer import CodeIndex, Searcher

    queries = [
        "compute total invoice",
        "verify balance debit credit",
        "normalize currency iso",
        "process payment ledger",
        "reconcile settlement",
        "format invoice row",
        "payroll validation",
        "tax rate calculation",
        "vendor audit pipeline",
        "round money cents",
        "format payment view",
        "service verify balance",
    ]
    with tempfile.TemporaryDirectory(prefix="irontools-bench-ci-") as tmp:
        root = Path(tmp)
        repo_dir = root / "synthetic_repo"
        db_path = root / "index.db"
        _generate_synthetic_repo(repo_dir, cfg["code_py_files"], cfg["code_ts_files"])

        with CodeIndex(db_path) as idx:
            t0 = time.perf_counter()
            stats = idx.index([repo_dir])
            index_s = max(time.perf_counter() - t0, 1e-9)

            searcher = Searcher(idx)
            latencies_ms: list[float] = []
            total_hits = 0
            n_queries = cfg["code_queries"]
            for i in range(n_queries):
                q = queries[i % len(queries)]
                q0 = time.perf_counter()
                hits = searcher.search(q, limit=10)
                latencies_ms.append((time.perf_counter() - q0) * 1000.0)
                total_hits += len(hits)

        files_indexed = stats.added + stats.updated
        return {
            "files": files_indexed,
            "symbols": stats.symbols,
            "index_ms": round(index_s * 1000.0, 2),
            "files_per_sec": round(files_indexed / index_s, 2),
            "symbols_per_sec": round(stats.symbols / index_s, 2),
            "queries": n_queries,
            "hits_found": total_hits,
            "avg_search_ms": round(sum(latencies_ms) / max(1, len(latencies_ms)), 3),
            "p95_search_ms": round(_percentile(latencies_ms, 95.0), 3),
        }


# ---------------------------------------------------------------------------
# 2. flight-recorder benchmark
# ---------------------------------------------------------------------------
def bench_flight_recorder(cfg: dict[str, int]) -> dict[str, Any]:
    from flight_recorder import FakeClock, Recorder, load_run, validate_file

    steps = cfg["trace_steps"]
    with tempfile.TemporaryDirectory(prefix="irontools-bench-fr-") as tmp:
        trace_path = Path(tmp) / "benchmark-run.jsonl"
        clock = FakeClock(start=1766600000.0, step=0.002)

        def fetch_item(idx: int) -> dict[str, Any]:
            return {"id": f"INV-{idx:05d}", "amount": round(10.0 + (idx % 97) * 1.25, 2)}

        def fake_llm(prompt: str) -> dict[str, Any]:
            return {"text": "approved", "tokens_in": 24, "tokens_out": 2}

        t0 = time.perf_counter()
        with Recorder(
            goal="Benchmark IronTrace throughput",
            agent="bench-agent",
            inputs={"steps": steps},
            path=trace_path,
            clock=clock,
            deterministic=True,
            capture_env=False,
        ) as rec:
            wrapped_fetch = rec.tool(fetch_item, name="fetch_item")
            wrapped_llm = rec.wrap_llm(fake_llm, model="bench-7b")
            for i in range(steps):
                item = wrapped_fetch(i)
                rec.decision(f"Evaluate {item['id']}", options=["approve", "hold"], chosen="approve")
                wrapped_llm(f"Classify {item['id']} amount={item['amount']}")
            rec.set_outcome({"processed": steps}, summary=f"Processed {steps} items cleanly")
        write_s = max(time.perf_counter() - t0, 1e-9)
        n_events = len(rec.events)
        file_bytes = trace_path.stat().st_size

        t1 = time.perf_counter()
        rep = validate_file(trace_path)
        validate_s = max(time.perf_counter() - t1, 1e-9)
        if not rep.ok or rep.warnings:
            raise RuntimeError(f"benchmark trace failed validation: {rep.render()}")

        t2 = time.perf_counter()
        loaded = load_run(trace_path)
        load_s = max(time.perf_counter() - t2, 1e-9)
        if len(loaded) != n_events:
            raise RuntimeError(f"loaded {len(loaded)} events != written {n_events}")

        return {
            "events": n_events,
            "file_bytes": file_bytes,
            "write_ms": round(write_s * 1000.0, 2),
            "write_events_per_sec": round(n_events / write_s, 1),
            "validate_ms": round(validate_s * 1000.0, 2),
            "validate_events_per_sec": round(n_events / validate_s, 1),
            "load_ms": round(load_s * 1000.0, 2),
            "load_events_per_sec": round(n_events / load_s, 1),
            "valid": rep.ok,
        }


# ---------------------------------------------------------------------------
# 3. context-optimizer benchmark
# ---------------------------------------------------------------------------
def bench_context_optimizer(cfg: dict[str, int]) -> dict[str, Any]:
    from context_optimizer import ContextOptimizer

    tasks = [
        "Fix rounding bug in invoice compute_total and verify balance checks",
        "Audit payroll tax rate calculation and currency normalization",
        "Trace reconcile settlement discrepancies across ledger modules",
        "Update vendor payment formatting in storefront view components",
    ]
    with tempfile.TemporaryDirectory(prefix="irontools-bench-co-") as tmp:
        repo_dir = Path(tmp) / "workspace"
        n_py = max(4, int(cfg["context_files"] * 0.75))
        n_ts = max(2, cfg["context_files"] - n_py)
        _generate_synthetic_repo(repo_dir, n_py, n_ts)
        readme_path = repo_dir / "README.md"
        readme_path.write_text(
            "# Synthetic Ledger Service\n\n"
            "## Invoice settlement\nCompute totals with `compute_total` and validate via `verify_balance`.\n\n"
            "## Currency rules\nAlways normalize currency codes with `normalize_currency` before rounding.\n",
            encoding="utf-8",
            newline="\n",
        )
        os.utime(readme_path, (1766600000.0, 1766600000.0))

        opt = ContextOptimizer(seed=0)
        sources = opt.load([repo_dir])
        chunks = opt.chunk(sources)
        total_tokens = opt.full_tokens(chunks)
        budget = cfg["context_budget"]

        latencies_ms: list[float] = []
        tokens_used_list: list[int] = []
        selected_counts: list[int] = []
        n_runs = cfg["context_runs"]
        for i in range(n_runs):
            task = tasks[i % len(tasks)]
            t0 = time.perf_counter()
            sel = opt.optimize(task, chunks, budget=budget)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            tokens_used_list.append(sel.tokens_used)
            selected_counts.append(len(sel.chunks))

        avg_ms = sum(latencies_ms) / max(1, len(latencies_ms))
        avg_used = sum(tokens_used_list) / max(1, len(tokens_used_list))
        savings_pct = ((total_tokens - avg_used) / total_tokens * 100.0) if total_tokens > 0 else 0.0
        tokens_per_sec = (total_tokens / (avg_ms / 1000.0)) if avg_ms > 0 else 0.0
        return {
            "runs": n_runs,
            "sources": len(sources),
            "chunks": len(chunks),
            "budget_tokens": budget,
            "pool_tokens": total_tokens,
            "avg_tokens_used": round(avg_used, 1),
            "avg_chunks_selected": round(sum(selected_counts) / max(1, len(selected_counts)), 1),
            "token_savings_pct": round(savings_pct, 1),
            "avg_pack_ms": round(avg_ms, 2),
            "p95_pack_ms": round(_percentile(latencies_ms, 95.0), 2),
            "tokens_per_sec": round(tokens_per_sec, 1),
        }


# ---------------------------------------------------------------------------
# 4. workflow-distiller benchmark
# ---------------------------------------------------------------------------
def _generate_distiller_traces(out_dir: Path, n_runs: int) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    priorities = [("urgent outage", "P1"), ("billing error", "P2"), ("feature request", "P3"), ("how-to question", "P4")]
    statuses = [("active", "ACTIVE"), ("pending", "PENDING"), ("closed", "CLOSED")]
    for i in range(n_runs):
        run_id = f"wd-bench-{i:04d}"
        ts = 1766600000.0 + i * 10.0
        a = 10 + (i * 7) % 90
        b = 5 + (i * 3) % 40
        sku = f"SKU-{1000 + i}"
        phrase, prio = priorities[i % len(priorities)]
        raw_status, up_status = statuses[i % len(statuses)]
        payload = json.dumps({"customer": f"cust_{i:03d}", "tier": "gold" if i % 2 == 0 else "silver"})
        events = [
            {
                "v": 1,
                "run_id": run_id,
                "seq": 0,
                "ts": ts,
                "type": "run_start",
                "data": {"goal": f"Process ticket {i}", "agent": "support-bot", "inputs": {"ticket": i}},
            },
            {
                "v": 1,
                "run_id": run_id,
                "seq": 1,
                "ts": ts + 0.1,
                "type": "llm_call",
                "data": {
                    "model": "bench-llm",
                    "call_site": "sum_amounts",
                    "prompt": f"Add the two invoice amounts and reply with the integer sum only: {a} + {b}",
                    "response": str(a + b),
                    "tokens_in": 20,
                    "tokens_out": 2,
                    "latency_ms": 180.0,
                },
            },
            {
                "v": 1,
                "run_id": run_id,
                "seq": 2,
                "ts": ts + 0.3,
                "type": "llm_call",
                "data": {
                    "model": "bench-llm",
                    "call_site": "extract_sku",
                    "prompt": f"Extract the SKU code from order note: Customer ordered item {sku} for expedited delivery.",
                    "response": sku,
                    "tokens_in": 22,
                    "tokens_out": 4,
                    "latency_ms": 150.0,
                },
            },
            {
                "v": 1,
                "run_id": run_id,
                "seq": 3,
                "ts": ts + 0.5,
                "type": "llm_call",
                "data": {
                    "model": "bench-llm",
                    "call_site": "classify_priority",
                    "prompt": f"Classify ticket severity as P1, P2, P3, or P4 for issue: {phrase}",
                    "response": prio,
                    "tokens_in": 18,
                    "tokens_out": 2,
                    "latency_ms": 140.0,
                },
            },
            {
                "v": 1,
                "run_id": run_id,
                "seq": 4,
                "ts": ts + 0.7,
                "type": "llm_call",
                "data": {
                    "model": "bench-llm",
                    "call_site": "normalize_status",
                    "prompt": f"Uppercase this account status token: {raw_status}",
                    "response": up_status,
                    "tokens_in": 14,
                    "tokens_out": 2,
                    "latency_ms": 120.0,
                },
            },
            {
                "v": 1,
                "run_id": run_id,
                "seq": 5,
                "ts": ts + 0.9,
                "type": "llm_call",
                "data": {
                    "model": "bench-llm",
                    "call_site": "project_customer",
                    "prompt": f"Return the customer field from this JSON object: {payload}",
                    "response": f"cust_{i:03d}",
                    "tokens_in": 25,
                    "tokens_out": 4,
                    "latency_ms": 160.0,
                },
            },
            {
                "v": 1,
                "run_id": run_id,
                "seq": 6,
                "ts": ts + 1.1,
                "type": "llm_call",
                "data": {
                    "model": "bench-llm",
                    "call_site": "draft_reply",
                    "prompt": f"Write a bespoke customer apology for ticket #{i} about {phrase} ({sku}).",
                    "response": f"Unique narrative response #{i} acknowledging {phrase} with custom follow-up step {(i * 17) % 101}.",
                    "tokens_in": 32,
                    "tokens_out": 24,
                    "latency_ms": 520.0,
                },
            },
            {
                "v": 1,
                "run_id": run_id,
                "seq": 7,
                "ts": ts + 1.3,
                "type": "run_end",
                "data": {"status": "success", "outcome": {"ticket": i, "priority": prio}},
            },
        ]
        path = out_dir / f"run-{i:04d}.jsonl"
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            for ev in events:
                fh.write(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n")


def bench_workflow_distiller(cfg: dict[str, int]) -> dict[str, Any]:
    from workflow_distiller import analyze, render_module

    n_runs = cfg["distill_runs"]
    with tempfile.TemporaryDirectory(prefix="irontools-bench-wd-") as tmp:
        trace_dir = Path(tmp) / "traces"
        _generate_distiller_traces(trace_dir, n_runs)

        t0 = time.perf_counter()
        plan = analyze([trace_dir])
        analyze_s = max(time.perf_counter() - t0, 1e-9)

        t1 = time.perf_counter()
        code = render_module(plan, "bench_distilled")
        codegen_s = max(time.perf_counter() - t1, 1e-9)

        replaceable_sites = len(plan.replaced)
        replaceable_calls = sum(s.n_examples for s in plan.replaced)
        total_calls = sum(s.n_examples for s in plan.sites)
        savings_pct = (replaceable_calls / total_calls * 100.0) if total_calls else 0.0
        return {
            "traces": n_runs,
            "llm_calls": total_calls,
            "call_sites": len(plan.sites),
            "replaceable_sites": replaceable_sites,
            "replaceable_calls": replaceable_calls,
            "call_savings_pct": round(savings_pct, 1),
            "analyze_ms": round(analyze_s * 1000.0, 2),
            "codegen_ms": round(codegen_s * 1000.0, 2),
            "codegen_bytes": len(code.encode("utf-8")),
            "calls_per_sec": round(total_calls / analyze_s, 1),
        }


# ---------------------------------------------------------------------------
# runner & formatting
# ---------------------------------------------------------------------------
def run_all(scale: str = "small") -> dict[str, Any]:
    if scale not in SCALES:
        raise ValueError(f"unknown scale {scale!r}; expected one of {tuple(SCALES)}")
    _ensure_tool_paths()
    cfg = SCALES[scale]
    t0 = time.perf_counter()
    results = {
        "code_indexer": bench_code_indexer(cfg),
        "flight_recorder": bench_flight_recorder(cfg),
        "context_optimizer": bench_context_optimizer(cfg),
        "workflow_distiller": bench_workflow_distiller(cfg),
    }
    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "scale": scale,
        "environment": {
            "python": platform.python_version(),
            "platform": sys.platform,
            "machine": platform.machine(),
            "cpu_count": os.cpu_count() or 1,
        },
        "total_elapsed_ms": total_ms,
        "benchmarks": results,
    }


def render_markdown(report: dict[str, Any]) -> str:
    b = report["benchmarks"]
    ci = b["code_indexer"]
    fr = b["flight_recorder"]
    co = b["context_optimizer"]
    wd = b["workflow_distiller"]
    env = report["environment"]
    lines = [
        f"# IronTools Benchmark Report (`--scale {report['scale']}`)",
        "",
        f"- **Python:** `{env['python']}` on `{env['platform']}` (`{env['machine']}`, {env['cpu_count']} CPUs)",
        f"- **Total runtime:** `{report['total_elapsed_ms']:.1f} ms` (stdlib-only, offline, deterministic)",
        "",
        "| Benchmark | Workload | Primary throughput | Latency | Quality / Savings |",
        "|---|---|---:|---:|---|",
        (
            f"| **code-indexer** | {ci['files']} files, {ci['symbols']} symbols, {ci['queries']} queries "
            f"| {ci['files_per_sec']:.1f} files/s ({ci['symbols_per_sec']:.0f} sym/s) "
            f"| index {ci['index_ms']:.1f} ms · search {ci['avg_search_ms']:.2f} ms avg "
            f"| {ci['hits_found']} hits |"
        ),
        (
            f"| **flight-recorder** | {fr['events']} IronTrace events ({fr['file_bytes']:,} B) "
            f"| write {fr['write_events_per_sec']:,.0f} ev/s · validate {fr['validate_events_per_sec']:,.0f} ev/s "
            f"| write {fr['write_ms']:.1f} ms · validate {fr['validate_ms']:.1f} ms "
            f"| valid={fr['valid']} |"
        ),
        (
            f"| **context-optimizer** | {co['sources']} sources, {co['chunks']} chunks ({co['pool_tokens']:,} tok) "
            f"| {co['tokens_per_sec']:,.0f} tok/s "
            f"| {co['avg_pack_ms']:.1f} ms avg ({co['p95_pack_ms']:.1f} ms p95) "
            f"| {co['token_savings_pct']:.1f}% saved ({co['avg_tokens_used']:.0f}/{co['pool_tokens']} tok) |"
        ),
        (
            f"| **workflow-distiller** | {wd['traces']} traces, {wd['llm_calls']} LLM calls ({wd['call_sites']} sites) "
            f"| {wd['calls_per_sec']:,.0f} calls/s "
            f"| analyze {wd['analyze_ms']:.1f} ms · codegen {wd['codegen_ms']:.1f} ms "
            f"| {wd['replaceable_sites']}/{wd['call_sites']} sites ({wd['call_savings_pct']:.1f}% calls) |"
        ),
    ]
    return "\n".join(lines) + "\n"


def render_text(report: dict[str, Any]) -> str:
    b = report["benchmarks"]
    ci = b["code_indexer"]
    fr = b["flight_recorder"]
    co = b["context_optimizer"]
    wd = b["workflow_distiller"]
    env = report["environment"]
    lines = [
        f"IronTools Benchmarks (scale={report['scale']}, python={env['python']}, platform={env['platform']})",
        f"  code-indexer       : {ci['files']} files ({ci['symbols']} symbols) in {ci['index_ms']:.1f} ms "
        f"({ci['files_per_sec']:.1f} files/s), search {ci['avg_search_ms']:.2f} ms avg",
        f"  flight-recorder    : {fr['events']} events — write {fr['write_events_per_sec']:,.0f} ev/s "
        f"({fr['write_ms']:.1f} ms), validate {fr['validate_events_per_sec']:,.0f} ev/s ({fr['validate_ms']:.1f} ms)",
        f"  context-optimizer  : {co['chunks']} chunks ({co['pool_tokens']} tok) — {co['avg_pack_ms']:.1f} ms avg "
        f"({co['tokens_per_sec']:,.0f} tok/s, {co['token_savings_pct']:.1f}% tokens saved)",
        f"  workflow-distiller : {wd['llm_calls']} LLM calls ({wd['traces']} traces) — analyze {wd['analyze_ms']:.1f} ms "
        f"({wd['calls_per_sec']:,.0f} calls/s, {wd['replaceable_sites']}/{wd['call_sites']} sites replaceable)",
        f"Total elapsed: {report['total_elapsed_ms']:.1f} ms",
    ]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run reproducible offline IronTools scale benchmarks.")
    p.add_argument("--scale", choices=sorted(SCALES), default="small", help="benchmark workload scale (default: small)")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="emit machine-readable JSON output")
    fmt.add_argument("--markdown", action="store_true", help="emit a GitHub-flavored Markdown report")
    p.add_argument("--out", help="optional path to write the rendered report")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    report = run_all(args.scale)
    if args.json:
        text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    elif args.markdown:
        text = render_markdown(report)
    else:
        text = render_text(report)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
