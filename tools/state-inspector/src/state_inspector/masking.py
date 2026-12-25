"""Secret detection and masking for environment variables and arbitrary strings."""

from __future__ import annotations

import re

MASK = "****"

SECRET_NAME_RE = re.compile(
    r"(pass(word|wd)?|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
    r"credential|auth|session|cookie|signature|salt|bearer|client[_-]?secret|"
    r"connection[_-]?string|conn[_-]?str|dsn|webhook|encryption[_-]?key|signing[_-]?key)",
    re.IGNORECASE,
)

# Names that look secret-ish but are known to be harmless.
SAFE_NAMES = {
    "PATH", "PATHEXT", "PSMODULEPATH", "PWD", "OLDPWD", "SESSIONNAME", "XDG_SESSION_TYPE", "XDG_SESSION_ID",
    "XDG_SESSION_CLASS", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION", "DBUS_SESSION_BUS_ADDRESS",
    "SSH_AUTH_SOCK", "GIT_ASKPASS", "SSH_ASKPASS", "SUDO_ASKPASS", "VSCODE_GIT_ASKPASS_MAIN",
    "VSCODE_GIT_ASKPASS_NODE", "VSCODE_GIT_ASKPASS_EXTRA_ARGS", "AUTHOR", "PASSWORD_STORE_DIR",
}

SECRET_VALUE_PATTERNS = [
    re.compile(r"^gh[pousr]_[A-Za-z0-9]{20,}$"),  # GitHub tokens
    re.compile(r"^github_pat_[A-Za-z0-9_]{20,}$"),
    re.compile(r"^sk-[A-Za-z0-9_\-]{16,}$"),  # OpenAI/Anthropic style keys
    re.compile(r"^(AKIA|ASIA)[A-Z0-9]{16}$"),  # AWS access key id
    re.compile(r"^xox[abposr]-[A-Za-z0-9-]{10,}$"),  # Slack
    re.compile(r"^eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}$"),  # JWT
    re.compile(r"^glpat-[A-Za-z0-9_\-]{16,}$"),  # GitLab
    re.compile(r"^AIza[0-9A-Za-z_\-]{30,}$"),  # Google API key
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]

URL_CREDENTIALS_RE = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)(?P<user>[^:/@\s]*):(?P<pw>[^@/\s]+)@")


def is_secret_name(name: str) -> bool:
    if name.upper() in SAFE_NAMES:
        return False
    return bool(SECRET_NAME_RE.search(name))


def is_secret_value(value: str) -> bool:
    v = value.strip()
    return any(p.search(v) for p in SECRET_VALUE_PATTERNS)


def mask_value(value: str) -> str:
    """Mask a secret value, keeping only a length hint."""
    if not value:
        return value
    return f"{MASK}({len(value)} chars)"


def mask_url_credentials(value: str) -> str:
    """Replace ``user:password@`` in URLs with ``user:****@``."""
    return URL_CREDENTIALS_RE.sub(lambda m: f"{m.group('scheme')}{m.group('user')}:{MASK}@", value)


def mask_env_value(name: str, value: str) -> tuple[str, bool]:
    """Return ``(display_value, masked)`` for an environment variable."""
    if is_secret_name(name) or is_secret_value(value):
        return mask_value(value), bool(value)
    cleaned = mask_url_credentials(value)
    if cleaned != value:
        return cleaned, True
    return value, False


INLINE_SECRET_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_\-]{16,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|xox[abposr]-[A-Za-z0-9-]{10,}|glpat-[A-Za-z0-9_\-]{16,}|"
    r"AIza[0-9A-Za-z_\-]{30,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})\b"
)


def mask_text(text: str) -> str:
    """Mask secrets embedded inside free text (command lines, error messages)."""
    text = mask_url_credentials(text)

    def repl(m: re.Match[str]) -> str:
        prefix = m.group(1)
        val = m.group(2)
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            return f"{prefix}{val[0]}{MASK}{val[-1]}"
        return f"{prefix}{MASK}"

    text = re.sub(
        r"(--?(?:password|passwd|token|api[-_]?key|secret)[= ]|(?:PASSWORD|TOKEN|SECRET|API_KEY)=)("
        r'"[^"]*"|\'[^\']*\'|[^\s\'"]+)',
        repl,
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"(\bBearer\s+)[^\s'\"]+", rf"\1{MASK}", text, flags=re.IGNORECASE)
    text = INLINE_SECRET_RE.sub(MASK, text)
    return text
