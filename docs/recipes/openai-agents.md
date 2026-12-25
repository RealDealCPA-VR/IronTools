# Recipe: Instrumenting OpenAI Agents (and Anthropic / Gemini)

Record every LLM call, tool invocation, decision, and error from OpenAI, Anthropic, or Gemini
agents in two lines of Python—without adding any third-party observability SDK—then verify
outcomes, replay deterministically, and replace repetitive LLM calls with pure Python.

## 1. Two-line drop-in recording (`wrap_openai` + `@trace_tool`)

`flight_recorder` uses pure duck-typing wrappers (`wrap_openai`, `wrap_anthropic`, `wrap_gemini`,
`trace_tool`) so it works with any compatible SDK client with zero extra runtime dependencies:

```python
from openai import OpenAI
from flight_recorder import Recorder, trace_tool, wrap_openai

with Recorder(
    goal="Reconcile daily invoices and write summary.json",
    agent="billing-agent",
    inputs={"date": "2026-12-25"},
    path=".irontools/traces/billing-01.jsonl",
) as rec:
    client = wrap_openai(OpenAI(), rec)

    @trace_tool(rec)
    def fetch_invoices(date: str) -> list[dict]:
        return [{"id": "INV-101", "amount": 120.50}, {"id": "INV-102", "amount": 79.50}]

    invoices = fetch_invoices("2026-12-25")
    resp = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": f"Total these invoices: {invoices}"}],
    )
    rec.set_outcome(
        {"total": 200.0},
        summary="Created out/summary.json with 2 invoices totaling 200.00",
    )
```

> **Using Anthropic or Gemini?** Swap `wrap_openai(client, rec)` for `wrap_anthropic(client, rec)`
> (`client.messages.create`) or `wrap_gemini(client, rec)` (`client.models.generate_content`).
> Secrets matching common API key / bearer token patterns are redacted automatically before writing.

## 2. Zero-code offline import from existing API logs

Already have saved OpenAI, Anthropic, Gemini, OpenTelemetry GenAI (`otel`), or LangGraph logs?
Import them directly into valid [IronTrace v1](../IRONTRACE.md):

```bash
# Auto-detect format (otel | openai | anthropic | gemini | claude-code | langgraph)
irontools-flight-recorder import logs/openai_run.json --format auto -o .irontools/traces/imported.jsonl

# Explicit OpenAI format
irontools-flight-recorder import logs/chat_transcript.json --format openai -o .irontools/traces/openai-01.jsonl
```

## 3. Verify claims against real workspace evidence

Cross-check the agent's recorded summary and tool calls against actual files, databases, or
command outputs:

```bash
irontools verify-run .irontools/traces/billing-01.jsonl --root . --format text
```

To inspect what happened step-by-step or compare two runs:

```bash
irontools flight-recorder timeline .irontools/traces/billing-01.jsonl
irontools flight-recorder diff .irontools/traces/billing-01.jsonl .irontools/traces/billing-02.jsonl
```

## 4. Distill deterministic LLM calls with a live fallback

After collecting multiple runs, replace deterministic extraction, arithmetic, classification, and
formatting calls with generated Python while keeping a live stdlib HTTP LLM fallback for the
creative steps:

```bash
irontools optimize-traces .irontools/traces/ --out-dir build/
```

`optimize-traces` writes the distilled module to `build/distilled/distilled_workflow.py`. In your
agent, wrap the module with `DistilledLLM(fallback=...)` so only non-deterministic prompts hit
`openai://gpt-4o-mini` (read via `OPENAI_API_KEY` using Python's built-in `urllib.request`):

```python
from workflow_distiller import http_llm_provider
import build.distilled.distilled_workflow as wf

fallback = http_llm_provider("openai://gpt-4o-mini")
llm = wf.DistilledLLM(fallback=fallback)
answer = llm("Add 120.50 and 79.50")

# Or inspect routing directly without calling the fallback:
routed = wf.route("Add 120.50 and 79.50")
if routed.distilled:
    print(routed.site, routed.response)
```

## Next steps

- [Agent Cost & Context Optimization](cost-optimization.md)
- [GitHub Actions CI Verification](github-actions.md)
- [IronTrace v1 Specification](../IRONTRACE.md) & [JSON Schema](../irontrace.v1.schema.json)
