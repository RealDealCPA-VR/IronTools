---
name: label-open-issues-by-type-post
description: "Label open issues by type and post a summary"
version: 1.0.0
parameters:
  repo:
    type: "string"
    required: true
    description: "Run input 'repo'."
tools: ["list_issues", "llm", "add_label", "post_summary"]
quality: 0.975
---

# label-open-issues-by-type-post

Label open issues by type and post a summary

## When to use

Use this skill when asked to: *Label open issues by type and post a summary*. It replays a procedure that succeeded in 3 recorded run(s), with no LLM planning in between.

## Parameters

| name | type | required | description | examples |
|---|---|---|---|---|
| `repo` | string | yes | Run input 'repo'. | `"acme/api"`, `"acme/cli"`, `"acme/web"` |

## Procedure

1. Call `list_issues` with repo = `params.repo`, state = `"open"`; result `s1`.
2. For each `item` in `s1`:
   2.1. Ask the LLM with prompt = `"Classify this GitHub issue as bug, feature or question. Reply with one word.\nTitle: {item['title']}\nBody: {item['body']}"`; result `s2`.
   2.2. Call `add_label` with label = `s2`, number = `item['number']`, repo = `params.repo`; result `s3`.
3. Call `post_summary` with repo = `params.repo`, text = `"Labelled {len(s1)} issues: {join(L1.s2, ', ')}"`; result `s4`.

## Returns

`{labelled: len(s1), labels: L1.s2}`

## Usage

```python
from skill import run

result = run({"repo": "acme/api"}, tools={
    'list_issues': list_issues,
    'llm': llm,  # callable(prompt=...) -> str
    'add_label': add_label,
    'post_summary': post_summary,
})
```

## Provenance

- Source traces: `triage-api`, `triage-cli`, `triage-web`
- Quality: **0.975** (grade A); coverage 1.0, generality 1.0, consistency 1.0
- Compiled by IronTools Skill Compiler 0.1.0. Tests: `tests/skill_checks.py`.
