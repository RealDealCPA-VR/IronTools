"""Secret masking for captured environment variables and run logs."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable, Mapping

SECRET_NAME_RE = re.compile(
    r"(pass(word|wd)?|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|credential|"
    r"auth|session|cookie|signature|salt|bearer|dsn|connection[_-]?string)",
    re.IGNORECASE,
)
SAFE_NAMES = {"PATH", "PATHEXT", "SSH_AUTH_SOCK", "SESSIONNAME", "DESKTOP_SESSION", "XDG_SESSION_TYPE", "XDG_SESSION_ID", "AUTHOR"}
SECRET_VALUE_RE = re.compile(
    r"^(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_\-]{16,}|(AKIA|ASIA)[A-Z0-9]{16}|"
    r"xox[abposr]-[A-Za-z0-9-]{10,}|glpat-[\w\-]{16,}|AIza[\w\-]{30,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})$"
)
URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^:/@\s]*):([^@/\s]+)@")

#: Environment variables captured by default (portable, non-machine-specific, useful for repro).
DEFAULT_ENV_ALLOW: tuple[str, ...] = (
    "LANG", "LC_*", "TZ", "PYTHON*", "VIRTUAL_ENV", "CONDA_DEFAULT_ENV", "PIP_*", "UV_*",
    "NODE_ENV", "NODE_OPTIONS", "NPM_CONFIG_*", "CI", "DJANGO_SETTINGS_MODULE", "FLASK_*",
    "JAVA_HOME", "GOPATH", "GOFLAGS", "CARGO_HOME", "RUSTUP_TOOLCHAIN", "DOTNET_*", "APP_*", "ENV", "ENVIRONMENT",
)


def is_secret(name: str, value: str) -> bool:
    if name.upper() in SAFE_NAMES:
        return bool(SECRET_VALUE_RE.match(value.strip()))
    return bool(SECRET_NAME_RE.search(name)) or bool(SECRET_VALUE_RE.match(value.strip()))


def mask(value: str) -> str:
    return f"****({len(value)} chars)" if value else value


def mask_url(value: str) -> str:
    """Mask embedded credentials in a URL (``scheme://user:pass@`` or ``scheme://secret_token@``)."""
    masked = URL_CRED_RE.sub(r"\1:****@", value)
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9+.\-]*://)([^:/@\s]+)@", masked)
    if m and SECRET_VALUE_RE.match(m.group(2)):
        masked = f"{m.group(1)}****@{masked[m.end():]}"
    return masked


def mask_env(name: str, value: str) -> str:
    if is_secret(name, value):
        return mask(value)
    return mask_url(value)


def select_env(environ: Mapping[str, str], allow: Iterable[str] = DEFAULT_ENV_ALLOW, mask_secrets: bool = True) -> dict[str, str]:
    """Pick variables whose names match any allow-list glob (case-insensitive) and mask secrets."""
    pats = [p.upper() for p in allow]
    out: dict[str, str] = {}
    for name in sorted(environ, key=str.upper):
        if any(fnmatch.fnmatchcase(name.upper(), p) for p in pats):
            v = environ[name]
            out[name] = mask_env(name, v) if mask_secrets else v
    return out


def mask_mapping(env: Mapping[str, str]) -> dict[str, str]:
    return {k: mask_env(k, v) for k, v in env.items()}
