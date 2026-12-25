"""Git repository state collector."""

from __future__ import annotations

from ..masking import mask_url_credentials
from ..models import GitState
from ..parsers.git import LOG_FORMAT, parse_log_record, parse_porcelain_v2, parse_remotes
from .base import CollectContext, Collected


def git_state(ctx: CollectContext) -> tuple[GitState, list[str]]:
    warnings: list[str] = []
    cwd = str(ctx.root)
    r = ctx.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"])
    if r.error and "FileNotFoundError" in r.error:
        warnings.append("git executable not found")
        return GitState(is_repo=False), warnings
    if not r.ok:
        return GitState(is_repo=False), warnings
    st = GitState(is_repo=True, root=r.stdout.strip() or None)
    r = ctx.run(["git", "-C", cwd, "status", "--porcelain=v2", "--branch"])
    if r.ok:
        p = parse_porcelain_v2(r.stdout)
        st.head, st.branch, st.detached = p["head"], p["branch"], p["detached"]
        st.upstream, st.ahead, st.behind = p["upstream"], p["ahead"], p["behind"]
        st.staged, st.unstaged, st.untracked, st.conflicted = p["staged"], p["unstaged"], p["untracked"], p["conflicted"]
        st.dirty = bool(st.staged or st.unstaged or st.untracked or st.conflicted)
    else:
        warnings.append(f"git status failed: {r.error or r.stderr.strip()[:200]}")
    r = ctx.run(["git", "-C", cwd, "log", "-1", f"--format={LOG_FORMAT}"])
    if r.ok:
        st.last_commit = parse_log_record(r.stdout)
    r = ctx.run(["git", "-C", cwd, "remote", "-v"])
    if r.ok:
        remotes = parse_remotes(r.stdout)
        if ctx.mask_secrets:
            remotes = {k: mask_url_credentials(v) for k, v in remotes.items()}
        st.remotes = remotes
    r = ctx.run(["git", "-C", cwd, "stash", "list"])
    if r.ok:
        st.stash_count = len([ln for ln in r.stdout.splitlines() if ln.strip()])
    return st, warnings


def collect_git(ctx: CollectContext) -> Collected:
    st, warnings = git_state(ctx)
    return Collected(st, backend="git", warnings=warnings)
