"""A self-contained implementation of git's ignore rules.

Supported (see ``gitignore(5)``):

* blank lines and ``#`` comments (``\\#`` escapes a literal hash)
* trailing whitespace is stripped unless escaped with a backslash
* ``!`` negation (``\\!`` escapes a literal bang); a file cannot be re-included if a parent
  directory is excluded
* trailing ``/`` → pattern only matches directories
* a ``/`` at the start or in the middle anchors the pattern to the ``.gitignore``'s directory;
  otherwise the pattern matches at any depth
* ``*``, ``?``, ``[a-z]``, ``[!abc]`` globs that never cross ``/``
* ``**/`` (any leading directories), ``/**`` (everything inside), ``/**/`` (zero or more dirs)
* nested ``.gitignore`` files — deeper files take precedence; ``.git/info/exclude``
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

#: Excludes applied in addition to .gitignore files unless disabled.
DEFAULT_EXCLUDES: tuple[str, ...] = (
    ".git/",
    ".hg/",
    ".svn/",
    "__pycache__/",
    "*.py[cod]",
    ".venv/",
    "venv/",
    ".tox/",
    ".nox/",
    ".mypy_cache/",
    ".pytest_cache/",
    ".ruff_cache/",
    "node_modules/",
    ".DS_Store",
    "Thumbs.db",
    ".irontools-clone.json",
)


def translate_glob(pattern: str) -> str:
    """Translate a gitignore glob (without leading ``!`` or trailing ``/``) into a regex body."""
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
                after = pattern[i + 2 : i + 3]
                prev_slash = i > 0 and pattern[i - 1] == "/"
                if (at_start or prev_slash) and after == "/":
                    out.append("(?:.*/)?")
                    i += 3
                    continue
                if (at_start or prev_slash) and i + 2 == n:
                    out.append(".*")
                    i += 2
                    continue
                # "**" in any other position behaves like "*"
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
                out.append(re.escape(c))  # unterminated class: literal '['
                i += 1
                continue
            body = pattern[i + 1 : j]
            neg = body[:1] in ("!", "^")
            if neg:
                body = body[1:]
            body = body.replace("\\", "\\\\")
            out.append(f"[{'^' if neg else ''}{body}]")
            i = j + 1
            continue
        out.append(re.escape(c))
        i += 1
    return "".join(out)


@dataclass
class IgnoreRule:
    pattern: str
    regex: re.Pattern[str]
    negated: bool = False
    dir_only: bool = False
    base: str = ""  # directory (posix, relative to root) the rule is relative to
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
    """Parse one gitignore line into a rule (``None`` for blanks/comments)."""
    line = line.rstrip("\n").rstrip("\r")
    # strip unescaped trailing spaces (odd trailing backslash escapes the first space)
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
    if line.endswith("/") and not line.endswith("\\/"):
        dir_only = True
        line = line.rstrip("/")
    if not line:
        return None
    anchored = "/" in line
    if line.startswith("/"):
        line = line[1:]
    body = translate_glob(line)
    regex = re.compile(("^" if anchored else "^(?:.*/)?") + body + "$", re.DOTALL)
    return IgnoreRule(pattern=("!" if negated else "") + line + ("/" if dir_only else ""), regex=regex, negated=negated,
                      dir_only=dir_only, base=base, source=source)


def parse_lines(lines: Iterable[str], base: str = "", source: str = "") -> list[IgnoreRule]:
    rules = []
    for ln in lines:
        r = parse_line(ln, base, source)
        if r is not None:
            rules.append(r)
    return rules


@dataclass
class IgnoreMatcher:
    """Decide which paths under *root* are ignored."""

    root: Path
    use_gitignore: bool = True
    defaults: tuple[str, ...] = DEFAULT_EXCLUDES
    extra: tuple[str, ...] = ()
    include_overrides: tuple[str, ...] = ()
    _rules_by_dir: dict[str, list[IgnoreRule]] = field(default_factory=dict, repr=False)
    _base_rules: list[IgnoreRule] = field(default_factory=list, repr=False)
    _cache: dict[tuple[str, bool], bool] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        self._base_rules = parse_lines(self.defaults, source="<defaults>")
        if self.use_gitignore:
            exclude = self.root / ".git" / "info" / "exclude"
            if exclude.is_file():
                self._base_rules += parse_lines(_read_lines(exclude), source=".git/info/exclude")
        self._extra_rules = parse_lines(self.extra, source="<extra>")
        self._override_rules = parse_lines(self.include_overrides, source="<include>")

    # ------------------------------------------------------------------ rule loading
    def rules_for_dir(self, rel_dir: str) -> list[IgnoreRule]:
        """Rules declared in ``<rel_dir>/.gitignore`` (cached)."""
        if rel_dir not in self._rules_by_dir:
            rules: list[IgnoreRule] = []
            if self.use_gitignore:
                gi = self.root / rel_dir / ".gitignore" if rel_dir else self.root / ".gitignore"
                if gi.is_file():
                    src = f"{rel_dir}/.gitignore" if rel_dir else ".gitignore"
                    rules = parse_lines(_read_lines(gi), base=rel_dir, source=src)
            self._rules_by_dir[rel_dir] = rules
        return self._rules_by_dir[rel_dir]

    def _applicable(self, rel: str) -> list[IgnoreRule]:
        parts = rel.split("/")[:-1]
        rules = list(self._base_rules)
        rules += self.rules_for_dir("")
        acc = ""
        for p in parts:
            acc = f"{acc}/{p}" if acc else p
            rules += self.rules_for_dir(acc)
        rules += self._extra_rules
        return rules

    # ------------------------------------------------------------------ matching
    def match(self, rel: str, is_dir: bool) -> IgnoreRule | None:
        """Return the last rule matching *rel* itself (ignoring parent directories)."""
        last = None
        for rule in self._applicable(rel):
            if rule.matches(rel, is_dir):
                last = rule
        for rule in self._override_rules:
            if rule.matches(rel, is_dir):
                return IgnoreRule(pattern="!" + rule.pattern, regex=rule.regex, negated=True, source="<include>")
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
        """Is *rel* (relative to root) ignored, either itself or via an ignored parent dir?"""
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

    def explain(self, rel: str, is_dir: bool | None = None) -> str:
        rel_s = self._norm_rel(rel)
        if not rel_s or rel_s == ".":
            return "not ignored: root directory"
        if is_dir is None:
            is_dir = (self.root / rel_s).is_dir()
        parts = rel_s.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if self._self_ignored(parent, True):
                r = self.match(parent, True)
                return f"ignored: parent {parent}/ matched {r.pattern!r} from {r.source}" if r else "ignored"
        r = self.match(rel_s, is_dir)
        if r is None:
            return "not ignored: no rule matched"
        verb = "not ignored" if r.negated else "ignored"
        return f"{verb}: {r.pattern!r} from {r.source}"

    # ------------------------------------------------------------------ walking
    def walk(self, follow_symlinks: bool = False) -> Iterator[str]:
        """Yield posix relative paths of all non-ignored files, pruning ignored directories."""
        root = str(self.root)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
            rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
            rel_dir = "" if rel_dir == "." else rel_dir
            keep = []
            for d in sorted(dirnames):
                rel = f"{rel_dir}/{d}" if rel_dir else d
                full = os.path.join(dirpath, d)
                if not follow_symlinks and os.path.islink(full):
                    continue
                if not self._self_ignored(rel, True):
                    keep.append(d)
            dirnames[:] = keep
            for f in sorted(filenames):
                rel = f"{rel_dir}/{f}" if rel_dir else f
                if not self._self_ignored(rel, False):
                    yield rel


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []
