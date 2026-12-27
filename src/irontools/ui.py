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
from ._ui_html import (
    _build_dashboard_html as _build_dashboard_html,
    _safe_json_for_script as _safe_json_for_script,
)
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


def _rows_from_profiler_agg(
    agg: dict[tuple[str, str], Any],
    mp_metrics: Any,
    all_cat: str,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    categories = mp_metrics.categories_of(agg)
    overall_rows: list[dict[str, Any]] = []
    per_category: list[dict[str, Any]] = []
    for mname in mp_metrics.models_of(agg):
        om = agg.get((mname, all_cat))
        if om is not None:
            overall_rows.append(om.to_dict())
        for cat in categories:
            cm = agg.get((mname, cat))
            if cm is not None:
                per_category.append(cm.to_dict())
    return categories, overall_rows, per_category


def _mean_profiler_row(
    mname: str,
    items: list[dict[str, Any]],
    all_cat: str,
    *,
    from_routing: bool = False,
) -> dict[str, Any]:
    count = len(items)
    mean_acc = sum(_finite_float(x.get("accuracy")) for x in items) / count
    mean_lat50 = sum(_finite_float(x.get("latency_p50_ms")) for x in items) / count
    mean_cost = sum(_finite_float(x.get("cost_per_item")) for x in items) / count
    return {
        "model": mname,
        "category": all_cat,
        "n": count if from_routing else sum(int(x.get("n") or 1) for x in items),
        "accuracy": mean_acc,
        "acc_low": sum(_finite_float(x.get("acc_low")) for x in items) / count,
        "acc_high": sum(_finite_float(x.get("acc_high")) for x in items) / count,
        "latency_p50_ms": mean_lat50,
        "latency_p95_ms": mean_lat50 if from_routing else sum(_finite_float(x.get("latency_p95_ms")) for x in items) / count,
        "cost_per_item": mean_cost,
        "total_cost": sum(_finite_float(x.get("cost_per_item" if from_routing else "total_cost")) for x in items),
        "tokens_per_sec": 0.0 if from_routing else sum(_finite_float(x.get("tokens_per_sec")) for x in items) / count,
        "failure_rate": 0.0 if from_routing else sum(_finite_float(x.get("failure_rate")) for x in items) / count,
    }


def _load_profiler_dir(
    target: Path,
    ws_root: Path,
    mp: Any,
    mp_metrics: Any,
    mp_store: Any,
    all_cat: str,
) -> tuple[str, dict[str, Any], dict[str, Any] | None, list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    for fname in (mp_store.RESULTS_JSONL, mp_store.RESULTS_DB, mp_store.RUN_JSON):
        cand = target / fname
        if (cand.exists() or cand.is_symlink()) and not cand.resolve().is_relative_to(ws_root):
            raise PermissionError(f"profiler file escapes workspace boundary: {fname!r}")
    results = mp.load_results(target)
    try:
        raw_meta = mp_store.load_meta(target)
    except ValueError as exc:
        raise ValueError(f"invalid profiler run.json: {exc}") from exc
    if not isinstance(raw_meta, dict):
        raise ValueError("profiler run.json must be a JSON object")
    cfg = raw_meta.get("config")
    raw_seed = cfg.get("seed", 0) if isinstance(cfg, dict) else 0
    seed = raw_seed if isinstance(raw_seed, int) and not isinstance(raw_seed, bool) else 0
    agg = mp.aggregate(results, seed=seed, n_resamples=200)
    routing_dict = mp.build_routing_table(agg, results=results, seed=seed).to_dict()
    categories, overall_rows, per_category = _rows_from_profiler_agg(agg, mp_metrics, all_cat)
    return "directory", raw_meta, routing_dict, categories, overall_rows, per_category


def _load_profiler_jsonl(
    target: Path,
    mp: Any,
    mp_metrics: Any,
    all_cat: str,
) -> tuple[str, dict[str, Any], dict[str, Any] | None, list[str], list[dict[str, Any]], list[dict[str, Any]]]:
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
    categories, overall_rows, per_category = _rows_from_profiler_agg(agg, mp_metrics, all_cat)
    return "results_jsonl", {}, routing_dict, categories, overall_rows, per_category


def _parse_profiler_metrics_json(
    entries: list[Any],
    all_cat: str,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    overall_by_model: dict[str, dict[str, Any]] = {}
    cat_set: set[str] = set()
    by_model_cats: dict[str, list[dict[str, Any]]] = {}
    per_category: list[dict[str, Any]] = []
    for m in entries:
        if not isinstance(m, dict) or not m.get("model"):
            continue
        cat = str(m.get("category") or all_cat)
        if cat == all_cat:
            overall_by_model[str(m["model"])] = dict(m)
        else:
            cat_set.add(cat)
            per_category.append(dict(m))
            by_model_cats.setdefault(str(m["model"]), []).append(m)
    overall_rows = (
        [overall_by_model[k] for k in sorted(overall_by_model)]
        if overall_by_model
        else [_mean_profiler_row(mname, items, all_cat) for mname, items in sorted(by_model_cats.items())]
    )
    return sorted(cat_set), overall_rows, per_category


def _parse_profiler_routing_json(
    routes: dict[str, Any],
    all_cat: str,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    categories: list[str] = []
    per_category: list[dict[str, Any]] = []
    by_model: dict[str, list[dict[str, Any]]] = {}
    for cat, rinfo in sorted(routes.items()):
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
    overall_rows = [
        _mean_profiler_row(mname, items, all_cat, from_routing=True)
        for mname, items in sorted(by_model.items())
    ]
    return categories, overall_rows, per_category


def _parse_profiler_models_json(entries: list[Any], all_cat: str) -> list[dict[str, Any]]:
    overall_rows: list[dict[str, Any]] = []
    for entry in entries:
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
    return overall_rows


def _load_profiler_json(
    target: Path,
    all_cat: str,
) -> tuple[str, dict[str, Any], dict[str, Any] | None, list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        doc = json.loads(target.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"invalid JSON file: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError("model-profiler JSON root must be an object")
    meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    routing_dict = doc["routing"] if isinstance(doc.get("routing"), dict) else None

    if isinstance(doc.get("metrics"), list):
        categories, overall_rows, per_category = _parse_profiler_metrics_json(doc["metrics"], all_cat)
        return "report_json", meta, routing_dict, categories, overall_rows, per_category
    if isinstance(doc.get("routes"), dict):
        categories, overall_rows, per_category = _parse_profiler_routing_json(doc["routes"], all_cat)
        return "routing_json", meta, doc, categories, overall_rows, per_category
    if isinstance(doc.get("models"), list):
        return "models_json", meta, routing_dict, [], _parse_profiler_models_json(doc["models"], all_cat), []
    raise ValueError("unrecognized model-profiler JSON format (expected metrics, routes, or models)")


def _normalize_and_pareto(
    overall_rows: list[dict[str, Any]],
    mp: Any,
) -> tuple[list[dict[str, Any]], str, list[dict[str, Any]], list[dict[str, Any]]]:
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

    def _frontier_list(flag_key: str, sort_key: str) -> list[dict[str, Any]]:
        return sorted(
            [
                {
                    "model": m["model"],
                    "accuracy": m["accuracy"],
                    "latency_p50_ms": m["latency_p50_ms"],
                    "cost_per_item": m["cost_per_item"],
                    "pareto": True,
                }
                for m in normalized_models
                if m[flag_key]
            ],
            key=lambda p: (p[sort_key], -p["accuracy"], p["model"]),
        )

    return (
        normalized_models,
        x_metric,
        _frontier_list("pareto_latency", "latency_p50_ms"),
        _frontier_list("pareto_cost", "cost_per_item"),
    )


def _load_profiler_data(target: Path, ws_root: Path) -> dict[str, Any]:
    """Load model-profiler metrics from a run directory, results.jsonl, or JSON report/routing file."""
    mp = import_tool("model-profiler")
    mp_metrics = importlib.import_module("model_profiler.metrics")
    mp_store = importlib.import_module("model_profiler.store")
    all_cat = mp_metrics.ALL

    if target.is_dir():
        source_kind, meta, routing_dict, categories, overall_rows, per_category = _load_profiler_dir(
            target, ws_root, mp, mp_metrics, mp_store, all_cat
        )
    elif target.suffix.lower() == ".jsonl":
        source_kind, meta, routing_dict, categories, overall_rows, per_category = _load_profiler_jsonl(
            target, mp, mp_metrics, all_cat
        )
    else:
        source_kind, meta, routing_dict, categories, overall_rows, per_category = _load_profiler_json(
            target, all_cat
        )

    if not overall_rows:
        raise ValueError("no model metrics found in profiler artifact")

    normalized_models, x_metric, pareto_by_latency, pareto_by_cost = _normalize_and_pareto(overall_rows, mp)
    rel_path = target.relative_to(ws_root).as_posix() or "."
    return {
        "path": rel_path,
        "source_kind": source_kind,
        "meta": meta,
        "x_metric": x_metric,
        "categories": categories,
        "models": normalized_models,
        "per_category": per_category,
        "pareto_frontier": pareto_by_cost if x_metric == "cost_per_item" else pareto_by_latency,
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

    _NO_QS_ROUTES: dict[str, str] = {
        "/api/health": "_handle_health",
        "/api/catalog": "_handle_catalog",
        "/api/runs": "_handle_runs",
    }
    _QS_ROUTES: dict[str, str] = {
        "/api/run": "_handle_run",
        "/api/diff": "_handle_diff",
        "/api/exceptions": "_handle_exceptions",
        "/api/workflows": "_handle_workflows",
        "/api/verify": "_handle_verify",
        "/api/decisions": "_handle_decisions",
        "/api/profiler": "_handle_profiler",
    }

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)

        if route in ("/", "/index.html"):
            self._send_html(_build_dashboard_html(self.server.workspace))
            return

        try:
            if route in self._NO_QS_ROUTES:
                getattr(self, self._NO_QS_ROUTES[route])()
            elif route in self._QS_ROUTES:
                getattr(self, self._QS_ROUTES[route])(qs)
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

    @staticmethod
    def _load_confined_verify_objective(
        ov: Any,
        ws_root: Path,
        root_path: Path,
        raw_root: str,
        spec_path: Path | None,
        raw_spec: str,
        raw_objective: str,
        trace_path: Path | None,
    ) -> Any:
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
            return obj_arg
        if raw_objective:
            compiled_obj = ov.compile_objective(
                raw_objective,
                trace=str(trace_path) if trace_path is not None else None,
                root=root_path,
            )
            _validate_objective_confinement(compiled_obj.objective, ws_root)
            return compiled_obj.objective
        return None

    @staticmethod
    def _precheck_claim_confinement(
        ov: Any,
        ov_cc_mod: Any,
        ws_root: Path,
        run_root: Path,
        trace_path: Path | None,
        raw_claim: str,
    ) -> None:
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

        trace_path = _resolve_workspace_path(ws_root, raw_trace) if raw_trace else None
        if trace_path is not None and not trace_path.is_file():
            raise FileNotFoundError(f"trace file not found: {raw_trace}")

        spec_path = _resolve_workspace_path(ws_root, raw_spec) if raw_spec else None
        if spec_path is not None and not spec_path.is_file():
            raise FileNotFoundError(f"objective spec file not found: {raw_spec}")

        ov = import_tool("objective-verifier")
        ov_cc_mod = importlib.import_module("objective_verifier.crosscheck")
        obj_arg = self._load_confined_verify_objective(
            ov, ws_root, root_path, raw_root, spec_path, raw_spec, raw_objective, trace_path
        )

        rel_trace = trace_path.relative_to(ws_root).as_posix() if trace_path is not None else None
        run_root = Path(obj_arg.root).resolve() if obj_arg is not None else root_path
        rel_root = run_root.relative_to(ws_root).as_posix() or "."
        rel_spec = spec_path.relative_to(ws_root).as_posix() if spec_path is not None else None

        if trace_path is not None or raw_claim:
            self._precheck_claim_confinement(ov, ov_cc_mod, ws_root, run_root, trace_path, raw_claim)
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
