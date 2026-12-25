# Contributing to IronTools

Thank you for contributing to **IronTools**! Every contribution keeps the fifteen instruments sharp, zero-dependency, deterministic, and cross-platform.

Before opening a pull request, please read [CONVENTIONS.md](CONVENTIONS.md) and [docs/CLI_STANDARD.md](docs/CLI_STANDARD.md).

## Development Setup

Requirements: **Python 3.10+** and `git`.

```bash
git clone https://github.com/RealDealCPA-VR/IronTools.git
cd IronTools
python -m pip install pytest
```

IronTools packages have **zero runtime dependencies**. Do not add third-party packages to `[project].dependencies` in root `pyproject.toml` or any `tools/*/pyproject.toml`. Optional extras (such as `psutil`, `tree-sitter`, or `tiktoken`) must be imported lazily with graceful stdlib fallbacks.

## Running Tests

Run all 15 tool suites plus the root platform/conformance/schema suites in isolation:

```bash
python scripts/test_all.py
```

Target a specific tool or the root suite:

```bash
python scripts/test_all.py -k flight-recorder
python scripts/test_all.py -k root
```

Run both isolated suites and the combined single-session pytest suite (matching CI):

```bash
python scripts/test_all.py --combined
# or directly:
python -m pytest tools tests -q -p no:cacheprovider
```

## Typing, Linting & Code Quality

- **Python 3.10+ & PEP 561**: start every Python module with `from __future__ import annotations`, add type annotations on public APIs, and keep `py.typed` markers present in `src/irontools/` and every `tools/*/src/<pkg>/`.
- **Static checks (CI lint gate)**:
  ```bash
  python -m pip install ruff
  ruff check src tools tests scripts benchmarks --exclude "tools/*/examples" --select E9,F63,F7,F82
  ```
- **Version parity**:
  ```bash
  python scripts/verify_versions.py
  ```
- **Cross-platform hygiene**: use `pathlib`, `sys.executable`, explicit `encoding="utf-8"`, and **LF** (`\n`) line endings. Every test suite must pass on Linux, macOS, and Windows without network access.
- **IronTrace interoperability**: if you touch any trace producer, importer, or consumer, verify `tests/test_irontrace_conformance.py` passes with zero errors and zero warnings.

## Pull Request Checklist

1. Keep changes scoped and add unit + CLI/conformance tests covering new behavior or bug fixes.
2. Verify `python scripts/test_all.py --combined` passes cleanly.
3. Run the `ruff` check above and `python scripts/verify_versions.py`.
4. Update relevant `README.md`, `docs/`, or `CHANGELOG.md` entries when user-facing behavior changes.

## Release Process (`vX.Y.Z`)

IronTools ships 16 coordinated packages (`irontools` + 15 `irontools-*` sub-packages) from one repository tag:

1. **Bump versions consistently** across:
   - Root `pyproject.toml` (`version` and all `irontools-*>=X.Y.Z` optional dependencies) and `src/irontools/__init__.py` (`__version__`)
   - All 15 `tools/*/pyproject.toml` and `tools/*/src/<pkg>/__init__.py`
   - `CHANGELOG.md` (add `## [X.Y.Z] - YYYY-MM-DD`)
2. **Verify locally before tagging**:
   ```bash
   python scripts/verify_versions.py --tag vX.Y.Z
   python -m pip install --upgrade build twine "setuptools>=77" wheel
   python scripts/build_dists.py --ref vX.Y.Z --outdir dist --no-isolation --verify-contents --require-py-typed --require-license --sha256
   python -m twine check --strict dist/*.whl dist/*.tar.gz
   ```
   `scripts/build_dists.py` stages each package into a temp directory and rewrites relative Markdown/HTML asset and doc links to GitHub URLs pinned to `vX.Y.Z` without modifying the git worktree.
3. **Tag and push**:
   ```bash
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   git push origin vX.Y.Z
   ```
   Pushing `vX.Y.Z` triggers [`.github/workflows/release.yml`](.github/workflows/release.yml), which verifies version parity, builds and validates all 32 `.whl` + `.tar.gz` artifacts, smoke-tests wheels and sdists in clean virtualenvs, and creates/updates the GitHub Release with release notes extracted from `CHANGELOG.md` and `SHA256SUMS.txt`.

### Enabling PyPI OIDC Trusted Publishing (2-Step Setup)

By default, tag pushes build, verify, and publish the GitHub Release cleanly even before PyPI Trusted Publishers are registered. To enable automatic PyPI uploads with zero long-lived API tokens:

1. **Register Trusted Publishers on PyPI** (pending or existing) for all 16 distributions (`irontools` and the 15 `irontools-*` packages):
   - **Owner**: `RealDealCPA-VR`
   - **Repository**: `IronTools`
   - **Workflow name**: `release.yml`
   - **Environment name**: `pypi`
2. **Flip the repository variable in GitHub**:
   - Navigate to **Settings → Secrets and variables → Actions → Variables** and create `ENABLE_PYPI_PUBLISH` = `true` (or run the Release workflow manually via `workflow_dispatch` with `dry_run: false`).
   - Subsequent `v*` tag pushes publish the 15 `irontools-*` sub-packages first and the root `irontools` meta-package second via `pypa/gh-action-pypi-publish@release/v1` with `skip-existing: true`.
