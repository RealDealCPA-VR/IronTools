from __future__ import annotations

import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

SAMPLES = Path(__file__).resolve().parent / "samples"


@pytest.fixture
def sample():
    """Return a function reading a captured command-output sample by file name."""

    def _read(name: str) -> str:
        return (SAMPLES / name).read_text(encoding="utf-8")

    return _read
