from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
EXAMPLES = ROOT / "examples"


@pytest.fixture
def workdir():
    """A temporary directory that is always removed afterwards."""
    d = Path(tempfile.mkdtemp(prefix="ci-test-"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def examples_copy(workdir):
    """A private, writable copy of the example repositories."""
    dst = workdir / "examples"
    shutil.copytree(EXAMPLES, dst, ignore=shutil.ignore_patterns("__pycache__", "*.db"))
    return dst


@pytest.fixture
def example_index(workdir):
    from code_indexer import CodeIndex

    idx = CodeIndex(workdir / "index.db")
    idx.index([EXAMPLES / "inventory_py", EXAMPLES / "storefront_ts"])
    try:
        yield idx
    finally:
        idx.close()


@pytest.fixture
def make_repo(workdir):
    """``make_repo(name, {relpath: text})`` writes a small repository under the work dir."""

    def make(name: str, files: dict[str, str]) -> Path:
        root = workdir / name
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return root

    return make
