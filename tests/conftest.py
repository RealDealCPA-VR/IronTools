"""Root pytest configuration for the unified ``irontools`` package."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


@pytest.fixture
def irontools_repo_root() -> Path:
    """Return the IronTools repository root path without colliding with tool fixtures."""
    return REPO_ROOT
