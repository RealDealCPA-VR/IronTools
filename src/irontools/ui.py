"""Zero-dependency local Web Dashboard for IronTools (stdlib ThreadingHTTPServer)."""
from __future__ import annotations

import importlib
import json
import math
import os
import platform
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .registry import STAGES, TOOLS, ToolUnavailableError, check_tool_health, import_tool

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)

_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'"
)


def _resolve_workspace_path(workspace: Path, raw: str) -> Path:
    """Resolve ``raw`` strictly inside ``workspace``; raise PermissionError on escape."""
    ws_root = workspace.resolve()
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("path parameter must not be empty")
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = ws_root / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(ws_root):
        raise PermissionError(f"path escapes workspace boundary: {raw!r}")
    return resolved


def _safe_json_for_script(value: Any) -> str:
    """Serialize ``value`` to JSON safely embeddable inside an HTML ``<script>`` tag."""
    raw = json.dumps(value, ensure_ascii=False)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_BLOCKED_UI_CHECK_TYPES = frozenset(
    {"command", "python", "http_get", "port_listening", "process_running"}
)
_BLOCKED_UI_PARAM_KEYS = frozenset({"argv", "cmd", "url"})
_PATH_CHECK_KEYS = ("path", "db", "trace", "baseline", "target", "cwd", "file", "dir")


def _validate_objective_confinement(obj: Any, ws_root: Path) -> None:
    """Ensure an Objective and all of its file/path checks stay strictly inside ``ws_root``."""
    resolved_root = Path(obj.root).resolve()
    if not resolved_root.is_relative_to(ws_root):
        raise PermissionError(f"objective root escapes workspace boundary: {obj.root!r}")
    ov_checks_mod = importlib.import_module("objective_verifier.checks")
    for chk in obj.leaves():
        raw_ctype = str(chk.type).strip().lower()
        ctype = str(ov_checks_mod.resolve_type(raw_ctype)).strip().lower()
        if ctype in _BLOCKED_UI_CHECK_TYPES:
            raise PermissionError(f"check type {chk.type!r} is disabled in the read-only Web UI")
        for blocked_key in _BLOCKED_UI_PARAM_KEYS:
            if blocked_key in chk.params:
                raise PermissionError(
                    f"check {chk.id!r} parameter {blocked_key!r} is disabled in the read-only Web UI"
                )
        for key in _PATH_CHECK_KEYS:
            raw_val = chk.params.get(key)
            if raw_val is not None and str(raw_val).strip():
                resolved_target = obj.resolve_path(str(raw_val)).resolve()
                if not resolved_target.is_relative_to(ws_root):
                    raise PermissionError(f"check {chk.id!r} path escapes workspace boundary: {raw_val!r}")


