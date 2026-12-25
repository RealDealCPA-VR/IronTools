"""Environment Cloner — disposable, checkpointable replicas of project environments for
autonomous experimentation."""

from __future__ import annotations

__version__ = "0.1.0"

from .checkpoint import create_checkpoint, list_checkpoints, restore_checkpoint  # noqa: E402
from .clone import LINK_MODES, MaterializeStats, clone_file, create_clone, fork_clone, materialize_tree_stats  # noqa: E402
from .containers import generate_devcontainer, generate_dockerfile, write_container_files  # noqa: E402
from .diffing import apply_patch, apply_unified, diff_clone, make_patch  # noqa: E402
from .gitignore import IgnoreMatcher  # noqa: E402
from .lifecycle import destroy_clone, disk_usage, gc, inspect_clone, list_clones  # noqa: E402
from .manifest import capture_manifest, drift, load_manifest, save_manifest  # noqa: E402
from .runner import list_runs, run_in_clone  # noqa: E402
from .workspace import CloneMeta, Workspace  # noqa: E402

__all__ = [
    "CloneMeta",
    "IgnoreMatcher",
    "LINK_MODES",
    "MaterializeStats",
    "Workspace",
    "__version__",
    "apply_patch",
    "apply_unified",
    "capture_manifest",
    "clone_file",
    "create_checkpoint",
    "create_clone",
    "destroy_clone",
    "diff_clone",
    "disk_usage",
    "drift",
    "fork_clone",
    "gc",
    "generate_devcontainer",
    "generate_dockerfile",
    "inspect_clone",
    "list_checkpoints",
    "list_clones",
    "list_runs",
    "load_manifest",
    "make_patch",
    "materialize_tree_stats",
    "restore_checkpoint",
    "run_in_clone",
    "save_manifest",
    "write_container_files",
]
