# IronTrace — the shared agent run format

IronTrace is a newline-delimited JSON (JSONL) format describing one agent run. The
**Agent Flight Recorder** produces it; the **Skill Compiler**, **Workflow Distiller**,
**Exception Engine**, **Objective Verifier** and **Context Optimizer** consume it.

One file = one run. Line 1 is a `run_start` event; the last line is a `run_end` event.

## Event envelope

Every line is a JSON object with these fields:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `v` | int | yes | Format version, currently `1` |
| `run_id` | str | yes | Stable id for the run |
| `seq` | int | yes | 0-based, strictly increasing within the run |
| `ts` | float | yes | Unix epoch seconds |
| `type` | str | yes | Event type (below) |
| `span_id` | str | no | Id of this step |
| `parent_id` | str | no | Id of the enclosing step |
| `data` | object | yes | Type-specific payload |

## Event types and `data` payloads

| `type` | `data` fields |
|---|---|
| `run_start` | `goal` (str), `agent` (str), `inputs` (object), `env` (object, optional) |
| `decision` | `thought` (str), `options` (list[str], optional), `chosen` (str, optional) |
| `llm_call` | `model` (str), `prompt` (str or list of messages), `response` (str), `tokens_in` (int), `tokens_out` (int), `latency_ms` (float), `temperature` (float, optional) |
| `tool_call` | `tool` (str), `args` (object), `call_id` (str) |
| `tool_result` | `call_id` (str), `ok` (bool), `output` (any), `error` (str, optional), `latency_ms` (float) |
| `state_change` | `key` (str), `before` (any), `after` (any) |
| `observation` | `source` (str), `content` (any) |
| `error` | `kind` (str), `message` (str), `traceback` (str, optional), `context` (object, optional) |
| `run_end` | `status` (`success` \| `failure` \| `aborted`), `outcome` (any), `summary` (str, optional) |

## Example

```jsonl
{"v":1,"run_id":"r1","seq":0,"ts":1766600000.0,"type":"run_start","data":{"goal":"Total the invoices in ./inv","agent":"demo","inputs":{"dir":"./inv"}}}
{"v":1,"run_id":"r1","seq":1,"ts":1766600000.1,"type":"tool_call","span_id":"s1","data":{"tool":"list_files","args":{"path":"./inv"},"call_id":"c1"}}
{"v":1,"run_id":"r1","seq":2,"ts":1766600000.2,"type":"tool_result","span_id":"s1","data":{"call_id":"c1","ok":true,"output":["a.json","b.json"],"latency_ms":3.1}}
{"v":1,"run_id":"r1","seq":3,"ts":1766600000.9,"type":"llm_call","data":{"model":"local-7b","prompt":"Sum 120.50 and 79.50","response":"200.00","tokens_in":12,"tokens_out":3,"latency_ms":640}}
{"v":1,"run_id":"r1","seq":4,"ts":1766600001.0,"type":"run_end","data":{"status":"success","outcome":{"total":200.0}}}
```

Consumers must ignore unknown fields and unknown event types, so the format can grow.
