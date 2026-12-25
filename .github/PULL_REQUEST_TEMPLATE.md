## Summary

<!-- Describe what this PR changes and why. Link any related issue (`Fixes #...`). -->

## Affected Component(s)

- [ ] Root `irontools` (CLI / MCP / pipelines / Web UI)
- [ ] Tool package(s) under `tools/` (list: `...`)
- [ ] IronTrace schema / conformance / benchmarks
- [ ] CI / release workflows / GitHub Action
- [ ] Documentation / community files

## Verification Checklist

- [ ] Zero third-party runtime dependencies added (optional extras remain lazily imported with stdlib fallback)
- [ ] `python scripts/test_all.py --combined` passes locally
- [ ] `ruff check src tools tests scripts benchmarks --exclude "tools/*/examples" --select E9,F63,F7,F82` passes with zero errors
- [ ] `python scripts/verify_versions.py` passes (required if any version or optional dependency changed)
- [ ] Cross-platform safe (Python 3.10+, explicit UTF-8 I/O, LF line endings, no network calls in tests)
- [ ] Tests and docs (`README.md`, `CHANGELOG.md`, `docs/`) updated where relevant
