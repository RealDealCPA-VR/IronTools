from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pytest  # noqa: E402

EXAMPLES = ROOT / "examples"


@pytest.fixture
def examples_dir(request) -> Path:
    # Resolved from the requesting test file, not this module: when several tools are collected in one
    # pytest session, same-named fixtures from sibling tools' conftest.py files can shadow each other.
    return Path(request.path).resolve().parents[1] / "examples"
