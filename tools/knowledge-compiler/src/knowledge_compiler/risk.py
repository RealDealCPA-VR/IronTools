"""Dangerous-operation detection.

:func:`assess` scans a command (shell, PowerShell/cmd, SQL or Python source) and returns
:class:`RiskFinding` objects with a level: ``low``, ``medium``, ``high`` or ``critical``.
Executors refuse ``high`` and ``critical`` steps unless explicitly allowed.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import asdict, dataclass

LEVELS = ["none", "low", "medium", "high", "critical"]


def level_value(level: str) -> int:
    return LEVELS.index(level) if level in LEVELS else 0


def max_level(levels) -> str:
    best = "none"
    for lv in levels:
        if level_value(lv) > level_value(best):
            best = lv
    return best


@dataclass
class RiskFinding:
    rule: str
    level: str
    message: str
    excerpt: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# (rule id, level, regex, message, flags)
_RULES: list[tuple[str, str, str, str, int]] = [
    ("mkfs", "critical", r"\bmkfs(\.\w+)?\b", "creates a filesystem (destroys data on the device)", 0),
    ("dd-device", "critical", r"\bdd\b[^\n]*\bof=/dev/", "dd writing directly to a block device", 0),
    ("raw-device-write", "critical", r">\s*/dev/(sd[a-z]|nvme\d|hd[a-z]|disk\d|xvd[a-z])", "redirect into a raw block device", 0),
    ("fork-bomb", "critical", r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "fork bomb", 0),
    ("format-drive", "critical", r"\bformat(?:\.com)?\s+[a-z]:", "formats a Windows drive", re.I),
    ("format-volume", "critical", r"\b(Format-Volume|Clear-Disk|diskpart)\b", "disk formatting / partitioning", re.I),
    ("chmod-777-root", "critical", r"\bchmod\s+-R\s+0?777\s+/(\s|$)", "recursive world-writable permissions on /", 0),
    ("drop-database", "critical", r"\bDROP\s+(DATABASE|SCHEMA)\b", "drops a whole database/schema", re.I),
    ("curl-pipe-shell", "high", r"\b(curl|wget|iwr|Invoke-WebRequest)\b[^\n|]*\|\s*(sudo\s+)?(ba|z|k|da)?sh\b", "pipes a remote download into a shell", re.I),
    ("curl-pipe-interpreter", "high", r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(python\d?|perl|ruby|node)\b", "pipes a remote download into an interpreter", re.I),
    ("iex-download", "high", r"\b(iex|Invoke-Expression)\b[^\n]*\b(iwr|Invoke-WebRequest|DownloadString|irm|Invoke-RestMethod)\b", "executes downloaded PowerShell", re.I),
    ("drop-table", "high", r"\bDROP\s+(TABLE|INDEX|VIEW|USER|ROLE)\b", "drops a database object", re.I),
    ("truncate-table", "high", r"\bTRUNCATE\s+(TABLE\s+)?[\w.\"`]+", "truncates a table", re.I),
    ("delete-no-where", "high", r"\bDELETE\s+FROM\s+[\w.\"`]+\s*(;|$|\"|')", "DELETE without WHERE clause", re.I | re.M),
    ("update-no-where", "medium", r"\bUPDATE\s+[\w.\"`]+\s+SET\b(?![^;]*\bWHERE\b)[^;]*(;|$)", "UPDATE without WHERE clause", re.I),
    ("chmod-777", "high", r"\bchmod\s+(-R\s+)?0?777\b", "world-writable permissions", 0),
    ("chown-recursive-root", "high", r"\bchown\s+-R\s+\S+\s+/(\s|$)", "recursive chown on /", 0),
    ("git-force-push", "high", r"\bgit\s+push\b[^\n]*(\s--force\b|\s-f\b|\s--force-with-lease\b)", "force-push rewrites remote history", 0),
    ("kubectl-delete", "high", r"\bkubectl\s+delete\b", "deletes Kubernetes resources", 0),
    ("terraform-destroy", "high", r"\bterraform\s+(destroy|apply\s+[^\n]*-destroy)\b", "destroys infrastructure", 0),
    ("shutdown", "high", r"(^|[\s;&|])(shutdown|reboot|halt|poweroff)\b|\binit\s+[06]\b|\bStop-Computer\b|\bRestart-Computer\b", "shuts down or reboots the machine", re.I | re.M),
    ("iptables-flush", "high", r"\biptables\s+(-F|--flush)\b", "flushes firewall rules", 0),
    ("crontab-remove", "high", r"\bcrontab\s+-r\b", "removes all cron jobs", 0),
    ("win-recursive-delete", "high", r"\b(del|erase)\s+[^\n]*/[sS]\b|\b(rd|rmdir)\s+[^\n]*/[sS]\b", "recursive delete (Windows)", re.I),
    ("ps-remove-recurse", "high", r"\bRemove-Item\b[^\n]*-Recurse\b", "recursive Remove-Item", re.I),
    ("reg-delete", "high", r"\breg\s+delete\b", "deletes registry keys", re.I),
    ("etc-write", "high", r">\s*/etc/|\btee\s+(-a\s+)?/etc/", "overwrites system configuration in /etc", 0),
    ("py-rmtree", "high", r"\bshutil\.rmtree\s*\(", "recursively deletes a directory tree (Python)", 0),
    ("docker-prune", "medium", r"\bdocker\s+(system|volume|image|container)\s+prune\b", "prunes Docker resources", 0),
    ("docker-rm-force", "medium", r"\bdocker\s+(rm|rmi)\s+[^\n]*-f\b", "force-removes Docker containers/images", 0),
    ("helm-uninstall", "medium", r"\bhelm\s+(uninstall|delete)\b", "uninstalls a Helm release", 0),
    ("git-reset-hard", "medium", r"\bgit\s+reset\s+--hard\b", "discards local changes", 0),
    ("git-clean", "medium", r"\bgit\s+clean\s+-[a-zA-Z]*f", "deletes untracked files", 0),
    ("sudo", "medium", r"(^|[\s;&|])sudo\s", "runs with elevated privileges", re.M),
    ("kill", "medium", r"\b(kill\s+-9|pkill|killall|taskkill\s+[^\n]*/f)\b", "kills processes", re.I),
    ("systemctl-stop", "medium", r"\bsystemctl\s+(stop|disable|mask)\b", "stops system services", 0),
    ("py-remove", "medium", r"\b(os\.(remove|unlink|rmdir|removedirs)|\.unlink\s*\(|\.rmdir\s*\()", "deletes files (Python)", 0),
    ("py-shell", "medium", r"\bos\.system\s*\(|\bshell\s*=\s*True\b", "spawns a shell from Python", 0),
    ("py-eval", "medium", r"(^|[^\w.])(eval|exec)\s*\(", "dynamic code evaluation", re.M),
    ("history-clear", "medium", r"\bhistory\s+-c\b", "clears shell history", 0),
    ("mv-dev-null", "high", r"\bmv\s+\S+\s+/dev/null\b", "moves a file to /dev/null (data loss)", 0),
    ("package-install", "low", r"\b(pip3?|npm|yarn|pnpm|apt(-get)?|yum|dnf|brew|choco|winget)\s+(install|add|i)\b", "installs packages (modifies environment)", 0),
    ("tls-insecure", "low", r"\bcurl\b[^\n]*\s(-k|--insecure)\b|\bverify\s*=\s*False\b", "disables TLS verification", 0),
    ("no-verify", "low", r"--no-verify\b", "skips verification hooks", 0),
]

_COMPILED = [(rid, lvl, re.compile(rx, fl), msg) for rid, lvl, rx, msg, fl in _RULES]

_DANGEROUS_RM_TARGETS = {"/", "/*", "~", "~/", "~/*", "$HOME", "${HOME}", "$HOME/", ".", "..", "*", "./*", "/home",
                         "/etc", "/usr", "/var", "/boot", "/bin", "/lib", "/opt", "/root", "/srv", "c:\\", "c:/", "/."}

_SEGMENT_SPLIT = re.compile(r"\|\||&&|[;|\n]")

_DESTRUCTIVE_WORDS = re.compile(
    r"\b(irreversible|destructive|data loss|cannot be undone|can't be undone|permanently|wipes?|erases?|"
    r"deletes? all|drops? all|production)\b",
    re.I,
)


def _rm_findings(code: str) -> list[RiskFinding]:
    out: list[RiskFinding] = []
    for seg in _SEGMENT_SPLIT.split(code):
        seg = seg.strip()
        if not re.search(r"(^|\s|sudo\s+)rm\s", seg + " "):
            continue
        try:
            toks = shlex.split(seg, comments=True)
        except ValueError:
            toks = seg.split()
        if "rm" not in toks:
            continue
        toks = toks[toks.index("rm") + 1:]
        flags = "".join(t[1:] for t in toks if t.startswith("-") and not t.startswith("--"))
        longs = {t for t in toks if t.startswith("--")}
        targets = [t for t in toks if not t.startswith("-")]
        recursive = "r" in flags.lower() or "--recursive" in longs
        force = "f" in flags or "--force" in longs
        norm_targets = {x.lower().rstrip("/\\") for x in _DANGEROUS_RM_TARGETS}
        bad = [t for t in targets if t in _DANGEROUS_RM_TARGETS or t.lower() in _DANGEROUS_RM_TARGETS
               or t.lower().rstrip("/\\") in norm_targets]
        if recursive and bad:
            out.append(RiskFinding("rm-rf-root", "critical", f"recursive delete of {bad[0]!r}", seg[:120]))
        elif recursive and force:
            out.append(RiskFinding("rm-rf", "high", "recursive forced delete", seg[:120]))
        elif recursive:
            out.append(RiskFinding("rm-r", "medium", "recursive delete", seg[:120]))
        else:
            out.append(RiskFinding("rm", "low", "deletes files", seg[:120]))
    return out


def assess(code: str, lang: str = "shell") -> list[RiskFinding]:
    """Return risk findings for a command or code snippet (deduplicated by rule)."""
    findings: list[RiskFinding] = []
    if lang not in ("python", "py", "pycon"):
        findings.extend(_rm_findings(code))
    for rid, lvl, rx, msg in _COMPILED:
        if rid.startswith("py-") and lang not in ("python", "py", "pycon") and not re.search(r"\b(python\d?|py)\b", code):
            continue
        m = rx.search(code)
        if m:
            start = max(0, m.start() - 20)
            findings.append(RiskFinding(rid, lvl, msg, code[start:m.end() + 20].strip()[:160]))
    seen: set[str] = set()
    out = []
    for f in findings:
        if f.rule not in seen:
            seen.add(f.rule)
            out.append(f)
    return out


def assess_warning_text(text: str) -> list[RiskFinding]:
    """Documentation warnings that describe destructive effects raise risk to ``medium``."""
    m = _DESTRUCTIVE_WORDS.search(text or "")
    if m:
        return [RiskFinding("doc-warning", "medium", f"documentation warns: {m.group(0)!r}", text.strip()[:160])]
    return []
