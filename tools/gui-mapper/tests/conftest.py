from __future__ import annotations

import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def examples_dir(request: pytest.FixtureRequest) -> Path:
    # Resolved from the requesting test file, not this module: when several tools are collected in one
    # pytest session, same-named fixtures from sibling tools' conftest.py files can shadow each other.
    return Path(request.path).resolve().parents[1] / "examples"


@pytest.fixture
def load_example(examples_dir: Path):
    from gui_mapper.loader import load_tree

    def _load(name: str):
        return load_tree(examples_dir / name)

    return _load
