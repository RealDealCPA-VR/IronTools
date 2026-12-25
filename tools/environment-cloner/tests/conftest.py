from __future__ import annotations

import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture
def workspace(tmp_path):
    """A fresh, isolated workspace directory."""
    from environment_cloner.workspace import Workspace

    return Workspace(tmp_path / "ws")


@pytest.fixture
def project(tmp_path):
    """A small sample project with a .gitignore, nested ignore rules and a binary file."""
    root = tmp_path / "proj"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "build").mkdir()
    (root / "data").mkdir()
    (root / ".gitignore").write_text("build/\n*.log\n!keep.log\n/secret.txt\n", encoding="utf-8")
    (root / "src" / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    (root / "requirements.txt").write_text("requests>=2\n", encoding="utf-8")
    (root / "src" / "pkg" / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "src" / "pkg" / "core.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "src" / "scratch.tmp").write_text("tmp", encoding="utf-8")
    (root / "build" / "out.bin").write_bytes(b"\x00" * 10)
    (root / "app.log").write_text("log", encoding="utf-8")
    (root / "keep.log").write_text("keep", encoding="utf-8")
    (root / "secret.txt").write_text("s3cret", encoding="utf-8")
    (root / "data" / "blob.bin").write_bytes(bytes(range(256)))
    return root
