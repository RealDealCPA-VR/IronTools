from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

SAMPLES = Path(__file__).resolve().parent / "samples"

import pytest  # noqa: E402


@pytest.fixture
def samples() -> Path:
    return SAMPLES


def read_sample(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")
