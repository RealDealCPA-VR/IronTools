"""Normalization: message templating, stack signatures and stable fingerprints."""
from __future__ import annotations

import hashlib
import re
from typing import Iterable

from .models import ErrorEvent, Frame

DEFAULT_SIGNATURE_DEPTH = 5

# Order matters: the most specific patterns run first so that, e.g., the digits of a UUID
# are not replaced by <NUM> before the UUID pattern gets a chance to match.
_SUBSTITUTIONS: list[tuple[str, re.Pattern[str]]] = [
    ("<URL>", re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>)]+")),
    ("<EMAIL>", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    # Windows paths: C:\foo\bar or \\server\share
    ("<PATH>", re.compile(r"(?:\b[A-Za-z]:|\\\\[^\\\s'\"]+)(?:\\[^\\\s'\":*?<>|]+)+\\?")),
    # POSIX paths: at least two components, or one component with an extension
    ("<PATH>", re.compile(r"(?<![\w<>])(?:~|\.{1,2})?(?:/[\w.\-@+]+){2,}/?|(?<![\w<>/])/[\w\-]+\.\w+")),
    (
        "<TS>",
        re.compile(
            r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?\b"
        ),
    ),
    ("<TS>", re.compile(r"\b\d{4}-\d{2}-\d{2}\b")),
    ("<TS>", re.compile(r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b")),
    (
        "<UUID>",
        re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
    ),
    ("<IP>", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b")),
    ("<HEX>", re.compile(r"\b0x[0-9a-fA-F]+\b")),
    ("<HEX>", re.compile(r"\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{8,}\b")),
    # numbers, optionally followed by a unit suffix (30s, 512MB, 75%); "utf-8" style names are kept
    (
        "<NUM>",
        re.compile(
            r"(?<![\w<\-])[-+]?\d+(?:[.,]\d+)*(?:[eE][-+]?\d+)?"
            r"(?=(?:ms|us|ns|s|m|h|d|[kKMGT]i?B|%)?(?![\w>]))"
        ),
    ),
]

_WS = re.compile(r"\s+")
_PLACEHOLDERS = frozenset(p for p, _ in _SUBSTITUTIONS)
_PLACEHOLDER_RE = re.compile("(" + "|".join(re.escape(p) for p in sorted(_PLACEHOLDERS)) + ")")


def template_message(message: str, max_len: int = 500) -> str:
    """Replace variable parts of an error message with placeholders.

    >>> template_message("timeout after 30.5s connecting to 10.0.0.1:5432")
    'timeout after <NUM>s connecting to <IP>'
    """
    text = _WS.sub(" ", message.strip())
    for placeholder, pattern in _SUBSTITUTIONS:
        text = pattern.sub(placeholder, text)
    # Python 3.11 adds "Did you mean" suggestions that are already stable; keep them.
    if len(text) <= max_len:
        return text
    # Avoid slicing a placeholder in half (which would break template_to_regex).
    for m in _PLACEHOLDER_RE.finditer(text):
        if m.start() < max_len < m.end():
            return text[: m.end()]
    return text[:max_len]


_SITE_RE = re.compile(r"[\\/](?:site|dist)-packages[\\/]")
_LIB_RE = re.compile(
    r"[\\/]lib[\\/]python\d+(?:\.\d+)?[\\/]"
    r"|[\\/]python(?:\d+(?:\.\d+)*|[\\/]\d+(?:\.\d+)*(?:[\\/](?:x64|x86|arm64))?)[\\/]lib[\\/]",
    re.IGNORECASE,
)
_DRIVE_RE = re.compile(r"^[A-Za-z]:$")


def normalize_path(filename: str, keep: int = 2) -> str:
    """Make a frame filename machine-independent.

    Installed packages keep their import path (``requests/adapters.py``); stdlib files keep
    ``<stdlib>/name.py``; project files keep their last ``keep`` path components.
    """
    if not filename or filename.startswith("<"):
        return filename or "<unknown>"
    m = _SITE_RE.search(filename)
    if m:
        return filename[m.end():].replace("\\", "/")
    m = _LIB_RE.search(filename)
    if m:
        return "<stdlib>/" + filename[m.end():].replace("\\", "/")
    parts = [p for p in re.split(r"[\\/]+", filename) if p and not _DRIVE_RE.match(p)]
    if not parts:
        return "<unknown>"
    return "/".join(parts[-keep:])


def frame_module(frame: Frame) -> str:
    """A dotted module-ish name for a frame (``pkg/mod.py`` → ``pkg.mod``)."""
    if frame.module:
        return frame.module
    path = normalize_path(frame.filename)
    if path.startswith("<stdlib>/"):
        path = path[len("<stdlib>/"):]
    if path.endswith(".py"):
        path = path[:-3]
    if path.endswith("/__init__"):
        path = path[: -len("/__init__")]
    return path.replace("/", ".")


def is_library_frame(frame: Frame) -> bool:
    fn = frame.filename or ""
    return bool(_SITE_RE.search(fn) or _LIB_RE.search(fn) or fn.startswith("<frozen"))


def stack_signature(frames: Iterable[Frame], depth: int = DEFAULT_SIGNATURE_DEPTH) -> str:
    """Signature from the innermost ``depth`` frames, line numbers stripped."""
    fl = list(frames)
    top = fl[-depth:] if depth > 0 else fl
    return " | ".join(f"{frame_module(f)}:{f.function}" for f in reversed(top))


def compute_fingerprint(exc_type: str, template: str, signature: str, root_type: str = "") -> str:
    key = "\x1f".join([exc_type.rsplit(".", 1)[-1], template, signature, root_type.rsplit(".", 1)[-1]])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def annotate(event: ErrorEvent, depth: int = DEFAULT_SIGNATURE_DEPTH) -> ErrorEvent:
    """Fill ``template``, ``stack_signature`` and ``fingerprint`` on an event (in place)."""
    event.template = template_message(event.message)
    event.stack_signature = stack_signature(event.frames, depth)
    if not event.stack_signature:
        # No frames: fall back to whatever stable locator the source offers.
        hint = event.context.get("tool") or event.context.get("logger") or event.context.get("service") or ""
        event.stack_signature = f"<{hint}>" if hint else ""
    root = event.root_cause.exc_type if event.root_cause else ""
    event.fingerprint = compute_fingerprint(event.exc_type, event.template, event.stack_signature, root)
    return event


def template_to_regex(template: str) -> str:
    """Turn a message template back into a regex that matches the original messages."""
    pieces = _PLACEHOLDER_RE.split(template)
    out = []
    for p in pieces:
        if p in _PLACEHOLDERS:
            out.append(r".+?")
        else:
            out.append(re.escape(p).replace(r"\ ", r"\s+"))
    # Collapse adjacent wildcards
    rx = "".join(out)
    rx = re.sub(r"(?:\.\+\?){2,}", ".+?", rx)
    truncated = len(template) >= 500
    return r"^\s*" + rx + ("" if truncated else r"\s*$")
