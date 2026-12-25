"""Parsers for git plumbing output."""

from __future__ import annotations

from typing import Any

from ..models import CommitInfo

LOG_FORMAT = "%H%x1f%an%x1f%ae%x1f%aI%x1f%s"


def parse_porcelain_v2(text: str) -> dict[str, Any]:
    """Parse ``git status --porcelain=v2 --branch`` output."""
    res: dict[str, Any] = {
        "head": None,
        "branch": None,
        "detached": False,
        "upstream": None,
        "ahead": None,
        "behind": None,
        "staged": [],
        "unstaged": [],
        "untracked": [],
        "conflicted": [],
        "ignored": [],
    }
    for line in text.splitlines():
        if not line:
            continue
        if line.startswith("# branch.oid "):
            oid = line.split(" ", 2)[2]
            res["head"] = None if oid == "(initial)" else oid
        elif line.startswith("# branch.head "):
            head = line.split(" ", 2)[2]
            if head == "(detached)":
                res["detached"] = True
            else:
                res["branch"] = head
        elif line.startswith("# branch.upstream "):
            res["upstream"] = line.split(" ", 2)[2]
        elif line.startswith("# branch.ab "):
            parts = line.split()
            try:
                res["ahead"] = int(parts[2].lstrip("+"))
                res["behind"] = abs(int(parts[3]))
            except (IndexError, ValueError):
                pass
        elif line[0] in "12":
            # 1 XY sub mH mI mW hH hI path   |   2 XY sub mH mI mW hH hI Xscore path\torig
            nfields = 9 if line[0] == "1" else 10
            parts = line.split(" ", nfields - 1)
            if len(parts) < nfields:
                continue
            xy = parts[1]
            path = parts[-1].split("\t", 1)[0]
            if len(xy) >= 2:
                if xy[0] != ".":
                    res["staged"].append(path)
                if xy[1] != ".":
                    res["unstaged"].append(path)
        elif line.startswith("u "):
            parts = line.split(" ", 10)
            if len(parts) >= 11:
                res["conflicted"].append(parts[10])
        elif line.startswith("? "):
            res["untracked"].append(line[2:])
        elif line.startswith("! "):
            res["ignored"].append(line[2:])
    return res


def parse_log_record(text: str) -> CommitInfo | None:
    """Parse one ``git log -1 --format=LOG_FORMAT`` record."""
    line = text.strip("\r\n")
    if not line:
        return None
    parts = line.split("\x1f")
    if len(parts) < 5:
        return None
    return CommitInfo(sha=parts[0], author=parts[1], email=parts[2], date=parts[3], subject=parts[4])


def parse_remotes(text: str) -> dict[str, str]:
    """Parse ``git remote -v`` (fetch URLs)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and (len(parts) < 3 or parts[2] == "(fetch)"):
            out.setdefault(parts[0], parts[1])
    return out
