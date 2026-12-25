"""Stand-alone IronTrace reading and LLM-call collection."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .runtime import prompt_text


class TraceError(ValueError):
    pass


@dataclass
class LLMExample:
    """One observed LLM call."""

    run_id: str
    seq: int
    model: str
    prompt: str
    response: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    call_site: str | None = None  # explicit site name if the producer recorded one
    slots: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "seq": self.seq, "model": self.model, "prompt": self.prompt,
                "response": self.response, "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                "latency_ms": self.latency_ms, "slots": self.slots}


@dataclass
class TraceInfo:
    path: str
    run_id: str
    status: str
    n_llm: int


def read_events(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    events = []
    numbered = [(idx, ln) for idx, ln in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), start=1)
                if ln.strip()]
    for pos, (lineno, line) in enumerate(numbered):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            if pos == len(numbered) - 1:
                break  # crash-truncated tail
            raise TraceError(f"{p}: line {lineno}: invalid JSON ({exc.msg})") from exc
        if isinstance(obj, dict):
            events.append(obj)
    if not events:
        raise TraceError(f"{p}: no events")
    return events


def examples_from_events(events: Iterable[dict[str, Any]]) -> list[LLMExample]:
    out = []
    for ev in events:
        if ev.get("type") != "llm_call":
            continue
        raw_data = ev.get("data")
        if not isinstance(raw_data, dict):
            continue
        d = raw_data
        resp = d.get("response")
        if not isinstance(resp, str):
            resp = json.dumps(resp, ensure_ascii=False) if resp is not None else ""
        raw_site = d.get("call_site")
        site = raw_site.strip() if isinstance(raw_site, str) and raw_site.strip() else None
        raw_prompt = d.get("prompt")
        out.append(LLMExample(
            run_id=str(ev.get("run_id") or ""),
            seq=int(ev.get("seq") or 0),
            model=str(d.get("model") or "unknown"),
            prompt=prompt_text("" if raw_prompt is None else raw_prompt),
            response=resp,
            tokens_in=int(d.get("tokens_in") or 0),
            tokens_out=int(d.get("tokens_out") or 0),
            latency_ms=float(d.get("latency_ms") or 0.0),
            call_site=site,
        ))
    return out


def expand(paths: Iterable[str | Path]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out.extend(sorted(f for f in p.rglob("*.jsonl") if f.is_file()))
        else:
            out.append(p)
    return out


def collect(paths: Iterable[str | Path]) -> tuple[list[LLMExample], list[TraceInfo]]:
    """All llm_call examples from the given files/directories, in file then seq order."""
    examples: list[LLMExample] = []
    infos: list[TraceInfo] = []
    for p in expand(paths):
        events = read_events(p)
        ex = examples_from_events(events)
        end = next((ev for ev in reversed(events) if ev.get("type") == "run_end"), None)
        end_data = end.get("data") if isinstance(end, dict) and isinstance(end.get("data"), dict) else {}
        status = str(end_data.get("status") or "incomplete")
        infos.append(TraceInfo(p.as_posix(), str(events[0].get("run_id") or ""), status, len(ex)))
        examples.extend(ex)
    return examples, infos
