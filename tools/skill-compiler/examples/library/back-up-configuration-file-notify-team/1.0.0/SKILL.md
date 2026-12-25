---
name: back-up-configuration-file-notify-team
description: "Back up a configuration file and notify the team"
version: 1.0.0
parameters:
  src:
    type: "string"
    required: true
    description: "Run input 'src'."
  dest_dir:
    type: "string"
    required: true
    description: "Run input 'dest_dir'."
  channel:
    type: "string"
    required: false
    description: "Run input 'channel'."
tools: ["read_file", "checksum", "write_file", "notify"]
quality: 0.95
---

# back-up-configuration-file-notify-team

Back up a configuration file and notify the team

## When to use

Use this skill when asked to: *Back up a configuration file and notify the team*. It replays a procedure that succeeded in 3 recorded run(s), with no LLM planning in between.

## Parameters

| name | type | required | description | examples |
|---|---|---|---|---|
| `src` | string | yes | Run input 'src'. | `"/etc/app/config.yaml"`, `"/etc/db/postgres.conf"`, `"/srv/web/nginx.conf"` |
| `dest_dir` | string | yes | Run input 'dest_dir'. | `"/backups/2026-12-01"`, `"/backups/2026-12-02"`, `"/mnt/archive/web"` |
| `channel` | string | no | Run input 'channel'. | `"#ops"`, `"#infra"` |

## Procedure

1. Call `read_file` with path = `params.src`; result `s1`. *Why: Read the source file first so the checksum matches what we copy*
2. Call `checksum` with content = `s1`; result `s2`.
3. Call `write_file` with content = `s1`, path = `"{params.dest_dir}/{basename(params.src)}"`; result `s3`.
4. Call `notify` with channel = `params.channel`, message = `"Backed up {params.src} to {s3['path']} ({s2})"`; result `s4`. *Why: A channel was given, so tell people where the backup is* *(only if `params.channel` is truthy)*

## Returns

`{backup: s3['path'], checksum: s2}`

## Usage

```python
from skill import run

result = run({"src": "/etc/app/config.yaml", "dest_dir": "/backups/2026-12-01"}, tools={
    'read_file': read_file,
    'checksum': checksum,
    'write_file': write_file,
    'notify': notify,
})
```

## Provenance

- Source traces: `backup-app-notify`, `backup-db-quiet`, `backup-web-notify`
- Quality: **0.95** (grade A); coverage 1.0, generality 1.0, consistency 0.75
- Compiled by IronTools Skill Compiler 0.1.0. Tests: `tests/skill_checks.py`.
