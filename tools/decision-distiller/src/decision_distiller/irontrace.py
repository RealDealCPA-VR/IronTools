"""Write predictions as an IronTrace run (docs/IRONTRACE.md) so the Flight Recorder,
Objective Verifier and Exception Engine can inspect automated decisions.

Each decided record becomes a ``decision`` event: ``thought`` holds the explanation path,
``options`` the possible decisions (plus ESCALATE_TO_HUMAN) and ``chosen`` the outcome.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

from ._runtime import is_missing
from .confidence import ESCALATE
from .model import DecisionModel, Prediction


def irontrace_events(model: DecisionModel, records: Sequence[dict[str, Any]], preds: Sequence[Prediction], *,
                     run_id: str | None = None, ts: float | None = None) -> list[dict[str, Any]]:
    if len(records) != len(preds):
        raise ValueError(f"records and preds length mismatch: {len(records)} vs {len(preds)}")
    run_id = run_id or f"dd-{uuid.uuid4().hex[:12]}"
    t0 = time.time() if ts is None else ts
    events: list[dict[str, Any]] = []
    options = [c for c in model.classes if c != ESCALATE] + [ESCALATE]

    def add(type_: str, data: dict[str, Any], span: str | None = None) -> None:
        ev: dict[str, Any] = {"v": 1, "run_id": run_id, "seq": len(events), "ts": round(t0 + len(events) * 1e-3, 6),
                              "type": type_, "data": data}
        if span:
            ev["span_id"] = span
        events.append(ev)

    add("run_start", {"goal": f"Decide '{model.schema.label}' for {len(records)} record(s)",
                      "agent": "irontools-decision-distiller",
                      "inputs": {"records": len(records), "threshold": model.threshold, "classes": model.classes}})
    for i, (rec, p) in enumerate(zip(records, preds)):
        rid = rec.get(model.schema.id) if model.schema.id else None
        thought = (f"IF {' AND '.join(p.path) or 'ALWAYS'} THEN {p.suggested} (confidence {p.confidence:.3f}, "
                   f"threshold {p.threshold:.3f}, leaf n={p.leaf_n})")
        add("decision", {"thought": thought, "options": list(options), "chosen": p.decision,
                         "record_id": str(rid).strip() if not is_missing(rid) else str(i), "confidence": p.confidence,
                         "suggested": p.suggested, "escalated": p.escalated}, span=f"d{i}")
    escalated = sum(1 for p in preds if p.escalated)
    add("run_end", {"status": "success", "outcome": {"decided": len(preds) - escalated, "escalated": escalated},
                    "summary": f"{len(preds) - escalated} automated, {escalated} escalated to a human"})
    return events


def write_irontrace(path: str | Path, events: Sequence[dict[str, Any]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