def _flatten_verify_checks(
    verification: dict[str, Any] | None,
    claim_verification: dict[str, Any] | None,
    claim_dict: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Flatten verification & claim-verification checks and collect structured evidence."""
    checks: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []

    if claim_dict:
        for ev in claim_dict.get("evidence") or []:
            evidence.append({"source": "claim", "detail": str(ev)})

    for scope, vr in (("objective", verification), ("claim", claim_verification)):
        if not isinstance(vr, dict):
            continue
        for chk in vr.get("checks") or []:
            entry = {
                "id": chk.get("id", ""),
                "scope": scope,
                "type": chk.get("type", ""),
                "status": chk.get("status", "unknown"),
                "message": chk.get("message", ""),
                "expected": chk.get("expected", ""),
                "observed": chk.get("observed"),
                "evidence": chk.get("evidence", ""),
                "description": chk.get("description", ""),
                "clause": chk.get("clause"),
                "duration_ms": chk.get("duration_ms", 0.0),
            }
            checks.append(entry)
            ev_text = str(chk.get("evidence") or "").strip()
            if ev_text or chk.get("observed") is not None:
                evidence.append(
                    {
                        "source": f"{scope}:{entry['id']}",
                        "type": entry["type"],
                        "status": entry["status"],
                        "detail": ev_text or str(chk.get("message") or ""),
                        "observed": chk.get("observed"),
                        "expected": entry["expected"],
                    }
                )
    return checks, evidence


def _finite_float(val: Any, default: float = 0.0) -> float:
    try:
        fv = float(val)
        return fv if math.isfinite(fv) else default
    except (TypeError, ValueError):
        return default


def _load_profiler_data(target: Path, ws_root: Path) -> dict[str, Any]:
    """Load model-profiler metrics from a run directory, results.jsonl, or JSON report/routing file."""
    mp = import_tool("model-profiler")
    mp_metrics = importlib.import_module("model_profiler.metrics")
    mp_store = importlib.import_module("model_profiler.store")
    all_cat = mp_metrics.ALL

    source_kind = "directory"
    meta: dict[str, Any] = {}
    routing_dict: dict[str, Any] | None = None
    overall_rows: list[dict[str, Any]] = []
    per_category: list[dict[str, Any]] = []
    categories: list[str] = []

    if target.is_dir():
        for fname in (mp_store.RESULTS_JSONL, mp_store.RESULTS_DB, mp_store.RUN_JSON):
            cand = target / fname
            if cand.exists() or cand.is_symlink():
                if not cand.resolve().is_relative_to(ws_root):
                    raise PermissionError(f"profiler file escapes workspace boundary: {fname!r}")
        results = mp.load_results(target)
        try:
            raw_meta = mp_store.load_meta(target)
        except ValueError as exc:
            raise ValueError(f"invalid profiler run.json: {exc}") from exc
        if not isinstance(raw_meta, dict):
            raise ValueError("profiler run.json must be a JSON object")
        meta = raw_meta
        cfg = meta.get("config")
        raw_seed = cfg.get("seed", 0) if isinstance(cfg, dict) else 0
        seed = raw_seed if isinstance(raw_seed, int) and not isinstance(raw_seed, bool) else 0
        agg = mp.aggregate(results, seed=seed, n_resamples=200)
        routing_dict = mp.build_routing_table(agg, results=results, seed=seed).to_dict()
        categories = mp_metrics.categories_of(agg)
        for mname in mp_metrics.models_of(agg):
            om = agg.get((mname, all_cat))
            if om is not None:
                overall_rows.append(om.to_dict())
            for cat in categories:
                cm = agg.get((mname, cat))
                if cm is not None:
                    per_category.append(cm.to_dict())
    elif target.suffix.lower() == ".jsonl":
        source_kind = "results_jsonl"
        latest: dict[tuple[str, str], Any] = {}
        for line in target.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                raw = json.loads(s)
                if not isinstance(raw, dict) or "model" not in raw or "item_id" not in raw:
                    continue
                item = mp.ItemResult.from_dict(raw)
                latest[item.key] = item
            except (ValueError, TypeError):
                continue
        if not latest:
            raise ValueError(f"no model-profiler ItemResult entries found in {target.name}")
        results = list(latest.values())
        agg = mp.aggregate(results, n_resamples=200)
        routing_dict = mp.build_routing_table(agg, results=results).to_dict()
        categories = mp_metrics.categories_of(agg)
        for mname in mp_metrics.models_of(agg):
            om = agg.get((mname, all_cat))
            if om is not None:
                overall_rows.append(om.to_dict())
            for cat in categories:
                cm = agg.get((mname, cat))
                if cm is not None:
                    per_category.append(cm.to_dict())
    else:
        source_kind = "json"
        try:
            doc = json.loads(target.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            raise ValueError(f"invalid JSON file: {exc}") from exc
        if not isinstance(doc, dict):
            raise ValueError("model-profiler JSON root must be an object")
        meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
        if isinstance(doc.get("routing"), dict):
            routing_dict = doc["routing"]

        if isinstance(doc.get("metrics"), list):
            source_kind = "report_json"
            all_entries = [m for m in doc["metrics"] if isinstance(m, dict) and m.get("model")]
            overall_by_model: dict[str, dict[str, Any]] = {}
            cat_set: set[str] = set()
            by_model_cats: dict[str, list[dict[str, Any]]] = {}
            for m in all_entries:
                cat = str(m.get("category") or all_cat)
                if cat == all_cat:
                    overall_by_model[str(m["model"])] = dict(m)
                else:
                    cat_set.add(cat)
                    per_category.append(dict(m))
                    by_model_cats.setdefault(str(m["model"]), []).append(m)
            categories = sorted(cat_set)
            if overall_by_model:
                overall_rows = [overall_by_model[k] for k in sorted(overall_by_model)]
            else:
                for mname, items in sorted(by_model_cats.items()):
                    n_tot = sum(int(x.get("n") or 1) for x in items)
                    overall_rows.append(
                        {
                            "model": mname,
                            "category": all_cat,
                            "n": n_tot,
                            "accuracy": sum(_finite_float(x.get("accuracy")) for x in items) / len(items),
                            "acc_low": sum(_finite_float(x.get("acc_low")) for x in items) / len(items),
                            "acc_high": sum(_finite_float(x.get("acc_high")) for x in items) / len(items),
                            "latency_p50_ms": sum(_finite_float(x.get("latency_p50_ms")) for x in items) / len(items),
                            "latency_p95_ms": sum(_finite_float(x.get("latency_p95_ms")) for x in items) / len(items),
                            "cost_per_item": sum(_finite_float(x.get("cost_per_item")) for x in items) / len(items),
                            "total_cost": sum(_finite_float(x.get("total_cost")) for x in items),
                            "tokens_per_sec": sum(_finite_float(x.get("tokens_per_sec")) for x in items) / len(items),
                            "failure_rate": sum(_finite_float(x.get("failure_rate")) for x in items) / len(items),
                        }
                    )
        elif isinstance(doc.get("routes"), dict):
            source_kind = "routing_json"
            routing_dict = doc
            by_model: dict[str, list[dict[str, Any]]] = {}
            for cat, rinfo in sorted(doc["routes"].items()):
                if not isinstance(rinfo, dict):
                    continue
                categories.append(str(cat))
                for c in rinfo.get("candidates") or []:
                    if isinstance(c, dict) and c.get("model"):
                        by_model.setdefault(str(c["model"]), []).append(c)
                        per_category.append(
                            {
                                "model": str(c["model"]),
                                "category": str(cat),
                                "accuracy": _finite_float(c.get("accuracy")),
                                "acc_low": _finite_float(c.get("acc_low")),
                                "acc_high": _finite_float(c.get("acc_high")),
                                "latency_p50_ms": _finite_float(c.get("latency_p50_ms")),
                                "cost_per_item": _finite_float(c.get("cost_per_item")),
                            }
                        )
            for mname, items in sorted(by_model.items()):
                overall_rows.append(
                    {
                        "model": mname,
                        "category": all_cat,
                        "n": len(items),
                        "accuracy": sum(_finite_float(x.get("accuracy")) for x in items) / len(items),
                        "acc_low": sum(_finite_float(x.get("acc_low")) for x in items) / len(items),
                        "acc_high": sum(_finite_float(x.get("acc_high")) for x in items) / len(items),
                        "latency_p50_ms": sum(_finite_float(x.get("latency_p50_ms")) for x in items) / len(items),
                        "latency_p95_ms": sum(_finite_float(x.get("latency_p50_ms")) for x in items) / len(items),
                        "cost_per_item": sum(_finite_float(x.get("cost_per_item")) for x in items) / len(items),
                        "total_cost": sum(_finite_float(x.get("cost_per_item")) for x in items),
                        "tokens_per_sec": 0.0,
                        "failure_rate": 0.0,
                    }
                )
        elif isinstance(doc.get("models"), list):
            source_kind = "models_json"
            for entry in doc["models"]:
                if not isinstance(entry, dict):
                    continue
                mname = str(entry.get("model") or entry.get("name") or "").strip()
                if not mname:
                    continue
                acc = _finite_float(entry.get("accuracy"))
                lat = _finite_float(entry.get("latency_p50_ms", entry.get("latency_ms", 0.0)))
                cost = _finite_float(entry.get("cost_per_item", entry.get("cost", 0.0)))
                overall_rows.append(
                    {
                        "model": mname,
                        "category": all_cat,
                        "n": int(entry.get("n") or 0),
                        "accuracy": acc,
                        "acc_low": _finite_float(entry.get("acc_low", acc)),
                        "acc_high": _finite_float(entry.get("acc_high", acc)),
                        "latency_p50_ms": lat,
                        "latency_p95_ms": _finite_float(entry.get("latency_p95_ms", lat)),
                        "cost_per_item": cost,
                        "total_cost": _finite_float(entry.get("total_cost", cost)),
                        "tokens_per_sec": _finite_float(entry.get("tokens_per_sec", 0.0)),
                        "failure_rate": _finite_float(entry.get("failure_rate", 0.0)),
                    }
                )
        else:
            raise ValueError("unrecognized model-profiler JSON format (expected metrics, routes, or models)")

    if not overall_rows:
        raise ValueError("no model metrics found in profiler artifact")

    normalized_models: list[dict[str, Any]] = []
    for row in overall_rows:
        acc = round(_finite_float(row.get("accuracy")), 6)
        lat50 = round(_finite_float(row.get("latency_p50_ms")), 3)
        lat95 = round(_finite_float(row.get("latency_p95_ms", lat50)), 3)
        cost = round(_finite_float(row.get("cost_per_item")), 8)
        normalized_models.append(
            {
                "model": str(row["model"]),
                "accuracy": acc,
                "acc_low": round(_finite_float(row.get("acc_low", acc)), 6),
                "acc_high": round(_finite_float(row.get("acc_high", acc)), 6),
                "latency_p50_ms": lat50,
                "latency_p95_ms": lat95,
                "cost_per_item": cost,
                "total_cost": round(_finite_float(row.get("total_cost", 0.0)), 8),
                "tokens_per_sec": round(_finite_float(row.get("tokens_per_sec", 0.0)), 3),
                "failure_rate": round(_finite_float(row.get("failure_rate", 0.0)), 6),
                "n": int(row.get("n") or 0),
            }
        )

    front_latency = set(
        mp.pareto_front((m["model"], m["accuracy"], m["latency_p50_ms"]) for m in normalized_models)
    )
    front_cost = set(
        mp.pareto_front((m["model"], m["accuracy"], m["cost_per_item"]) for m in normalized_models)
    )
    has_cost = any(m["cost_per_item"] > 0.0 for m in normalized_models)
    x_metric = "cost_per_item" if has_cost else "latency_p50_ms"

    for m in normalized_models:
        m["pareto_latency"] = m["model"] in front_latency
        m["pareto_cost"] = m["model"] in front_cost
        m["pareto"] = m["pareto_cost"] if has_cost else m["pareto_latency"]

    pareto_by_latency = sorted(
        [
            {
                "model": m["model"],
                "accuracy": m["accuracy"],
                "latency_p50_ms": m["latency_p50_ms"],
                "cost_per_item": m["cost_per_item"],
                "pareto": True,
            }
            for m in normalized_models
            if m["pareto_latency"]
        ],
        key=lambda p: (p["latency_p50_ms"], -p["accuracy"], p["model"]),
    )
    pareto_by_cost = sorted(
        [
            {
                "model": m["model"],
                "accuracy": m["accuracy"],
                "latency_p50_ms": m["latency_p50_ms"],
                "cost_per_item": m["cost_per_item"],
                "pareto": True,
            }
            for m in normalized_models
            if m["pareto_cost"]
        ],
        key=lambda p: (p["cost_per_item"], -p["accuracy"], p["model"]),
    )

    rel_path = target.relative_to(ws_root).as_posix() or "."
    return {
        "path": rel_path,
        "source_kind": source_kind,
        "meta": meta,
        "x_metric": x_metric,
        "categories": categories,
        "models": normalized_models,
        "per_category": per_category,
        "pareto_frontier": pareto_by_cost if has_cost else pareto_by_latency,
        "pareto_by_latency": pareto_by_latency,
        "pareto_by_cost": pareto_by_cost,
        "routing": routing_dict,
    }


def _discover_runs(workspace: Path, max_files: int = 200) -> list[dict[str, Any]]:
    """Scan workspace for IronTrace .jsonl runs strictly confined to ``workspace``."""
    fr = import_tool("flight-recorder")
    ws_root = workspace.resolve()
    runs: list[dict[str, Any]] = []

    for dirpath, dirnames, filenames in os.walk(ws_root, followlinks=False):
        cur_dir = Path(dirpath)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SKIP_DIRS and not (cur_dir / d).is_symlink()
        )
        for fname in sorted(filenames):
            if not fname.endswith(".jsonl"):
                continue
            fpath = cur_dir / fname
            try:
                resolved = fpath.resolve()
                if not resolved.is_relative_to(ws_root) or not resolved.is_file():
                    continue
            except OSError:
                continue
            # Peek first non-empty line to filter out non-IronTrace JSONL files
            try:
                with resolved.open("r", encoding="utf-8", errors="replace") as fh:
                    first_line = ""
                    for line in fh:
                        if line.strip():
                            first_line = line.strip()
                            break
                if not first_line:
                    continue
                first_obj = json.loads(first_line)
                if not isinstance(first_obj, dict) or "type" not in first_obj or "run_id" not in first_obj:
                    continue
            except (OSError, ValueError):
                continue

            rel = resolved.relative_to(ws_root).as_posix()
            try:
                val = fr.validate_file(resolved)
                run = fr.load_run(resolved, tolerant=True)
                stats = fr.run_stats(run)
                runs.append(
                    {
                        "path": rel,
                        "name": fname,
                        "run_id": run.run_id,
                        "goal": run.goal,
                        "agent": run.agent,
                        "status": run.status,
                        "events": len(run.events),
                        "duration_ms": run.duration_ms,
                        "llm_calls": stats.get("llm_calls", len(run.llm_calls)),
                        "tool_calls": stats.get("tool_calls", len(run.tool_calls)),
                        "errors": stats.get("errors", 0),
                        "valid": val.ok,
                        "validation_errors": len(val.errors),
                        "validation_warnings": len(val.warnings),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                runs.append(
                    {
                        "path": rel,
                        "name": fname,
                        "run_id": None,
                        "goal": "",
                        "agent": "",
                        "status": "invalid",
                        "events": 0,
                        "duration_ms": None,
                        "llm_calls": 0,
                        "tool_calls": 0,
                        "errors": 1,
                        "valid": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            if len(runs) >= max_files:
                return runs
    return runs


def _build_dashboard_html(workspace: Path) -> str:
    """Return a single self-contained dark forge/iron HTML/CSS/JS dashboard (zero CDNs)."""
    ws_label = _safe_json_for_script(str(workspace.resolve()))
    ver_label = _safe_json_for_script(__version__)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>IronTools Forge Dashboard</title>
<style>
  :root {{
    --bg: #0b0f17;
    --surface: #121824;
    --surface-2: #192233;
    --border: #263248;
    --text: #e6edf7;
    --muted: #8ea0bc;
    --accent: #ff8c1a;
    --cyan: #4cc9f0;
    --violet: #b388ff;
    --emerald: #06d6a0;
    --crimson: #ef476f;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    line-height: 1.5;
  }}
  header {{
    background: linear-gradient(90deg, #111722 0%, #171f2e 100%);
    border-bottom: 1px solid var(--border);
    padding: 14px 24px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }}
  .brand {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .brand-mark {{
    width: 12px;
    height: 12px;
    border-radius: 3px;
    background: var(--accent);
    box-shadow: 0 0 12px rgba(255, 140, 26, 0.7);
  }}
  .brand h1 {{
    margin: 0;
    font-size: 18px;
    letter-spacing: 0.4px;
  }}
  .meta-bar {{
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
    font-family: var(--mono);
    font-size: 12px;
    color: var(--muted);
  }}
  .pill {{
    display: inline-block;
    padding: 2px 9px;
    border-radius: 999px;
    font-family: var(--mono);
    font-size: 11px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
  }}
  .pill.ok {{ border-color: rgba(6,214,160,0.45); color: var(--emerald); }}
  .pill.fail {{ border-color: rgba(239,71,111,0.5); color: var(--crimson); }}
  .pill.warn {{ border-color: rgba(255,140,26,0.5); color: var(--accent); }}
  .pill.observe {{ border-color: rgba(76,201,240,0.45); color: var(--cyan); }}
  .pill.prepare {{ border-color: rgba(179,136,255,0.45); color: var(--violet); }}
  .pill.test {{ border-color: rgba(6,214,160,0.45); color: var(--emerald); }}
  .pill.learn {{ border-color: rgba(255,140,26,0.45); color: var(--accent); }}

  nav {{
    display: flex;
    gap: 6px;
    padding: 12px 24px 0;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    flex-wrap: wrap;
  }}
  nav button {{
    background: transparent;
    color: var(--muted);
    border: none;
    border-bottom: 2px solid transparent;
    padding: 10px 14px;
    cursor: pointer;
    font-size: 14px;
    font-weight: 600;
  }}
  nav button.active {{
    color: var(--accent);
    border-bottom-color: var(--accent);
  }}
  main {{
    max-width: 1360px;
    margin: 0 auto;
    padding: 20px 24px 48px;
  }}
  .panel {{ display: none; }}
  .panel.active {{ display: block; }}
  .grid-2 {{
    display: grid;
    grid-template-columns: 360px 1fr;
    gap: 18px;
  }}
  @media (max-width: 900px) {{
    .grid-2 {{ grid-template-columns: 1fr; }}
  }}
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px;
  }}
  .card h2, .card h3 {{
    margin: 0 0 12px;
    font-size: 15px;
    color: var(--text);
  }}
  .kpi-row {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-bottom: 16px;
  }}
  .kpi {{
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
  }}
  .kpi .label {{ font-size: 11px; text-transform: uppercase; color: var(--muted); letter-spacing: 0.6px; }}
  .kpi .val {{ font-family: var(--mono); font-size: 20px; font-weight: 700; margin-top: 4px; }}
  input[type="text"], select {{
    background: var(--surface-2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 10px;
    font-family: var(--mono);
    font-size: 13px;
    width: 100%;
  }}
  .btn {{
    background: var(--accent);
    color: #0b0f17;
    border: none;
    border-radius: 6px;
    padding: 8px 14px;
    font-weight: 700;
    cursor: pointer;
    font-size: 13px;
  }}
  .btn:hover {{ filter: brightness(1.08); }}
  .run-list {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-height: 68vh;
    overflow-y: auto;
    margin-top: 10px;
  }}
  .run-item {{
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    cursor: pointer;
    text-align: left;
    color: var(--text);
    width: 100%;
  }}
  .run-item:hover, .run-item.selected {{
    border-color: var(--accent);
  }}
  .run-item .title {{ font-family: var(--mono); font-size: 12px; font-weight: 600; word-break: break-all; }}
  .run-item .sub {{ font-size: 12px; color: var(--muted); margin-top: 4px; display: flex; gap: 6px; flex-wrap: wrap; }}
  pre {{
    background: #080c13;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    overflow-x: auto;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.45;
    margin: 8px 0 0;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }}
  th, td {{
    border-bottom: 1px solid var(--border);
    padding: 8px 10px;
    text-align: left;
    vertical-align: top;
  }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; text-transform: uppercase; }}
  .controls {{ display: flex; gap: 10px; flex-wrap: wrap; align-items: center; margin-bottom: 14px; }}
  .controls > * {{ flex: 1 1 200px; }}
  .controls .btn {{ flex: 0 0 auto; }}
  .muted {{ color: var(--muted); font-size: 13px; }}
</style>
</head>
<body>
<header>
  <div class="brand">
    <span class="brand-mark"></span>
    <h1>IronTools Forge Dashboard</h1>
    <span class="pill" id="version-pill"></span>
  </div>
  <div class="meta-bar">
    <span id="workspace-label"></span>
    <span class="pill ok" id="health-pill">loading...</span>
  </div>
</header>

<nav>
  <button class="active" data-tab="runs">Runs &amp; Timeline</button>
  <button data-tab="diff">Run Diff</button>
  <button data-tab="verify">Verify</button>
  <button data-tab="exceptions">Exceptions</button>
  <button data-tab="workflows">Workflow Savings</button>
  <button data-tab="decisions">Decisions</button>
  <button data-tab="profiler">Profiler</button>
  <button data-tab="catalog">Arsenal (15 Tools)</button>
</nav>

<main>
  <section id="tab-runs" class="panel active">
    <div class="grid-2">
      <div class="card">
        <h2>IronTrace Runs</h2>
        <input type="text" id="run-filter" placeholder="Filter by path, run_id, status...">
        <div class="run-list" id="run-list"><div class="muted">Scanning workspace...</div></div>
      </div>
      <div class="card" id="run-detail">
        <h2>Run Inspector</h2>
        <div class="muted">Select an IronTrace run on the left to inspect its timeline, validation, and events.</div>
      </div>
    </div>
  </section>

  <section id="tab-diff" class="panel">
    <div class="card">
      <h2>Compare Two IronTrace Runs</h2>
      <div class="controls">
        <select id="diff-a"></select>
        <select id="diff-b"></select>
        <button class="btn" id="btn-diff">Diff Runs</button>
      </div>
      <div id="diff-output"><div class="muted">Pick two runs and click Diff Runs.</div></div>
    </div>
  </section>

  <section id="tab-verify" class="panel">
    <div class="card">
      <h2>Objective Verifier</h2>
      <div class="controls">
        <select id="ver-trace"></select>
        <input type="text" id="ver-root" value="." placeholder="Workspace root dir (default: .)">
        <input type="text" id="ver-spec" placeholder="Optional spec JSON path">
        <button class="btn" id="btn-verify">Verify</button>
      </div>
      <div id="ver-output"><div class="muted">Select a trace and/or enter an objective spec path inside the workspace, then click Verify.</div></div>
    </div>
  </section>

  <section id="tab-exceptions" class="panel">
    <div class="card">
      <h2>Exception Engine Analysis</h2>
      <div class="controls">
        <select id="exc-path"></select>
        <button class="btn" id="btn-exc">Analyze Failures</button>
      </div>
      <div id="exc-output"><div class="muted">Select a run to extract error clusters and remediation runbooks.</div></div>
    </div>
  </section>

  <section id="tab-workflows" class="panel">
    <div class="card">
      <h2>Workflow Distiller Savings</h2>
      <div class="controls">
        <input type="text" id="wf-dir" value="." placeholder="Relative directory inside workspace (e.g. .)">
        <button class="btn" id="btn-wf">Analyze ROI</button>
      </div>
      <div id="wf-output"><div class="muted">Enter a traces directory relative to the workspace and click Analyze ROI.</div></div>
    </div>
  </section>

  <section id="tab-decisions" class="panel">
    <div class="card">
      <h2>Decision Distiller Rules</h2>
      <div class="controls">
        <input type="text" id="dec-path" placeholder="Relative path to decision-distiller model JSON (e.g. model.json)">
        <button class="btn" id="btn-dec">Load Model</button>
      </div>
      <div id="dec-output"><div class="muted">Enter a saved decision-distiller model JSON path inside the workspace and click Load Model.</div></div>
    </div>
  </section>

  <section id="tab-profiler" class="panel">
    <div class="card">
      <h2>Model Profiler &amp; Pareto Frontier</h2>
      <div class="controls">
        <input type="text" id="prof-path" placeholder="Relative path to model-profiler run dir or JSON">
        <select id="prof-axis">
          <option value="auto">Auto X-Axis (Cost or Latency)</option>
          <option value="latency_p50_ms">Latency (p50 ms)</option>
          <option value="cost_per_item">Cost / Item ($)</option>
        </select>
        <button class="btn" id="btn-prof">Load Profile</button>
      </div>
      <div id="prof-output"><div class="muted">Enter a model-profiler run directory or JSON report path inside the workspace and click Load Profile.</div></div>
    </div>
  </section>

  <section id="tab-catalog" class="panel">
    <div class="card">
      <h2>IronTools Arsenal</h2>
      <div id="catalog-output"><div class="muted">Loading catalog...</div></div>
    </div>
  </section>
</main>

<script>
const WORKSPACE = {ws_label};
const VERSION = {ver_label};
let ALL_RUNS = [];

function escapeHtml(value) {{
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}}

async function apiGet(url) {{
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) {{
    throw new Error(data.error || ("HTTP " + res.status));
  }}
  return data;
}}

function statusClass(status) {{
  const s = String(status || "").toLowerCase();
  if (s === "success" || s === "ok" || s === "pass" || s === "achieved" || s === "consistent") return "ok";
  if (
    s === "failure" || s === "error" || s === "invalid" || s === "fail" ||
    s === "not_achieved" || s === "claimed_success_but_failed" || s === "overclaimed_partial"
  ) return "fail";
  return "warn";
}}

function setupTabs() {{
  document.querySelectorAll("nav button").forEach((btn) => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("nav button").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
    }});
  }});
}}

function renderRunList() {{
  const q = (document.getElementById("run-filter").value || "").toLowerCase();
  const list = document.getElementById("run-list");
  const filtered = ALL_RUNS.filter((r) =>
    (r.path || "").toLowerCase().includes(q) ||
    (r.run_id || "").toLowerCase().includes(q) ||
    (r.status || "").toLowerCase().includes(q) ||
    (r.goal || "").toLowerCase().includes(q)
  );
  if (!filtered.length) {{
    list.innerHTML = '<div class="muted">No IronTrace .jsonl runs found in workspace.</div>';
    return;
  }}
  list.innerHTML = filtered.map((r) => `
    <button class="run-item" data-path="${{escapeHtml(r.path)}}">
      <div class="title">${{escapeHtml(r.path)}}</div>
      <div class="sub">
        <span class="pill ${{statusClass(r.status)}}">${{escapeHtml(r.status)}}</span>
        <span>${{escapeHtml(r.events)}} events</span>
        <span>${{escapeHtml(r.llm_calls)}} llm</span>
        <span>${{escapeHtml(r.tool_calls)}} tools</span>
      </div>
    </button>
  `).join("");
  list.querySelectorAll(".run-item").forEach((el) => {{
    el.addEventListener("click", () => {{
      list.querySelectorAll(".run-item").forEach((x) => x.classList.remove("selected"));
      el.classList.add("selected");
      loadRun(el.dataset.path);
    }});
  }});
}}

function populateRunSelects() {{
  const opts = ALL_RUNS.map((r) => `<option value="${{escapeHtml(r.path)}}">${{escapeHtml(r.path)}} (${{escapeHtml(r.status)}})</option>`).join("");
  ["diff-a", "diff-b", "exc-path"].forEach((id) => {{
    const el = document.getElementById(id);
    el.innerHTML = opts || '<option value="">(no runs found)</option>';
  }});
  const verSel = document.getElementById("ver-trace");
  verSel.innerHTML = '<option value="">(no trace / spec only)</option>' + opts;
  if (ALL_RUNS.length >= 1) {{
    verSel.selectedIndex = 1;
  }}
  if (ALL_RUNS.length >= 2) {{
    document.getElementById("diff-b").selectedIndex = 1;
  }}
}}

async function loadRun(path) {{
  const box = document.getElementById("run-detail");
  box.innerHTML = '<div class="muted">Loading run...</div>';
  try {{
    const d = await apiGet("/api/run?path=" + encodeURIComponent(path));
    const val = d.validation || {{}};
    box.innerHTML = `
      <h2>${{escapeHtml(d.path)}}</h2>
      <div class="kpi-row">
        <div class="kpi"><div class="label">Status</div><div class="val">${{escapeHtml(d.status)}}</div></div>
        <div class="kpi"><div class="label">Events</div><div class="val">${{escapeHtml((d.events || []).length)}}</div></div>
        <div class="kpi"><div class="label">IronTrace</div><div class="val">${{val.ok ? "VALID" : "INVALID"}}</div></div>
        <div class="kpi"><div class="label">Errors</div><div class="val">${{escapeHtml((d.stats || {{}}).errors || 0)}}</div></div>
      </div>
      <div class="muted"><strong>Goal:</strong> ${{escapeHtml(d.goal || "-")}} &nbsp;|&nbsp; <strong>Run ID:</strong> ${{escapeHtml(d.run_id || "-")}}</div>
      <h3 style="margin-top:16px">Timeline</h3>
      <pre>${{escapeHtml(d.timeline || "")}}</pre>
    `;
  }} catch (err) {{
    box.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runDiff() {{
  const a = document.getElementById("diff-a").value;
  const b = document.getElementById("diff-b").value;
  const out = document.getElementById("diff-output");
  if (!a || !b) {{
    out.innerHTML = '<div class="muted">Select both runs first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Computing diff...</div>';
  try {{
    const d = await apiGet("/api/diff?a=" + encodeURIComponent(a) + "&b=" + encodeURIComponent(b));
    const st = d.status || {{}};
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Run A</div><div class="val">${{escapeHtml(st.a || "-")}}</div></div>
        <div class="kpi"><div class="label">Run B</div><div class="val">${{escapeHtml(st.b || "-")}}</div></div>
        <div class="kpi"><div class="label">Diff Entries</div><div class="val">${{escapeHtml((d.entries || []).length)}}</div></div>
      </div>
      <pre>${{escapeHtml(d.rendered || "")}}</pre>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runExceptions() {{
  const p = document.getElementById("exc-path").value;
  const out = document.getElementById("exc-output");
  if (!p) {{
    out.innerHTML = '<div class="muted">Select a run first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Analyzing exceptions...</div>';
  try {{
    const d = await apiGet("/api/exceptions?path=" + encodeURIComponent(p));
    if (!d.clusters || !d.clusters.length) {{
      out.innerHTML = '<div class="pill ok">No exceptions detected in this trace.</div>';
      return;
    }}
    out.innerHTML = `
      <div class="muted" style="margin-bottom:10px">${{escapeHtml(d.total_events)}} error event(s) grouped into ${{escapeHtml(d.clusters.length)}} cluster(s).</div>
      <table>
        <thead><tr><th>Type</th><th>Count</th><th>Template</th><th>Runbook</th></tr></thead>
        <tbody>
          ${{d.clusters.map((c) => `
            <tr>
              <td><code>${{escapeHtml(c.exc_type)}}</code></td>
              <td>${{escapeHtml(c.count)}}</td>
              <td>${{escapeHtml(c.template)}}</td>
              <td><strong>${{escapeHtml((c.runbook || {{}}).title || "-")}}</strong><br><span class="muted">${{escapeHtml((c.runbook || {{}}).summary || "")}}</span></td>
            </tr>
          `).join("")}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runWorkflows() {{
  const dir = document.getElementById("wf-dir").value || ".";
  const out = document.getElementById("wf-output");
  out.innerHTML = '<div class="muted">Analyzing LLM call sites...</div>';
  try {{
    const d = await apiGet("/api/workflows?dir=" + encodeURIComponent(dir));
    const sav = (d.totals || {{}}).saved || {{}};
    const bef = (d.totals || {{}}).before || {{}};
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Replaceable Sites</div><div class="val">${{escapeHtml(d.replaced_count)}} / ${{escapeHtml(d.site_count)}}</div></div>
        <div class="kpi"><div class="label">Calls Saved</div><div class="val">${{escapeHtml(sav.calls || 0)}} / ${{escapeHtml(bef.calls || 0)}}</div></div>
        <div class="kpi"><div class="label">Tokens Saved</div><div class="val">${{escapeHtml((sav.tokens_in || 0) + (sav.tokens_out || 0))}}</div></div>
        <div class="kpi"><div class="label">Cost Saved</div><div class="val">$${{escapeHtml(Number(sav.cost_usd || 0).toFixed(5))}}</div></div>
      </div>
      <table>
        <thead><tr><th>Site</th><th>Model</th><th>Examples</th><th>Decision</th><th>Reason</th></tr></thead>
        <tbody>
          ${{(d.sites || []).map((s) => `
            <tr>
              <td><code>${{escapeHtml(s.name)}}</code></td>
              <td>${{escapeHtml(s.model)}}</td>
              <td>${{escapeHtml(s.n_examples)}}</td>
              <td><span class="pill ${{s.decision === "replace" ? "ok" : "warn"}}">${{escapeHtml(s.decision)}}</span></td>
              <td>${{escapeHtml(s.reason)}}</td>
            </tr>
          `).join("") || '<tr><td colspan="5" class="muted">No LLM call sites found in directory.</td></tr>'}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runVerify() {{
  const trace = (document.getElementById("ver-trace").value || "").trim();
  const root = (document.getElementById("ver-root").value || ".").trim();
  const spec = (document.getElementById("ver-spec").value || "").trim();
  const out = document.getElementById("ver-output");
  if (!trace && !spec) {{
    out.innerHTML = '<div class="muted">Select a trace or provide a spec JSON path first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Verifying against workspace evidence...</div>';
  const qs = new URLSearchParams();
  if (trace) qs.set("trace", trace);
  if (root) qs.set("root", root);
  if (spec) qs.set("spec", spec);
  try {{
    const d = await apiGet("/api/verify?" + qs.toString());
    const checks = d.checks || [];
    const flags = d.flags || [];
    const claim = d.claim || null;
    const evs = d.evidence || [];
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Verdict</div><div class="val"><span class="pill ${{statusClass(d.verdict)}}">${{escapeHtml(d.verdict)}}</span></div></div>
        <div class="kpi"><div class="label">Status</div><div class="val">${{escapeHtml(d.status)}}</div></div>
        <div class="kpi"><div class="label">Discrepancy</div><div class="val"><span class="pill ${{d.discrepancy ? "fail" : "ok"}}">${{d.discrepancy ? "YES" : "NO"}}</span></div></div>
        <div class="kpi"><div class="label">Checks</div><div class="val">${{escapeHtml(checks.length)}}</div></div>
      </div>
      ${{claim ? `<div class="muted" style="margin-bottom:10px"><strong>Claim (${{escapeHtml(claim.status)}}):</strong> ${{escapeHtml(claim.text || "(none)")}}</div>` : ""}}
      ${{flags.length ? `<div style="margin-bottom:12px">${{flags.map((f) => `<div class="pill fail" style="margin:2px 4px 2px 0">${{escapeHtml(f)}}</div>`).join("")}}</div>` : ""}}
      <table>
        <thead><tr><th>Scope</th><th>Check</th><th>Type</th><th>Status</th><th>Message / Evidence</th></tr></thead>
        <tbody>
          ${{checks.map((c) => `
            <tr>
              <td><span class="pill">${{escapeHtml(c.scope)}}</span></td>
              <td><code>${{escapeHtml(c.id)}}</code></td>
              <td>${{escapeHtml(c.type)}}</td>
              <td><span class="pill ${{statusClass(c.status)}}">${{escapeHtml(c.status)}}</span></td>
              <td>${{escapeHtml(c.message || c.evidence || "-")}}</td>
            </tr>
          `).join("") || '<tr><td colspan="5" class="muted">No mechanical checks produced.</td></tr>'}}
        </tbody>
      </table>
      ${{evs.length ? `<h3 style="margin-top:14px">Evidence</h3><pre>${{escapeHtml(evs.map((e) => "[" + e.source + "] " + (e.detail || "")).join("\\n"))}}</pre>` : ""}}
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function runDecisions() {{
  const p = (document.getElementById("dec-path").value || "").trim();
  const out = document.getElementById("dec-output");
  if (!p) {{
    out.innerHTML = '<div class="muted">Enter a model JSON path inside the workspace first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Loading decision model...</div>';
  try {{
    const d = await apiGet("/api/decisions?path=" + encodeURIComponent(p));
    const cs = d.confidence_summary || {{}};
    const cov = cs.coverage != null ? (Number(cs.coverage) * 100).toFixed(1) + "%" : "-";
    const cvAcc = cs.cv_accuracy != null ? (Number(cs.cv_accuracy) * 100).toFixed(1) + "%" : "-";
    out.innerHTML = `
      <div class="kpi-row">
        <div class="kpi"><div class="label">Label</div><div class="val">${{escapeHtml(d.label)}}</div></div>
        <div class="kpi"><div class="label">Threshold</div><div class="val">${{escapeHtml(Number(d.threshold || 0).toFixed(3))}}</div></div>
        <div class="kpi"><div class="label">Coverage</div><div class="val">${{escapeHtml(cov)}}</div></div>
        <div class="kpi"><div class="label">CV Accuracy</div><div class="val">${{escapeHtml(cvAcc)}}</div></div>
        <div class="kpi"><div class="label">Rules (Auto / Esc)</div><div class="val">${{escapeHtml(cs.automated_rules || 0)}} / ${{escapeHtml(cs.escalated_rules || 0)}}</div></div>
      </div>
      <div class="muted" style="margin-bottom:10px">
        <strong>Classes:</strong> ${{(d.classes || []).map((c) => `<span class="pill">${{escapeHtml(c)}}</span>`).join(" ")}}
        &nbsp;|&nbsp;
        <strong>Features:</strong> ${{(d.features || []).map((f) => `<span class="pill">${{escapeHtml(f.name)}} (${{escapeHtml(f.kind)}})</span>`).join(" ")}}
      </div>
      <table>
        <thead><tr><th>Conditions</th><th>Decision</th><th>Confidence</th><th>n</th><th>Action</th></tr></thead>
        <tbody>
          ${{(d.rules || []).map((r) => `
            <tr>
              <td><code>${{escapeHtml((r.conditions || []).join(" AND ") || "ALWAYS")}}</code></td>
              <td><strong>${{escapeHtml(r.decision)}}</strong></td>
              <td>${{escapeHtml(Number(r.confidence || 0).toFixed(3))}}</td>
              <td>${{escapeHtml(r.n)}}</td>
              <td><span class="pill ${{r.escalate ? "warn" : "ok"}}">${{r.escalate ? "ESCALATE" : "AUTOMATE"}}</span></td>
            </tr>
          `).join("") || '<tr><td colspan="5" class="muted">No rules extracted.</td></tr>'}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

let LAST_PROFILER_DATA = null;

function renderParetoSvg(data, axisChoice) {{
  const models = data.models || [];
  if (!models.length) {{
    return '<div class="muted">No model points to chart.</div>';
  }}
  const xKey = axisChoice === "auto" ? (data.x_metric || "latency_p50_ms") : axisChoice;
  const xLabel = xKey === "cost_per_item" ? "Cost per Item ($)" : "Median Latency p50 (ms)";
  const paretoFlag = xKey === "cost_per_item" ? "pareto_cost" : "pareto_latency";
  const W = 760, H = 320, padL = 64, padR = 32, padT = 24, padB = 48;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const xs = models.map((m) => Number(m[xKey] || 0));
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const spanX = maxX > minX ? (maxX - minX) : (maxX > 0 ? maxX * 0.2 : 1.0);
  const xLo = Math.max(0, minX - spanX * 0.08);
  const xHi = maxX + spanX * 0.12;
  const sx = (v) => padL + ((v - xLo) / (xHi - xLo || 1)) * plotW;
  const sy = (acc) => padT + (1 - Math.max(0, Math.min(1, acc))) * plotH;

  const grid = [];
  for (let i = 0; i <= 4; i++) {{
    const frac = i / 4;
    const y = (padT + (1 - frac) * plotH).toFixed(1);
    grid.push(`<line x1="${{padL}}" y1="${{y}}" x2="${{W - padR}}" y2="${{y}}" stroke="#263248" stroke-width="1"/>`);
    grid.push(`<text x="${{padL - 8}}" y="${{(Number(y) + 4).toFixed(1)}}" fill="#8ea0bc" font-size="11" text-anchor="end">${{Math.round(frac * 100)}}%</text>`);
  }}
  for (let i = 0; i <= 4; i++) {{
    const frac = i / 4;
    const xv = xLo + frac * (xHi - xLo);
    const x = (padL + frac * plotW).toFixed(1);
    const lbl = xKey === "cost_per_item" ? ("$" + xv.toFixed(5)) : (xv.toFixed(0) + "ms");
    grid.push(`<line x1="${{x}}" y1="${{padT}}" x2="${{x}}" y2="${{padT + plotH}}" stroke="#1e293d" stroke-width="1"/>`);
    grid.push(`<text x="${{x}}" y="${{H - 22}}" fill="#8ea0bc" font-size="11" text-anchor="middle">${{escapeHtml(lbl)}}</text>`);
  }}

  const frontPts = models
    .filter((m) => m[paretoFlag])
    .slice()
    .sort((a, b) => Number(a[xKey] || 0) - Number(b[xKey] || 0));
  const poly = frontPts.length >= 2
    ? `<polyline fill="none" stroke="#ff8c1a" stroke-width="2" stroke-dasharray="5,4" points="${{frontPts.map((p) => sx(Number(p[xKey] || 0)).toFixed(1) + "," + sy(Number(p.accuracy || 0)).toFixed(1)).join(" ")}}"/>`
    : "";

  const dots = models.map((m) => {{
    const cx = sx(Number(m[xKey] || 0)).toFixed(1);
    const cy = sy(Number(m.accuracy || 0)).toFixed(1);
    const isP = Boolean(m[paretoFlag]);
    const fill = isP ? "#06d6a0" : "#4cc9f0";
    const stroke = isP ? "#ff8c1a" : "#0b0f17";
    const r = isP ? 6.5 : 5;
    const tip = `${{m.model}} | acc=${{(Number(m.accuracy || 0) * 100).toFixed(1)}}% | p50=${{Number(m.latency_p50_ms || 0).toFixed(1)}}ms | cost=$${{Number(m.cost_per_item || 0).toFixed(6)}}${{isP ? " [PARETO]" : ""}}`;
    return `<g><circle cx="${{cx}}" cy="${{cy}}" r="${{r}}" fill="${{fill}}" stroke="${{stroke}}" stroke-width="2"><title>${{escapeHtml(tip)}}</title></circle><text x="${{(Number(cx) + 9).toFixed(1)}}" y="${{(Number(cy) + 4).toFixed(1)}}" fill="#e6edf7" font-size="11">${{escapeHtml(m.model)}}</text></g>`;
  }}).join("");

  return `
    <svg viewBox="0 0 ${{W}} ${{H}}" width="100%" style="max-height:360px;background:#080c13;border:1px solid #263248;border-radius:8px;margin-bottom:14px" role="img" aria-label="Pareto frontier scatter chart">
      ${{grid.join("")}}
      ${{poly}}
      ${{dots}}
      <text x="${{padL + plotW / 2}}" y="${{H - 6}}" fill="#8ea0bc" font-size="12" text-anchor="middle">${{escapeHtml(xLabel)}} (lower is better)</text>
      <text x="16" y="${{padT + plotH / 2}}" fill="#8ea0bc" font-size="12" text-anchor="middle" transform="rotate(-90 16 ${{padT + plotH / 2}})">Accuracy (higher is better)</text>
    </svg>
  `;
}}

function renderProfilerView(d) {{
  const out = document.getElementById("prof-output");
  const axisChoice = document.getElementById("prof-axis").value || "auto";
  const xKey = axisChoice === "auto" ? (d.x_metric || "latency_p50_ms") : axisChoice;
  const paretoFlag = xKey === "cost_per_item" ? "pareto_cost" : "pareto_latency";
  const models = d.models || [];
  const topAcc = models.length ? Math.max(...models.map((m) => Number(m.accuracy || 0))) : 0;
  const frontCount = models.filter((m) => Boolean(m[paretoFlag])).length;
  out.innerHTML = `
    <div class="kpi-row">
      <div class="kpi"><div class="label">Models</div><div class="val">${{escapeHtml(models.length)}}</div></div>
      <div class="kpi"><div class="label">Categories</div><div class="val">${{escapeHtml((d.categories || []).length)}}</div></div>
      <div class="kpi"><div class="label">Pareto Frontier</div><div class="val">${{escapeHtml(frontCount)}}</div></div>
      <div class="kpi"><div class="label">Top Accuracy</div><div class="val">${{escapeHtml((topAcc * 100).toFixed(1))}}%</div></div>
    </div>
    ${{renderParetoSvg(d, axisChoice)}}
    <table>
      <thead><tr><th>Model</th><th>Accuracy</th><th>p50 Latency</th><th>p95 Latency</th><th>Cost / Item</th><th>Failure Rate</th><th>Pareto</th></tr></thead>
      <tbody>
        ${{models.map((m) => `
          <tr>
            <td><code>${{escapeHtml(m.model)}}</code></td>
            <td>${{escapeHtml((Number(m.accuracy || 0) * 100).toFixed(1))}}%</td>
            <td>${{escapeHtml(Number(m.latency_p50_ms || 0).toFixed(1))}} ms</td>
            <td>${{escapeHtml(Number(m.latency_p95_ms || 0).toFixed(1))}} ms</td>
            <td>$${{escapeHtml(Number(m.cost_per_item || 0).toFixed(6))}}</td>
            <td>${{escapeHtml((Number(m.failure_rate || 0) * 100).toFixed(1))}}%</td>
            <td><span class="pill ${{m[paretoFlag] ? "ok" : ""}}">${{m[paretoFlag] ? "PARETO" : "dominated"}}</span></td>
          </tr>
        `).join("")}}
      </tbody>
    </table>
  `;
}}

async function runProfiler() {{
  const p = (document.getElementById("prof-path").value || "").trim();
  const out = document.getElementById("prof-output");
  if (!p) {{
    out.innerHTML = '<div class="muted">Enter a model-profiler run directory or JSON file path first.</div>';
    return;
  }}
  out.innerHTML = '<div class="muted">Loading profiler metrics...</div>';
  try {{
    const d = await apiGet("/api/profiler?path=" + encodeURIComponent(p));
    LAST_PROFILER_DATA = d;
    renderProfilerView(d);
  }} catch (err) {{
    out.innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

async function init() {{
  document.getElementById("version-pill").textContent = "v" + VERSION;
  document.getElementById("workspace-label").textContent = WORKSPACE;
  setupTabs();
  document.getElementById("run-filter").addEventListener("input", renderRunList);
  document.getElementById("btn-diff").addEventListener("click", runDiff);
  document.getElementById("btn-verify").addEventListener("click", runVerify);
  document.getElementById("btn-exc").addEventListener("click", runExceptions);
  document.getElementById("btn-wf").addEventListener("click", runWorkflows);
  document.getElementById("btn-dec").addEventListener("click", runDecisions);
  document.getElementById("btn-prof").addEventListener("click", runProfiler);
  document.getElementById("prof-axis").addEventListener("change", () => {{
    if (LAST_PROFILER_DATA) renderProfilerView(LAST_PROFILER_DATA);
  }});

  try {{
    const health = await apiGet("/api/health");
    const hp = document.getElementById("health-pill");
    hp.textContent = health.tools_healthy + "/" + health.tools_total + " tools ready";
  }} catch (err) {{
    document.getElementById("health-pill").textContent = "health error";
  }}

  try {{
    const runsRes = await apiGet("/api/runs");
    ALL_RUNS = runsRes.runs || [];
    renderRunList();
    populateRunSelects();
    if (ALL_RUNS.length) {{
      loadRun(ALL_RUNS[0].path);
    }}
  }} catch (err) {{
    document.getElementById("run-list").innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}

  try {{
    const cat = await apiGet("/api/catalog");
    document.getElementById("catalog-output").innerHTML = `
      <table>
        <thead><tr><th>Stage</th><th>Tool</th><th>CLI</th><th>Status</th><th>Description</th></tr></thead>
        <tbody>
          ${{(cat.tools || []).map((t) => `
            <tr>
              <td><span class="pill ${{escapeHtml(t.stage)}}">${{escapeHtml(t.stage)}}</span></td>
              <td><strong>${{escapeHtml(t.title)}}</strong><br><span class="muted">${{escapeHtml(t.name)}}</span></td>
              <td><code>${{escapeHtml(t.cli_name)}}</code></td>
              <td><span class="pill ${{statusClass((t.health || {{}}).status)}}">${{escapeHtml((t.health || {{}}).status || "unknown")}}</span></td>
              <td>${{escapeHtml(t.description)}}</td>
            </tr>
          `).join("")}}
        </tbody>
      </table>
    `;
  }} catch (err) {{
    document.getElementById("catalog-output").innerHTML = `<div class="pill fail">${{escapeHtml(err.message)}}</div>`;
  }}
}}

init();
</script>
</body>
</html>
"""


class IronToolsHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding workspace configuration for clean lifecycle & testing."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        workspace: Path,
        *,
        quiet: bool = False,
    ) -> None:
        self.workspace = workspace.resolve()
        self.quiet = quiet
        super().__init__(server_address, IronToolsUIHandler)


class IronToolsUIHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the dashboard HTML and read-only IronTools JSON APIs."""

    server: IronToolsHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if not self.server.quiet:
            super().log_message(format, *args)

    def _send_security_headers(self, *, is_api: bool) -> None:
        self.send_header("Content-Security-Policy", _CSP_HEADER)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if is_api:
            self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: Any) -> None:
        body = (json.dumps(payload, default=str, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers(is_api=True)
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers(is_api=False)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)

        if route in ("/", "/index.html"):
            self._send_html(_build_dashboard_html(self.server.workspace))
            return

        try:
            if route == "/api/health":
                self._handle_health()
            elif route == "/api/catalog":
                self._handle_catalog()
            elif route == "/api/runs":
                self._handle_runs()
            elif route == "/api/run":
                self._handle_run(qs)
            elif route == "/api/diff":
                self._handle_diff(qs)
            elif route == "/api/exceptions":
                self._handle_exceptions(qs)
            elif route == "/api/workflows":
                self._handle_workflows(qs)
            elif route == "/api/verify":
                self._handle_verify(qs)
            elif route == "/api/decisions":
                self._handle_decisions(qs)
            elif route == "/api/profiler":
                self._handle_profiler(qs)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"not found: {route}"})
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except ToolUnavailableError as exc:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(exc).__name__}: {exc}"})

    def _param(self, qs: dict[str, list[str]], name: str, *, required: bool = True) -> str:
        vals = qs.get(name)
        if not vals or not vals[0].strip():
            if required:
                raise ValueError(f"missing required query parameter {name!r}")
            return ""
        return vals[0]

    def _handle_health(self) -> None:
        health = [check_tool_health(t) for t in TOOLS]
        healthy = sum(1 for h in health if h["status"] == "ok")
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "version": __version__,
                "workspace": str(self.server.workspace),
                "python": platform.python_version(),
                "tools_healthy": healthy,
                "tools_total": len(TOOLS),
            },
        )

    def _handle_catalog(self) -> None:
        self._send_json(
            HTTPStatus.OK,
            {
                "version": __version__,
                "stages": list(STAGES),
                "tools": [{**t.to_dict(), "health": check_tool_health(t)} for t in TOOLS],
            },
        )

    def _handle_runs(self) -> None:
        runs = _discover_runs(self.server.workspace)
        self._send_json(HTTPStatus.OK, {"workspace": str(self.server.workspace), "count": len(runs), "runs": runs})

    def _handle_run(self, qs: dict[str, list[str]]) -> None:
        raw_path = self._param(qs, "path", required=True)
        fpath = _resolve_workspace_path(self.server.workspace, raw_path)
        if not fpath.is_file():
            raise FileNotFoundError(f"run file not found: {raw_path}")
        fr = import_tool("flight-recorder")
        val = fr.validate_file(fpath)
        run = fr.load_run(fpath, tolerant=True)
        stats = fr.run_stats(run)
        timeline = fr.render_timeline(run, charset="ascii", color=False)
        self._send_json(
            HTTPStatus.OK,
            {
                "path": fpath.relative_to(self.server.workspace).as_posix(),
                "run_id": run.run_id,
                "goal": run.goal,
                "agent": run.agent,
                "status": run.status,
                "stats": stats,
                "validation": val.to_dict(),
                "timeline": timeline,
                "events": [e.to_dict() for e in run.events],
            },
        )

    def _handle_diff(self, qs: dict[str, list[str]]) -> None:
        raw_a = self._param(qs, "a", required=True)
        raw_b = self._param(qs, "b", required=True)
        path_a = _resolve_workspace_path(self.server.workspace, raw_a)
        path_b = _resolve_workspace_path(self.server.workspace, raw_b)
        if not path_a.is_file():
            raise FileNotFoundError(f"run file not found: {raw_a}")
        if not path_b.is_file():
            raise FileNotFoundError(f"run file not found: {raw_b}")
        fr = import_tool("flight-recorder")
        diff = fr.diff_runs(fr.load_run(path_a, tolerant=True), fr.load_run(path_b, tolerant=True))
        out = diff.to_dict()
        out["rendered"] = diff.render()
        self._send_json(HTTPStatus.OK, out)

    def _handle_exceptions(self, qs: dict[str, list[str]]) -> None:
        raw_path = self._param(qs, "path", required=True)
        fpath = _resolve_workspace_path(self.server.workspace, raw_path)
        if not fpath.is_file():
            raise FileNotFoundError(f"file not found: {raw_path}")
        ee = import_tool("exception-engine")
        events = ee.parse_file(fpath, fmt="auto")
        store = ee.Store(":memory:")
        try:
            store.add(events)
            clusters: list[dict[str, Any]] = []
            for c in store.clusters():
                cd = c.to_dict()
                cd["runbook"] = ee.build_runbook(c).to_dict()
                clusters.append(cd)
        finally:
            store.close()
        self._send_json(
            HTTPStatus.OK,
            {
                "path": fpath.relative_to(self.server.workspace).as_posix(),
                "total_events": len(events),
                "clusters": clusters,
            },
        )

    def _handle_workflows(self, qs: dict[str, list[str]]) -> None:
        raw_dir = self._param(qs, "dir", required=False) or "."
        ws_root = self.server.workspace.resolve()
        target = _resolve_workspace_path(ws_root, raw_dir)
        if not target.exists():
            raise FileNotFoundError(f"path not found: {raw_dir}")

        # Collect only workspace-confined .jsonl files (never follow symlinks escaping ws_root)
        confined_files: list[Path] = []
        if target.is_file():
            confined_files.append(target)
        else:
            for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                cur_dir = Path(dirpath)
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d not in _SKIP_DIRS and not (cur_dir / d).is_symlink()
                )
                for fname in sorted(filenames):
                    if not fname.endswith(".jsonl"):
                        continue
                    cand = cur_dir / fname
                    try:
                        resolved = cand.resolve()
                    except OSError:
                        continue
                    if resolved.is_relative_to(ws_root) and resolved.is_file():
                        confined_files.append(resolved)

        wd = import_tool("workflow-distiller")
        if confined_files:
            plan = wd.analyze(confined_files)
            totals = plan.totals().to_dict()
            sites_out = [
                {
                    "id": s.id,
                    "name": s.name,
                    "model": s.model,
                    "n_examples": s.n_examples,
                    "decision": s.decision,
                    "reason": s.reason,
                }
                for s in plan.sites
            ]
            traces_out = plan.traces
            site_count = len(plan.sites)
            replaced_count = len(plan.replaced)
            kept_count = len(plan.kept)
        else:
            totals = {
                "before": {"calls": 0, "tokens_in": 0, "tokens_out": 0, "latency_ms": 0.0, "cost_usd": 0.0},
                "after": {"calls": 0, "tokens_in": 0, "tokens_out": 0, "latency_ms": 0.0, "cost_usd": 0.0},
                "saved": {"calls": 0, "tokens_in": 0, "tokens_out": 0, "latency_ms": 0.0, "cost_usd": 0.0},
                "saved_per_1k_calls_usd": 0.0,
            }
            sites_out = []
            traces_out = []
            site_count = 0
            replaced_count = 0
            kept_count = 0

        self._send_json(
            HTTPStatus.OK,
            {
                "dir": target.relative_to(ws_root).as_posix() or ".",
                "traces": traces_out,
                "site_count": site_count,
                "replaced_count": replaced_count,
                "kept_count": kept_count,
                "totals": totals,
                "sites": sites_out,
            },
        )

    def _handle_verify(self, qs: dict[str, list[str]]) -> None:
        raw_trace = self._param(qs, "trace", required=False)
        raw_root = self._param(qs, "root", required=False)
        raw_spec = self._param(qs, "spec", required=False)
        raw_claim = self._param(qs, "claim", required=False)
        raw_objective = self._param(qs, "objective", required=False)

        if not any((raw_trace, raw_spec, raw_claim, raw_objective)):
            raise ValueError("provide at least one of 'trace', 'spec', 'claim', or 'objective'")
        if raw_spec and raw_objective:
            raise ValueError("specify either 'spec' or 'objective', not both")

        ws_root = self.server.workspace.resolve()
        root_path = _resolve_workspace_path(ws_root, raw_root) if raw_root else ws_root
        if not root_path.is_dir():
            raise FileNotFoundError(f"workspace root directory not found: {raw_root or '.'}")

        trace_path: Path | None = None
        if raw_trace:
            trace_path = _resolve_workspace_path(ws_root, raw_trace)
            if not trace_path.is_file():
                raise FileNotFoundError(f"trace file not found: {raw_trace}")

        spec_path: Path | None = None
        if raw_spec:
            spec_path = _resolve_workspace_path(ws_root, raw_spec)
            if not spec_path.is_file():
                raise FileNotFoundError(f"objective spec file not found: {raw_spec}")

        ov = import_tool("objective-verifier")
        ov_cc_mod = importlib.import_module("objective_verifier.crosscheck")

        obj_arg: Any = None
        if spec_path is not None:
            try:
                raw_spec_doc = json.loads(spec_path.read_text(encoding="utf-8-sig"))
            except ValueError as exc:
                raise ValueError(f"invalid objective spec {raw_spec}: {exc}") from exc
            spec_has_root = isinstance(raw_spec_doc, dict) and bool(raw_spec_doc.get("root"))
            effective_root: Path | None = root_path if raw_root else (None if spec_has_root else ws_root)
            try:
                obj_arg = ov.parse_objective(raw_spec_doc, base_dir=spec_path.parent, root=effective_root)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"invalid objective spec {raw_spec}: {exc}") from exc
            if trace_path is not None:
                obj_arg.vars.setdefault("trace", str(trace_path))
            _validate_objective_confinement(obj_arg, ws_root)
        elif raw_objective:
            compiled_obj = ov.compile_objective(
                raw_objective,
                trace=str(trace_path) if trace_path is not None else None,
                root=root_path,
            )
            obj_arg = compiled_obj.objective
            _validate_objective_confinement(obj_arg, ws_root)

        rel_trace = trace_path.relative_to(ws_root).as_posix() if trace_path is not None else None
        run_root = Path(obj_arg.root).resolve() if obj_arg is not None else root_path
        rel_root = run_root.relative_to(ws_root).as_posix() or "."
        rel_spec = spec_path.relative_to(ws_root).as_posix() if spec_path is not None else None

        if trace_path is not None or raw_claim:
            # Pre-check any claim-compiled paths so claims cannot probe outside workspace
            claim_preview_text = raw_claim or ""
            if trace_path is not None and not raw_claim:
                extracted_claim, _ = ov_cc_mod.claim_from_trace(trace_path)
                claim_preview_text = extracted_claim.text
            if claim_preview_text:
                pre_compiled = ov.compile_objective(
                    ov_cc_mod.claim_to_clauses(claim_preview_text),
                    trace=str(trace_path) if trace_path is not None else None,
                    root=run_root,
                )
                if pre_compiled.clauses:
                    _validate_objective_confinement(pre_compiled.objective, ws_root)

            cc = ov.cross_check(
                claim_text=raw_claim or None,
                trace=trace_path,
                objective=obj_arg,
                root=run_root,
                allow_python=False,
            )
            cc_dict = cc.to_dict()
            vr_dict = cc_dict.get("verification")
            cvr_dict = cc_dict.get("claim_verification")
            claim_dict = cc_dict.get("claim")
            checks, evidence = _flatten_verify_checks(vr_dict, cvr_dict, claim_dict)

            decided = vr_dict or cvr_dict
            verdict = decided["verdict"] if isinstance(decided, dict) and decided.get("verdict") else (
                "NOT_ACHIEVED" if cc.discrepancy else "INCONCLUSIVE"
            )
            if cc.discrepancy and verdict == "ACHIEVED":
                verdict = "NOT_ACHIEVED"
            passed = (not cc.discrepancy) and (verdict == "ACHIEVED")
            self._send_json(
                HTTPStatus.OK,
                {
                    "mode": "crosscheck",
                    "trace": rel_trace,
                    "root": rel_root,
                    "spec": rel_spec,
                    "verdict": verdict,
                    "passed": passed,
                    "status": cc.status,
                    "discrepancy": cc.discrepancy,
                    "claim": claim_dict,
                    "claims": [claim_dict] if claim_dict else [],
                    "flags": list(cc.flags),
                    "trace_warnings": list(cc.trace_warnings),
                    "unparsed_claims": list(cc.unparsed_claims),
                    "checks": checks,
                    "evidence": evidence,
                    "verification": vr_dict,
                    "claim_verification": cvr_dict,
                },
            )
            return

        vr = ov.verify(obj_arg, root=run_root, allow_python=False)
        vr_dict = vr.to_dict()
        checks, evidence = _flatten_verify_checks(vr_dict, None, None)
        self._send_json(
            HTTPStatus.OK,
            {
                "mode": "verify",
                "trace": rel_trace,
                "root": rel_root,
                "spec": rel_spec,
                "verdict": vr.verdict,
                "passed": vr.verdict == "ACHIEVED",
                "status": vr.verdict.lower(),
                "discrepancy": False,
                "claim": None,
                "claims": [],
                "flags": list(vr.reasons),
                "trace_warnings": [],
                "unparsed_claims": [],
                "checks": checks,
                "evidence": evidence,
                "verification": vr_dict,
                "claim_verification": None,
            },
        )

    def _handle_decisions(self, qs: dict[str, list[str]]) -> None:
        raw_path = self._param(qs, "path", required=True)
        ws_root = self.server.workspace.resolve()
        fpath = _resolve_workspace_path(ws_root, raw_path)
        if not fpath.is_file():
            raise FileNotFoundError(f"decision model file not found: {raw_path}")
        dd = import_tool("decision-distiller")
        try:
            model = dd.DecisionModel.load(fpath)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid decision-distiller model {raw_path}: {exc}") from exc
        rules = dd.extract_rules(model)
        metrics = model.metrics or {}
        cv = metrics.get("cv") or {}
        thresh = metrics.get("threshold") or {}
        automated_rules = sum(1 for r in rules if not r.escalate)
        escalated_rules = sum(1 for r in rules if r.escalate)
        confs = [r.confidence for r in rules]
        self._send_json(
            HTTPStatus.OK,
            {
                "path": fpath.relative_to(ws_root).as_posix(),
                "label": model.schema.label,
                "classes": list(model.classes),
                "threshold": model.threshold,
                "confidence_level": model.level,
                "features": [
                    {
                        "name": f.name,
                        "kind": f.kind,
                        "source": f.source,
                        "derived": f.derived,
                    }
                    for f in model.schema.features
                ],
                "confidence_summary": {
                    "threshold": model.threshold,
                    "confidence_level": model.level,
                    "coverage": thresh.get("coverage"),
                    "automated_accuracy": thresh.get("automated_accuracy"),
                    "cv_accuracy": cv.get("accuracy"),
                    "rows": metrics.get("rows"),
                    "total_rules": len(rules),
                    "automated_rules": automated_rules,
                    "escalated_rules": escalated_rules,
                    "min_confidence": min(confs, default=0.0),
                    "max_confidence": max(confs, default=0.0),
                    "mean_confidence": round(sum(confs) / len(confs), 6) if confs else 0.0,
                },
                "importance": metrics.get("importance") or {},
                "rules_text": dd.to_rules_text(model),
                "rules": [
                    {
                        "leaf_id": r.leaf_id,
                        "conditions": list(r.conditions),
                        "decision": r.decision,
                        "confidence": r.confidence,
                        "n": r.n,
                        "counts": dict(r.counts),
                        "escalate": r.escalate,
                        "text": r.text(),
                    }
                    for r in rules
                ],
            },
        )

    def _handle_profiler(self, qs: dict[str, list[str]]) -> None:
        raw_path = self._param(qs, "path", required=True)
        ws_root = self.server.workspace.resolve()
        target = _resolve_workspace_path(ws_root, raw_path)
        if not target.exists():
            raise FileNotFoundError(f"profiler path not found: {raw_path}")
        payload = _load_profiler_data(target, ws_root)
        self._send_json(HTTPStatus.OK, payload)


def create_server(
    workspace: str | Path = ".",
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    quiet: bool = False,
) -> IronToolsHTTPServer:
    """Create (without starting serve_forever) an ``IronToolsHTTPServer`` instance."""
    ws = Path(workspace).expanduser().resolve()
    if not ws.exists() or not ws.is_dir():
        raise ValueError(f"workspace directory does not exist: {workspace}")
    return IronToolsHTTPServer((host, port), ws, quiet=quiet)


def serve_ui(
    workspace: str | Path = ".",
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    """Run the local IronTools dashboard until interrupted."""
    server = create_server(workspace=workspace, host=host, port=port, quiet=False)
    bound_host, bound_port = server.server_address[:2]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"IronTools Dashboard serving {server.workspace} at {url}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
