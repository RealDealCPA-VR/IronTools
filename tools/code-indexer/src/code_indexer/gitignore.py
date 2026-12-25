"""Self-contained ``.gitignore`` matcher (stdlib-only).

Supports standard ``gitignore(5)`` semantics:
- blank lines and ``#`` comments (``\\#`` escapes a literal hash)
- unescaped trailing whitespace stripped (``\\ `` preserves a literal space)
- ``!`` negation (``\\!`` escapes a literal bang); files under an ignored parent
  directory remain ignored
- trailing ``/`` restricts a rule to directories only
- leading or interior ``/`` anchors the pattern to the ``.gitignore`` directory;
  otherwise the pattern matches at any depth below that directory
- ``*``, ``?``, ``[a-z]``, ``[!abc]`` globs (never crossing ``/``)
- ``**/``, ``/**``, and ``/**/`` multi-segment wildcards
- root + nested ``.gitignore`` files (deeper files take precedence) and
  ``.git/info/exclude``
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


def translate_glob(pattern: str) -> str:
    """Translate a gitignore glob (without leading ``!`` or trailing ``/``) to a regex body."""
    out: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if c == "*":
            if pattern.startswith("**", i):
                at_start = i == 0
                after = pattern[i + 2: i + 3]
                prev_slash = i > 0 and pattern[i - 1] == "/"
                if (at_start or prev_slash) and after == "/":
                    out.append("(?:.*/)?")
                    i += 3
                    continue
                if (at_start or prev_slash) and i + 2 == n:
                    out.append(".*")
                    i += 2
                    continue
                out.append("[^/]*")
                i += 2
                while i < n and pattern[i] == "*":
                    i += 1
                continue
            out.append("[^/]*")
            i += 1
            continue
        if c == "?":
            out.append("[^/]")
            i += 1
            continue
        if c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
                i += 1
                continue
            body = pattern[i + 1: j]
            neg = body[:1] in ("!", "^")
            if neg:
                body = body[1:]
            body = body.replace("\\", "\\\\")
            # Character classes in gitignore must never match '/'
            out.append(f"(?!/)[{'^' if neg else ''}{body}]")
            i = j + 1
            continue
        out.append(re.escape(c))
        i += 1
    return "".join(out)


@dataclass(frozen=True)
class IgnoreRule:
    pattern: str
    regex: re.Pattern[str]
    negated: bool = False
    dir_only: bool = False
    base: str = ""
    source: str = ""

    def matches(self, rel: str, is_dir: bool) -> bool:
        if self.dir_only and not is_dir:
            return False
        if self.base:
            prefix = self.base + "/"
            if not rel.startswith(prefix):
                return False
            rel = rel[len(prefix):]
        return self.regex.match(rel) is not None


def parse_line(line: str, base: str = "", source: str = "") -> IgnoreRule | None:
    """Parse one ``.gitignore`` line into an :class:`IgnoreRule` (``None`` for blanks/comments)."""
    line = line.rstrip("\n").rstrip("\r")
    stripped = line.rstrip(" ")
    if len(line) > len(stripped):
        bs = len(stripped) - len(stripped.rstrip("\\"))
        if bs % 2 == 1:
            stripped += " "
    line = stripped
    if not line or line.startswith("#"):
        return None
    negated = False
    if line.startswith("!"):
        negated = True
        line = line[1:]
    elif line.startswith("\\!") or line.startswith("\\#"):
        line = line[1:]
    dir_only = False
    if line.endswith("/"):
        prefix = line[:-1]
        bs = len(prefix) - len(prefix.rstrip("\\"))
        if bs % 2 == 0:
            dir_only = True
            line = prefix.rstrip("/")
    if not line:
        return None
    anchored = "/" in line
    if line.startswith("/"):
        line = line[1:]
    if not line:
        return None
    body = translate_glob(line)
    try:
        regex = re.compile(("^" if anchored else "^(?:.*/)?") + body + "$", re.DOTALL)
    except re.error:
        return None
    return IgnoreRule(
        pattern=("!" if negated else "") + ("/" if anchored else "") + line + ("/" if dir_only else ""),
        regex=regex,
        negated=negated,
        dir_only=dir_only,
        base=base,
        source=source,
    )


def parse_lines(lines: Iterable[str], base: str = "", source: str = "") -> list[IgnoreRule]:
    rules: list[IgnoreRule] = []
    for ln in lines:
        r = parse_line(ln, base=base, source=source)
        if r is not None:
            rules.append(r)
    return rules


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []


@dataclass
class GitIgnoreMatcher:
    """Evaluates root, nested ``.gitignore``, and ``.git/info/exclude`` rules under *root*."""

    root: Path
    _rules_by_dir: dict[str, list[IgnoreRule]] = field(default_factory=dict, repr=False)
    _info_exclude: list[IgnoreRule] = field(default_factory=list, repr=False)
    _cache: dict[tuple[str, bool], bool] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        exclude = self.root / ".git" / "info" / "exclude"
        if exclude.is_file():
            self._info_exclude = parse_lines(_read_lines(exclude), base="", source=".git/info/exclude")

    def rules_for_dir(self, rel_dir: str) -> list[IgnoreRule]:
        if rel_dir not in self._rules_by_dir:
            gi = self.root / rel_dir / ".gitignore" if rel_dir else self.root / ".gitignore"
            if gi.is_file():
                src = f"{rel_dir}/.gitignore" if rel_dir else ".gitignore"
                self._rules_by_dir[rel_dir] = parse_lines(_read_lines(gi), base=rel_dir, source=src)
            else:
                self._rules_by_dir[rel_dir] = []
        return self._rules_by_dir[rel_dir]

    def _applicable(self, rel: str) -> list[IgnoreRule]:
        parts = rel.split("/")[:-1]
        rules = list(self._info_exclude)
        rules += self.rules_for_dir("")
        acc = ""
        for p in parts:
            acc = f"{acc}/{p}" if acc else p
            rules += self.rules_for_dir(acc)
        return rules

    def match(self, rel: str, is_dir: bool) -> IgnoreRule | None:
        last: IgnoreRule | None = None
        for rule in self._applicable(rel):
            if rule.matches(rel, is_dir):
                last = rule
        return last

    def _self_ignored(self, rel: str, is_dir: bool) -> bool:
        key = (rel, is_dir)
        if key not in self._cache:
            rule = self.match(rel, is_dir)
            self._cache[key] = bool(rule and not rule.negated)
        return self._cache[key]

    @staticmethod
    def _norm_rel(rel: str | os.PathLike[str]) -> str:
        s = str(rel).replace("\\", "/").strip("/")
        while s.startswith("./"):
            s = s[2:]
        return s

    def is_ignored(self, rel: str | os.PathLike[str], is_dir: bool | None = None) -> bool:
        """Return ``True`` if *rel* (relative to root) or any parent directory is ignored."""
        rel_s = self._norm_rel(rel)
        if not rel_s or rel_s == ".":
            return False
        if is_dir is None:
            is_dir = (self.root / rel_s).is_dir()
        parts = rel_s.split("/")
        for i in range(1, len(parts)):
            if self._self_ignored("/".join(parts[:i]), True):
                return True
        return self._self_ignored(rel_s, is_dir)


__all__ = ["GitIgnoreMatcher", "IgnoreRule", "parse_line", "parse_lines", "translate_glob"]
