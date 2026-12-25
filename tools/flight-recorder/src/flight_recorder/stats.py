"""Run statistics: tokens, latency by tool, error rates, event counts."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any, Iterable

from .trace import Run


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank-with-interpolation percentile (``pct`` in 0..100)."""
    if not values:
        return 0.0
    vals = sorted(values)
    if len(vals) == 1:
        return float(vals[0])
    k = (len(vals) - 1) * (pct / 100.0)
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return float(vals[int(k)])
    return float(vals[lo] + (vals[hi] - vals[lo]) * (k - lo))


def _latency_summary(values: list[float], errors: int) -> dict[str, Any]:
    n = len(values)
    return {
        "calls": n,
        "errors": errors,
        "error_rate": round(errors / n, 4) if n else 0.0,
        "total_ms": round(sum(values), 3),
        "mean_ms": round(sum(values) / n, 3) if n else 0.0,
        "p50_ms": round(percentile(values, 50), 3),
        "p95_ms": round(percentile(values, 95), 3),
        "max_ms": round(max(values), 3) if values else 0.0,
    }


def _collect(runs: Iterable[Run]) -> dict[str, Any]:
    tool_lat: dict[str, list[float]] = defaultdict(list)
    tool_err: Counter[str] = Counter()
    llm_lat: dict[str, list[float]] = defaultdict(list)
    tok_in: Counter[str] = Counter()
    tok_out: Counter[str] = Counter()
    types: Counter[str] = Counter()
    errors_by_kind: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    durations: list[float] = []
    n_runs = 0
    for run in runs:
        n_runs += 1
        statuses[run.status] += 1
        durations.append(run.duration_ms)
        for ev in run.events:
            types[ev.type] += 1
            if ev.type == "llm_call":
                m = str(ev.data.get("model", "unknown"))
                llm_lat[m].append(float(ev.data.get("latency_ms", 0.0) or 0.0))
                tok_in[m] += int(ev.data.get("tokens_in", 0) or 0)
                tok_out[m] += int(ev.data.get("tokens_out", 0) or 0)
            elif ev.type == "error":
                errors_by_kind[str(ev.data.get("kind", "error"))] += 1
        for call, res in run.tool_pairs():
            name = str(call.data.get("tool"))
            if res is None:
                tool_err[name] += 1
                tool_lat[name].append(0.0)
                continue
            tool_lat[name].append(float(res.data.get("latency_ms", 0.0) or 0.0))
            if not res.data.get("ok", True):
                tool_err[name] += 1
    tools = {name: _latency_summary(vals, tool_err[name]) for name, vals in sorted(tool_lat.items())}
    models = {}
    for m in sorted(set(llm_lat) | set(tok_in)):
        s = _latency_summary(llm_lat[m], 0)
        s.pop("errors")
        s.pop("error_rate")
        s["tokens_in"] = tok_in[m]
        s["tokens_out"] = tok_out[m]
        models[m] = s
    total_tool_calls = sum(len(v) for v in tool_lat.values())
    total_tool_errors = sum(tool_err.values())
    return {
        "runs": n_runs,
        "statuses": dict(sorted(statuses.items())),
        "duration_ms": {
            "total": round(sum(durations), 3),
            "mean": round(sum(durations) / len(durations), 3) if durations else 0.0,
            "p50": round(percentile(durations, 50), 3),
            "max": round(max(durations), 3) if durations else 0.0,
        },
        "events": dict(sorted(types.items())),
        "tokens": {
            "in": sum(tok_in.values()),
            "out": sum(tok_out.values()),
            "total": sum(tok_in.values()) + sum(tok_out.values()),
        },
        "llm": models,
        "tools": tools,
        "tool_calls": total_tool_calls,
        "tool_errors": total_tool_errors,
        "tool_error_rate": round(total_tool_errors / total_tool_calls, 4) if total_tool_calls else 0.0,
        "errors": dict(sorted(errors_by_kind.items())),
        "success_rate": round(statuses.get("success", 0) / n_runs, 4) if n_runs else 0.0,
    }


def run_stats(run: Run) -> dict[str, Any]:
    """Statistics for a single run (plus identity fields)."""
    out = _collect([run])
    out.update({"run_id": run.run_id, "goal": run.goal, "agent": run.agent, "status": run.status})
    return out


def aggregate_stats(runs: Iterable[Run]) -> dict[str, Any]:
    """Statistics aggregated over many runs."""
    return _collect(list(runs))


def render_stats(stats: dict[str, Any]) -> str:
    lines: list[str] = []
    if "run_id" in stats:
        lines.append(f"run {stats['run_id']}  [{stats['status']}]  {stats['goal']}")
    else:
        sr = stats["success_rate"] * 100
        lines.append(f"{stats['runs']} runs  statuses={stats['statuses']}  success rate {sr:.1f}%")
    d = stats["duration_ms"]
    lines.append(f"duration: total {d['total']:.1f} ms  mean {d['mean']:.1f} ms  max {d['max']:.1f} ms")
    t = stats["tokens"]
    lines.append(f"tokens:   in {t['in']}  out {t['out']}  total {t['total']}")
    lines.append(
        f"tools:    {stats['tool_calls']} calls, {stats['tool_errors']} errors "
        f"({stats['tool_error_rate'] * 100:.1f}%)"
    )
    if stats["tools"]:
        lines.append(f"  {'tool':<22}{'calls':>6}{'err':>5}{'mean ms':>10}{'p50 ms':>10}{'p95 ms':>10}{'max ms':>10}")
        for name, s in stats["tools"].items():
            lines.append(
                f"  {name[:21]:<22}{s['calls']:>6}{s['errors']:>5}{s['mean_ms']:>10.2f}"
                f"{s['p50_ms']:>10.2f}{s['p95_ms']:>10.2f}{s['max_ms']:>10.2f}"
            )
    if stats["llm"]:
        lines.append(f"  {'model':<22}{'calls':>6}{'tok in':>8}{'tok out':>9}{'mean ms':>10}{'p95 ms':>10}")
        for name, s in stats["llm"].items():
            lines.append(
                f"  {name[:21]:<22}{s['calls']:>6}{s['tokens_in']:>8}{s['tokens_out']:>9}"
                f"{s['mean_ms']:>10.2f}{s['p95_ms']:>10.2f}"
            )
    if stats["errors"]:
        lines.append("errors:   " + ", ".join(f"{k} x{v}" for k, v in stats["errors"].items()))
    lines.append("events:   " + ", ".join(f"{k}={v}" for k, v in stats["events"].items()))
    return "\n".join(lines)
