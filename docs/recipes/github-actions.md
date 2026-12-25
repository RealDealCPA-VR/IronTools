# Recipe: Agent & Code Verification in GitHub Actions

Use IronTools' reusable composite action ([`.github/actions/verify/action.yml`](../../.github/actions/verify/action.yml))
to gate pull requests on agent trace honesty, objective specs, import-cycle hygiene, and
statistical performance regressions—with native GitHub Job Summaries, SARIF 2.1.0 Code Scanning
uploads, and JUnit XML reports.

## 1. Verify an agent run + upload SARIF to Code Scanning

```yaml
name: Agent Verification

on:
  pull_request:

permissions:
  contents: read
  security-events: write  # required only if uploading SARIF to Code Scanning

jobs:
  verify-agent-run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Verify IronTrace run against workspace evidence
        id: irontools
        uses: RealDealCPA-VR/IronTools/.github/actions/verify@main
        with:
          mode: verify-run
          target: artifacts/agent-run.jsonl
          root: .
          format: github-summary
          sarif-file: reports/irontools.sarif

      - name: Upload SARIF findings to GitHub Code Scanning
        if: always()
        uses: github/codeql-action/upload-sarif@v3
        with:
          sarif_file: reports/irontools.sarif
```

The action automatically appends a formatted status summary to `$GITHUB_STEP_SUMMARY`, writes the
primary report to `${{ steps.irontools.outputs.report-path }}`, sets
`${{ steps.irontools.outputs.status }}` (`pass` or `fail`), and exits non-zero when verification
fails.

## 2. Supported action modes

| `mode` | What it runs | Example `target` |
|---|---|---|
| `verify-run` | Full pipeline: `objective-verifier` + `exception-engine` + `flight-recorder` validation | `runs/agent.jsonl` |
| `check-trace` | Cross-check an agent's recorded claims against workspace evidence | `runs/agent.jsonl` |
| `verify-spec` | Evaluate a declarative JSON objective specification (`20` check types) | `specs/release_ready.json` |
| `code-cycles` | Index a codebase and fail if Tarjan import cycles exist | `src/` |
| `experiment-gate` | Gate a single results file (`gate`), run an experiment spec once and gate its decision, or compare `baseline.results.json::candidate.results.json` for regressions (`compare --fail-on-regression`) | `bench/old.results.json::bench/new.results.json` |

### Action inputs reference

| Input | Default | Description |
|---|---|---|
| `mode` | `verify-run` | One of the 5 modes above |
| `target` | *(required)* | Trace file, spec JSON, repo dir, or experiment target |
| `root` | `.` | Workspace root for resolving relative paths |
| `format` | `github-summary` | `text`, `json`, `md`, `sarif`, `junit`, or `github-summary` |
| `sarif-file` | `""` | Optional path to also emit SARIF 2.1.0 |
| `python-version` | `3.12` | Python version for `actions/setup-python@v5` |
| `irontools-ref` | `""` | Optional pip spec (e.g. `irontools[all]` or `irontools[all]==0.1.0`); defaults to installing from the action repo |

## 3. Gate PRs on zero import cycles (`code-cycles`)

```yaml
      - name: Fail on new circular imports
        uses: RealDealCPA-VR/IronTools/.github/actions/verify@main
        with:
          mode: code-cycles
          target: src/
          format: github-summary
          sarif-file: reports/cycles.sarif
```

## 4. Gate performance & accuracy changes (`experiment-gate`)

Compare a PR's benchmark results against `main`'s baseline using Mann-Whitney U and Cliff's delta:

```yaml
      - name: Block statistically significant regressions
        uses: RealDealCPA-VR/IronTools/.github/actions/verify@main
        with:
          mode: experiment-gate
          target: benchmarks/baseline.results.json::benchmarks/pr.results.json
          format: github-summary
```

## 5. Emit JUnit XML directly from the CLI

Every CI-enabled command also supports `--format junit`, `--format sarif`, and
`--format github-summary` directly in custom workflows:

```bash
irontools verify-run runs/latest.jsonl --root . --format junit > test-results/irontools.xml
irontools-objective-verifier verify specs/release.json --format github-summary >> "$GITHUB_STEP_SUMMARY"
irontools-exception-engine clusters --format sarif > reports/exceptions.sarif
```

## Next steps

- [CLI, Exit Codes & Output Formats Standard](../CLI_STANDARD.md)
- [Claude Code MCP & Trace Verification](claude-code.md)
- [Reproducible Scale Benchmarks](../../benchmarks/README.md)
