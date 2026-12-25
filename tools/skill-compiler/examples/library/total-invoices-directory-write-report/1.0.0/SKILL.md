---
name: total-invoices-directory-write-report
description: "Total the invoices in a directory and write a report"
version: 1.0.0
parameters:
  dir:
    type: "string"
    required: true
    description: "Run input 'dir'."
tools: ["list_files", "read_file", "llm", "write_report"]
quality: 0.967
---

# total-invoices-directory-write-report

Total the invoices in a directory and write a report

## When to use

Use this skill when asked to: *Total the invoices in a directory and write a report*. It replays a procedure that succeeded in 2 recorded run(s), with no LLM planning in between.

## Parameters

| name | type | required | description | examples |
|---|---|---|---|---|
| `dir` | string | yes | Run input 'dir'. | `"./inv"`, `"./inv2"` |

## Procedure

1. Call `list_files` with path = `params.dir`; result `s1`. *Why: List the invoice directory before reading anything*
2. For each `item` in `s1`:
   2.1. Call `read_file` with path = `"{params.dir}/{item}"`; result `s2`.
   2.2. Ask the LLM with prompt = `"Extract the invoice amount as a plain number from this JSON:\n{s2}"`; result `s3`.
3. Ask the LLM with prompt = `"Add these amounts and reply with the total only: {join(L1.s3, ', ')}"`; result `s4`. *Why: All amounts extracted; ask the model for the total*
4. Call `write_report` with content = `"Invoices: {len(s1)}\nTotal: {s4} USD\n"`, path = `"{params.dir}/report.txt"`; result `s5`.

## Returns

`{files: len(s1), report: s5['path'], total: float(s4)}`

## Usage

```python
from skill import run

result = run({"dir": "./inv"}, tools={
    'list_files': list_files,
    'read_file': read_file,
    'llm': llm,  # callable(prompt=...) -> str
    'write_report': write_report,
})
```

## Provenance

- Source traces: `demo-invoice-success`, `demo-invoice-variant`
- Quality: **0.967** (grade A); coverage 1.0, generality 1.0, consistency 1.0
- Compiled by IronTools Skill Compiler 0.1.0. Tests: `tests/skill_checks.py`.
