"""Environment variable collector with secret masking."""

from __future__ import annotations

import os
import re

from ..masking import mask_env_value
from ..models import EnvironmentInfo, EnvVar, PathEntry
from .base import CollectContext, Collected


def collect_environment(ctx: CollectContext) -> Collected:
    env = ctx.env()
    pattern = ctx.options.get("env_filter")
    rx = re.compile(pattern, re.IGNORECASE) if pattern else None
    info = EnvironmentInfo()
    for name in sorted(env, key=str.upper):
        if rx and not rx.search(name):
            continue
        value = env[name]
        if ctx.mask_secrets:
            shown, masked = mask_env_value(name, value)
        else:
            shown, masked = value, False
        if masked:
            info.masked_count += 1
        info.variables.append(EnvVar(name=name, value=shown, masked=masked))
    path_value = next((v for k, v in env.items() if k.upper() == "PATH"), "")
    sep = ";" if ctx.is_windows else os.pathsep
    seen: set[str] = set()
    for entry in path_value.split(sep):
        entry = entry.strip()
        if not entry or entry in seen:
            continue
        seen.add(entry)
        info.path_entries.append(PathEntry(path=entry, exists=os.path.isdir(os.path.expandvars(entry))))
    return Collected(info, backend="os.environ")
