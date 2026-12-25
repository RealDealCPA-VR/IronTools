"""Secret redaction applied to every event before it is written.

Two mechanisms work together:

* **value patterns** – regular expressions matched inside any string (API keys, bearer
  tokens, JWTs, private key blocks, ``password=...`` assignments, emails, ...);
* **key names** – dict keys that look sensitive (``password``, ``api_key``, ``token``,
  ``secret``, ``authorization`` ...) have their whole value replaced.

Redaction is pure and deterministic, so the replayer can apply the same redactor to live
arguments and compare them with what was recorded.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

MASK = "[REDACTED]"


@dataclass(frozen=True)
class Rule:
    """A named value-redaction rule. ``group`` selects the part of the match to mask."""

    name: str
    pattern: re.Pattern[str]
    group: int = 0

    def apply(self, text: str, mask: str) -> tuple[str, int]:
        count = 0

        def _sub(m: re.Match[str]) -> str:
            nonlocal count
            count += 1
            if self.group == 0:
                return f"[REDACTED:{self.name}]" if mask == MASK else mask
            start, end = m.span(self.group)
            s0 = m.start(0)
            whole = m.group(0)
            repl = f"[REDACTED:{self.name}]" if mask == MASK else mask
            return whole[: start - s0] + repl + whole[end - s0 :]

        return self.pattern.sub(_sub, text), count


def _r(name: str, pattern: str, group: int = 0, flags: int = 0) -> Rule:
    return Rule(name, re.compile(pattern, flags), group)


DEFAULT_RULES: tuple[Rule, ...] = (
    _r("private_key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    _r("anthropic_key", r"\bsk-ant-[A-Za-z0-9_\-]{16,}"),
    _r("openai_key", r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}"),
    _r("github_token", r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"),
    _r("aws_access_key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    _r("slack_token", r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"),
    _r("google_api_key", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    _r("stripe_key", r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),
    _r("jwt", r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    _r("bearer", r"(?i)\b(bearer|token)\s+((?=[A-Za-z_\-\.=~+/]*\d)[A-Za-z0-9_\-\.=~+/]{12,})", group=2),
    _r("basic_auth_url", r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:([^\s@/]+)@", group=1),
    _r(
        "password_assignment",
        r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)"
        r"(?:\s*[:=]\s*[\"']?|[\"']\s*:\s*[\"'])(?!\[REDACTED\b)([^\s\"',;&]{3,})",
        group=2,
    ),
)

EMAIL_RULE = _r("email", r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")

DEFAULT_SENSITIVE_KEYS: tuple[str, ...] = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "client_secret",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "auth_token",
    "token",
    "authorization",
    "cookie",
    "set-cookie",
    "private_key",
    "x-api-key",
    "session_id",
    "credentials",
)


def _norm_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


@dataclass
class Redactor:
    """Configurable, deterministic secret scrubber.

    Parameters
    ----------
    rules:
        value-pattern rules (defaults to :data:`DEFAULT_RULES`).
    redact_emails:
        also mask email addresses (off by default — emails are often legitimate data).
    sensitive_keys:
        dict keys whose values are always masked.
    extra_patterns:
        additional ``name -> regex`` value patterns.
    literals:
        exact secret strings to mask wherever they appear (e.g. values from ``os.environ``).
    enabled:
        set False to disable redaction entirely.
    """

    rules: tuple[Rule, ...] = DEFAULT_RULES
    redact_emails: bool = False
    sensitive_keys: Iterable[str] = DEFAULT_SENSITIVE_KEYS
    extra_patterns: dict[str, str] = field(default_factory=dict)
    literals: Iterable[str] = ()
    enabled: bool = True
    mask: str = MASK
    counts: dict[str, int] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        rules = list(self.rules)
        for name, pat in self.extra_patterns.items():
            rules.append(_r(name, pat))
        if self.redact_emails:
            rules.append(EMAIL_RULE)
        self._rules = tuple(rules)
        self._keys = {_norm_key(k) for k in self.sensitive_keys}
        lits = sorted({s for s in self.literals if s and len(s) >= 4}, key=len, reverse=True)
        self._literals = tuple(lits)

    @classmethod
    def disabled(cls) -> "Redactor":
        return cls(enabled=False)

    def is_sensitive_key(self, key: str) -> bool:
        k = _norm_key(key)
        if k in self._keys:
            return True
        # suffix match: "openai_api_key", "db_password", "github_token"
        return any(k.endswith("_" + s) for s in self._keys if len(s) >= 5)

    def redact_text(self, text: str) -> str:
        if not self.enabled or not text:
            return text
        for lit in self._literals:
            if lit in text:
                self.counts["literal"] = self.counts.get("literal", 0) + text.count(lit)
                text = text.replace(lit, "[REDACTED:literal]" if self.mask == MASK else self.mask)
        for rule in self._rules:
            text, n = rule.apply(text, self.mask)
            if n:
                self.counts[rule.name] = self.counts.get(rule.name, 0) + n
        return text

    def _redact_sensitive_value(self, value: Any, key_tag: str) -> Any:
        if value in (None, "", [], {}):
            return value
        if isinstance(value, dict):
            return {k: self._redact_sensitive_value(v, key_tag) for k, v in value.items()}
        if isinstance(value, list):
            return [self._redact_sensitive_value(v, key_tag) for v in value]
        self.counts[key_tag] = self.counts.get(key_tag, 0) + 1
        return self.mask

    def redact(self, value: Any) -> Any:
        """Return a redacted deep copy of a JSON-like value."""
        if not self.enabled:
            return value
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, v in value.items():
                if isinstance(k, str) and self.is_sensitive_key(k) and v not in (None, "", [], {}):
                    out[k] = self._redact_sensitive_value(v, "key:" + _norm_key(k))
                else:
                    out[k] = self.redact(v)
            return out
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        return value

    @property
    def total(self) -> int:
        return sum(self.counts.values())
