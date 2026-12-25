"""Regenerate ``laptop.json`` and ``ci.json``: two deterministic manifests of the same project
captured on two different machines (a developer laptop and a CI runner), for ``drift``.

    python examples/manifests/make_manifests.py
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


FILES = {
    ".gitignore": "build/\n*.log\n",
    "README.md": "# inventory\n",
    "inventory/__init__.py": "from .stock import Stock\n",
    "inventory/stock.py": "class Stock: ...\n",
    "requirements.txt": "requests>=2.31\nrich>=13\n",
    "tests/stock_checks.py": "import unittest\n",
}


def files(overrides: dict[str, str] | None = None, drop: tuple[str, ...] = ()) -> list[dict]:
    data = {**FILES, **(overrides or {})}
    return [{"path": p, "size": len(t.encode()), "sha256": sha(t), "mode": 420} for p, t in sorted(data.items()) if p not in drop]


LAPTOP = {
    "schema": "irontools.environment-cloner/manifest",
    "version": 1,
    "created": 1767225600.0,
    "source": "/Users/dev/src/inventory",
    "os": {"system": "Darwin", "release": "24.1.0", "machine": "arm64", "platform": "darwin", "hostname": "dev-laptop"},
    "python": {"executable": "/Users/dev/src/inventory/.venv/bin/python", "version": "3.12.4", "implementation": "CPython",
               "prefix": "/Users/dev/src/inventory/.venv", "in_venv": True},
    "distributions": [
        {"name": "certifi", "version": "2024.7.4"},
        {"name": "charset-normalizer", "version": "3.3.2"},
        {"name": "idna", "version": "3.7"},
        {"name": "markdown-it-py", "version": "3.0.0"},
        {"name": "pip", "version": "24.1"},
        {"name": "requests", "version": "2.32.3"},
        {"name": "rich", "version": "13.7.1"},
        {"name": "urllib3", "version": "2.2.2"},
    ],
    "env": {"LANG": "en_US.UTF-8", "TZ": "Europe/Berlin", "APP_ENV": "dev", "APP_API_TOKEN": "****(32 chars)"},
    "git": {"is_repo": True, "head": "4f9c2d1e8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c3d", "branch": "feature/reorder", "dirty": True,
            "remote": "git@example.com:acme/inventory.git"},
    "excludes": {"gitignore": True, "defaults": [".git/", "__pycache__/", ".venv/"], "extra": []},
    "files": files({"inventory/stock.py": "class Stock:\n    def reorder(self): ...\n"}),
}
LAPTOP["totals"] = {"files": len(LAPTOP["files"]), "bytes": sum(f["size"] for f in LAPTOP["files"])}

CI = copy.deepcopy(LAPTOP)
CI.update({
    "source": "/home/runner/work/inventory",
    "os": {"system": "Linux", "release": "6.5.0-1025-azure", "machine": "x86_64", "platform": "linux", "hostname": "runner-7"},
    "python": {"executable": "/opt/hostedtoolcache/Python/3.11.9/x64/bin/python", "version": "3.11.9", "implementation": "CPython",
               "prefix": "/opt/hostedtoolcache/Python/3.11.9/x64", "in_venv": False},
    "env": {"LANG": "C.UTF-8", "CI": "true", "APP_ENV": "test"},
    "git": {"is_repo": True, "head": "0aa1bb2cc3dd4ee5ff6a7b8c9d0e1f2a3b4c5d6e", "branch": "main", "dirty": False,
            "remote": "https://example.com/acme/inventory.git"},
    "files": files(),
})
CI["distributions"] = [d if d["name"] != "requests" else {"name": "requests", "version": "2.31.0"}
                       for d in LAPTOP["distributions"] if d["name"] not in ("rich", "markdown-it-py")] + [{"name": "pytest", "version": "8.2.2"}]
CI["distributions"].sort(key=lambda d: d["name"])
CI["totals"] = {"files": len(CI["files"]), "bytes": sum(f["size"] for f in CI["files"])}


def main() -> None:
    for name, doc in (("laptop.json", LAPTOP), ("ci.json", CI)):
        (HERE / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {HERE / name}")


if __name__ == "__main__":
    main()
