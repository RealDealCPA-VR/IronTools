"""Deterministic demo agent used by ``record-demo``, the examples and the tests.

The "invoice agent" lists a directory of invoices in a simulated filesystem, asks a fake
LLM to extract each amount, asks it again to total them, and writes a report. Everything
(clock, ids, model) is deterministic, so the same scenario always produces the same
IronTrace bytes.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from .recorder import FakeClock, Recorder
from .trace import Run

DEMO_START = 1766600000.0

DEMO_FILES: dict[str, dict[str, Any]] = {
    "./inv": {
        "a.json": {"vendor": "Acme Corp", "invoice": "A-1001", "amount": "120.50", "currency": "USD"},
        "b.json": {"vendor": "Globex", "invoice": "G-77", "amount": "79.50", "currency": "USD"},
    },
    "./inv2": {
        "jan.json": {"vendor": "Initech", "invoice": "I-1", "amount": "300.00", "currency": "USD"},
        "feb.json": {"vendor": "Initech", "invoice": "I-2", "amount": "45.25", "currency": "USD"},
        "mar.json": {"vendor": "Umbrella", "invoice": "U-9", "amount": "12.75", "currency": "USD"},
    },
    "./bad": {
        "a.json": {"vendor": "Acme Corp", "invoice": "A-1002", "amount": "10.00", "currency": "USD"},
        "c.json": "{not valid json",
    },
}

SCENARIOS: dict[str, dict[str, Any]] = {
    "success": {"run_id": "demo-invoice-success", "inputs": {"dir": "./inv"}},
    "variant": {"run_id": "demo-invoice-variant", "inputs": {"dir": "./inv2"}},
    "failure": {"run_id": "demo-invoice-failure", "inputs": {"dir": "./bad"}},
}

GOAL = "Total the invoices in a directory and write a report"


class DemoWorld:
    """Simulated filesystem + fake LLM. Tool latencies advance the shared fake clock."""

    def __init__(self, files: dict[str, dict[str, Any]] | None = None, clock: FakeClock | None = None) -> None:
        self.files = json.loads(json.dumps(files if files is not None else DEMO_FILES))
        self.clock = clock or FakeClock(start=DEMO_START)
        self.written: dict[str, str] = {}

    # tools -----------------------------------------------------------------
    def list_files(self, path: str) -> list[str]:
        self.clock.advance(0.003)
        if path not in self.files:
            raise FileNotFoundError(f"no such directory: {path}")
        return sorted(self.files[path])

    def read_file(self, path: str) -> str:
        self.clock.advance(0.002)
        directory, _, name = path.rpartition("/")
        content = self.files.get(directory, {}).get(name)
        if content is None:
            raise FileNotFoundError(f"no such file: {path}")
        if isinstance(content, str):
            try:
                json.loads(content)
            except json.JSONDecodeError:
                raise ValueError(f"corrupt invoice file {name}") from None
            return content
        return json.dumps(content, sort_keys=True)

    def write_report(self, path: str, content: str) -> dict[str, Any]:
        self.clock.advance(0.004)
        self.written[path] = content
        return {"path": path, "bytes": len(content.encode("utf-8"))}

    # fake model --------------------------------------------------------------
    def llm(self, prompt: str, **_: Any) -> dict[str, Any]:
        """Answers the two prompt shapes the demo agent uses."""
        if prompt.startswith("Extract the invoice amount"):
            doc = json.loads(prompt.split("\n", 1)[1])
            text = str(doc["amount"])
        elif prompt.startswith("Add these amounts"):
            nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", prompt.split(":", 1)[1])]
            text = f"{sum(nums):.2f}"
        else:
            text = "I don't know."
        tin = max(1, len(prompt) // 4)
        tout = max(1, len(text) // 4)
        self.clock.advance(0.35 + 0.002 * tin)
        return {"text": text, "tokens_in": tin, "tokens_out": tout}


def _bind(rec: Recorder, world: DemoWorld) -> tuple[Callable[..., Any], ...]:
    return (
        rec.tool(world.list_files, name="list_files"),
        rec.tool(world.read_file, name="read_file"),
        rec.tool(world.write_report, name="write_report"),
        rec.wrap_llm(world.llm, model="demo-llm"),
    )


def _llm_text(value: Any) -> str:
    return value["text"] if isinstance(value, dict) else str(value)


def invoice_agent(rec: Recorder, inputs: dict[str, Any], world: DemoWorld | None = None) -> dict[str, Any]:
    """The demo agent. Signature follows the ``agent_fn(recorder, inputs)`` protocol."""
    world = world or DemoWorld()
    list_files, read_file, write_report, llm = _bind(rec, world)
    directory = inputs["dir"]
    # The config line contains a (fake) secret to demonstrate redaction.
    rec.observe("config", "loaded model config: api_key=" + "demo" * 6 + " endpoint=local")
    rec.decision("List the invoice directory before reading anything",
                 options=["list_files", "guess file names"], chosen="list_files")
    files = list_files(directory)
    rec.state("pending_files", files)
    amounts: list[float] = []
    with rec.span("extract_amounts", files=len(files)):
        for name in files:
            text = read_file(f"{directory}/{name}")
            amount = _llm_text(llm(f"Extract the invoice amount as a plain number from this JSON:\n{text}"))
            amounts.append(float(amount))
            rec.state("amounts", list(amounts))
    rec.decision("All amounts extracted; ask the model for the total", chosen="sum_with_llm")
    total = _llm_text(llm("Add these amounts and reply with the total only: "
                          + ", ".join(f"{a:.2f}" for a in amounts)))
    rec.observe("model", f"total={total}")
    receipt = write_report(f"{directory}/report.txt", f"Invoices: {len(files)}\nTotal: {total} USD\n")
    rec.state("report_written", receipt["path"])
    return {"total": float(total), "files": len(files), "report": receipt["path"]}


def invoice_agent_reversed(rec: Recorder, inputs: dict[str, Any], world: DemoWorld | None = None) -> dict[str, Any]:
    """A 'regressed' build of the agent that reads files in reverse order (for replay demos)."""
    world = world or DemoWorld()
    list_files, read_file, write_report, llm = _bind(rec, world)
    directory = inputs["dir"]
    files = list_files(directory)
    amounts = []
    for name in reversed(files):
        text = read_file(f"{directory}/{name}")
        amounts.append(float(_llm_text(llm(f"Extract the invoice amount as a plain number from this JSON:\n{text}"))))
    total = _llm_text(llm("Add these amounts and reply with the total only: "
                          + ", ".join(f"{a:.2f}" for a in amounts)))
    receipt = write_report(f"{directory}/report.txt", f"Invoices: {len(files)}\nTotal: {total} USD\n")
    return {"total": float(total), "files": len(files), "report": receipt["path"]}


def record_demo(scenario: str = "success", *, path: str | Path | None = None, store: Any = None) -> Run:
    """Record one demo scenario deterministically and return the run."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; choose from {sorted(SCENARIOS)}")
    spec = SCENARIOS[scenario]
    clock = FakeClock(start=DEMO_START, step=0.001)
    world = DemoWorld(clock=clock)
    rec = Recorder(
        goal=GOAL,
        agent="invoice-demo",
        inputs=spec["inputs"],
        path=path,
        store=store,
        run_id=spec["run_id"],
        clock=clock,
        deterministic=True,
        capture_env=False,
        env={"demo": True, "scenario": scenario},
        capture_tracebacks=False,
    )
    try:
        rec.run(lambda r, inp: invoice_agent(r, inp, world))
    except Exception:
        pass  # the failure is recorded in run_end
    return rec.to_run()
