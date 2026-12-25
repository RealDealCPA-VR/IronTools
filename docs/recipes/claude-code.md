# Recipe: Using IronTools with Claude Code

Give Claude Code live structural visibility over your repo and environment via IronTools'
zero-dependency MCP server, then import Claude Code session transcripts into IronTrace to verify
claims, cluster failures, and distill repetitive work.

## 1. Install and initialize workspace

```bash
pip install "irontools[all]"
irontools init
irontools doctor
```

## 2. Connect IronTools as a native MCP server

Generate a ready-to-paste Claude Code MCP configuration:

```bash
irontools mcp config --client claude-code
```

Or add `.mcp.json` directly in your project root:

```json
{
  "mcpServers": {
    "irontools": {
      "command": "irontools",
      "args": ["mcp", "serve", "--workspace", "."]
    }
  }
}
```

Or register via the Claude Code CLI:

```bash
claude mcp add irontools -- irontools mcp serve --workspace .
```

Claude Code immediately gains 16 zero-dependency MCP tools backed by the IronTools suite:

- **Code & context:** `code_indexer_search`, `code_indexer_cycles`, `code_indexer_impact`, `context_optimizer_pack`
- **Verification & traces:** `flight_recorder_validate`, `flight_recorder_timeline`, `flight_recorder_diff`, `objective_verifier_check_trace`, `objective_verifier_verify`
- **Diagnostics & learning:** `irontools_doctor`, `state_inspector_snapshot`, `state_inspector_diff`, `exception_engine_analyze`, `workflow_distiller_analyze`, `knowledge_compiler_compile`, `gui_mapper_export_tools`

And two read-only MCP resources: `irontools://catalog` and `irontools://irontrace-spec`.

## 3. Import a Claude Code transcript into IronTrace v1

Convert any Claude Code (or Codex) JSONL session transcript into a validated
[IronTrace v1](../IRONTRACE.md) run with zero code changes:

```bash
irontools-flight-recorder import ~/.claude/projects/my-repo/session.jsonl \
  --format claude-code \
  -o .irontools/traces/session-01.jsonl

# Confirm 100% conformance against the IronTrace v1 spec (0 errors, 0 warnings)
irontools flight-recorder validate .irontools/traces/session-01.jsonl
```

## 4. Independently verify what the agent claimed it did

Catch hallucinated file writes, partial edits, or ignored tool errors by cross-checking the
imported trace against your actual workspace:

```bash
irontools verify-run .irontools/traces/session-01.jsonl \
  --root . \
  --format md
```

- Exits `0` if claims match workspace evidence and no hidden failures exist.
- Exits `1` if the agent claimed success while files, assertions, or tool results disagreed.

## 5. Distill repetitive calls & browse runs in the local Web UI

Once you have collected several successful runs in `.irontools/traces/`:

```bash
# Produce one unified ROI report (replaceable LLM calls, token/latency savings, compiled skills)
irontools optimize-traces .irontools/traces/ --out-dir .irontools/artifacts/

# Launch the zero-dep local dashboard to inspect timelines, diffs, exceptions & savings
irontools ui --dir .irontools
```

## Next steps

- [CLI & MCP Standard](../CLI_STANDARD.md)
- [GitHub Actions CI Verification](github-actions.md)
- [Agent Cost & Context Optimization](cost-optimization.md)
