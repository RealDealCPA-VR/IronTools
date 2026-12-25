from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


@pytest.fixture
def workdir():
    """A temporary directory that is always removed afterwards."""
    d = Path(tempfile.mkdtemp(prefix="co-test-"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(scope="session")
def project_dir():
    return ROOT / "examples" / "project"


@pytest.fixture(scope="session")
def project_chunks(project_dir):
    from context_optimizer import ContextOptimizer

    co = ContextOptimizer()
    return co.chunk(co.load([project_dir]))
