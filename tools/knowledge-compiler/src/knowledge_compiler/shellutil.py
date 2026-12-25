"""Shell-text helpers shared by extraction, validation, rendering and execution.

Nothing here invokes a shell. The helpers let the executor run simple command lines
directly (argv lists) and detect when a line genuinely needs a shell (pipes, redirects,
command substitution, globbing, ...).
"""
from __future__ import annotations

import re
import shlex

from .params import ANGLE_RE, BRACKET_RE, DOLLAR_BRACE_RE, HTML_TAGS, MUSTACHE_RE

KNOWN_COMMANDS = {
    "python", "python3", "py", "pip", "pip3", "pipx", "git", "docker", "docker-compose", "podman",
    "kubectl", "helm", "npm", "npx", "yarn", "pnpm", "node", "deno", "bun", "curl", "wget", "make",
    "cmake", "ninja", "cargo", "rustc", "go", "java", "javac", "mvn", "gradle", "terraform",
    "ansible", "ansible-playbook", "ssh", "scp", "rsync", "ls", "cd", "cat", "echo", "mkdir", "cp",
    "mv", "rm", "chmod", "chown", "systemctl", "service", "sudo", "apt", "apt-get", "yum", "dnf",
    "brew", "choco", "winget", "export", "source", "tar", "unzip", "zip", "grep", "sed", "awk",
    "find", "psql", "mysql", "redis-cli", "mongosh", "aws", "gcloud", "az", "openssl", "uvicorn",
    "gunicorn", "pytest", "tox", "nox", "poetry", "conda", "dotnet", "gh", "jq", "touch", "bash",
    "sh", "zsh", "pwsh", "powershell", "nc", "ping", "ps", "kill", "tail", "head", "journalctl",
    "crontab", "nginx", "sqlite3", "flask", "django-admin", "rails", "bundle", "gem", "php",
    "composer", "minikube", "kind", "vagrant", "packer", "vault", "consul", "nomad", "uv", "ruff",
    "black", "mypy", "pre-commit", "env", "set", "unset", "pwd", "sleep", "true", "false", "test",
    "cmd", "del", "copy", "move", "dir", "type", "where", "which", "setx", "certutil", "openssl",
    "htpasswd", "base64", "sha256sum", "shasum", "md5sum", "diff", "patch", "xargs", "sort",
    "uniq", "wc", "tee", "less", "more", "watch", "nohup", "screen", "tmux", "kubectx", "k9s",
    "skaffold", "tilt", "eksctl", "doctl", "flyctl", "heroku", "vercel", "netlify", "firebase",
}

PROMPT_RE = re.compile(r"^\s*(?:\$|%|PS>|PS [^>\n]*>|[A-Za-z]:\\[^>\n]*>|\u276f|\u279c\s+\S*)\s+(.*)$")
PYCON_RE = re.compile(r"^\s*(>>>|\.\.\.)(?: (.*))?$")

_MASK_STYLES = (MUSTACHE_RE, DOLLAR_BRACE_RE, BRACKET_RE, ANGLE_RE)


def mask_placeholders(text: str) -> tuple[str, dict[str, str]]:
    """Replace non-``$VAR`` placeholders with inert tokens (``KCPH0X``)."""
    mapping: dict[str, str] = {}

    def repl(m: re.Match) -> str:
        if m.re is ANGLE_RE and m.group(1) in HTML_TAGS:
            return m.group(0)
        key = f"KCPH{len(mapping)}X"
        mapping[key] = m.group(0)
        return key

    masked = text
    for rx in _MASK_STYLES:
        masked = rx.sub(repl, masked)
    return masked, mapping


def unmask(text: str, mapping: dict[str, str]) -> str:
    for k, v in mapping.items():
        text = text.replace(k, v)
    return text


def logical_lines(code: str) -> list[tuple[str, int]]:
    """Join backslash continuations; drop blank lines and full-line comments.

    Returns (line, 0-based line offset) pairs.
    """
    out: list[tuple[str, int]] = []
    buf = ""
    start = 0
    heredoc: str | None = None
    for i, raw in enumerate(code.split("\n")):
        line = raw.rstrip()
        if heredoc is not None:
            buf += "\n" + raw
            if raw.strip() == heredoc:
                out.append((buf, start))
                buf = ""
                heredoc = None
            continue
        if not buf:
            start = i
            if not line.strip() or line.strip().startswith("#"):
                continue
        if line.endswith("\\") and not line.endswith("\\\\"):
            buf += (line[:-1].lstrip() if buf else line[:-1]) + " "
            continue
        buf += line.lstrip() if buf else line
        m = re.search(r"<<-?\s*['\"]?(\w+)['\"]?\s*$", buf)
        if m:
            heredoc = m.group(1)
            continue
        out.append((buf.strip(), start))
        buf = ""
    if buf.strip():
        out.append((buf.strip(), start))
    return out


def scan_features(line: str) -> set[str]:
    """Detect shell syntax in a command line (placeholders are ignored)."""
    masked, _ = mask_placeholders(line)
    feats: set[str] = set()
    q: str | None = None
    i = 0
    n = len(masked)
    word_start = True
    while i < n:
        c = masked[i]
        nxt = masked[i + 1] if i + 1 < n else ""
        if q == "'":
            if c == "'":
                q = None
            i += 1
            continue
        if c == "\\" and q != "'":
            i += 2
            word_start = False
            continue
        if q == '"':
            if c == '"':
                q = None
            elif c == "`":
                feats.add("substitution")
            elif c == "$" and nxt == "(":
                feats.add("substitution")
            i += 1
            continue
        if c in "'\"":
            q = c
            word_start = False
        elif c == "|":
            if nxt == "|":
                feats.add("or")
                i += 1
            else:
                feats.add("pipe")
        elif c == "&":
            if nxt == "&":
                feats.add("and")
                i += 1
            elif masked[i - 1:i] in (">",) or nxt == ">":
                feats.add("redirect")
            else:
                feats.add("background")
        elif c == ";":
            feats.add("sequence")
        elif c in "<>":
            if c == "<" and nxt == "<":
                feats.add("heredoc")
                i += 1
            else:
                feats.add("redirect")
        elif c == "`":
            feats.add("substitution")
        elif c == "$" and nxt == "(":
            feats.add("substitution")
        elif c in "()" and not (c == "(" and masked[i - 1:i] == "$"):
            feats.add("subshell")
        elif c in "*?" or (c == "[" and "]" in masked[i:]):
            feats.add("glob")
        elif c == "~" and word_start:
            feats.add("tilde")
        elif c == "{":
            j = masked.find("}", i)
            if j > i + 1 and "," in masked[i:j] and " " not in masked[i:j]:
                feats.add("brace")
        word_start = c in " \t"
        i += 1
    return feats


NATIVE_FEATURES = {"and", "sequence"}


def needs_shell(line: str) -> bool:
    return bool(scan_features(line) - NATIVE_FEATURES)


def split_chain(line: str) -> list[tuple[str, str]]:
    """Split on unquoted ``&&`` and ``;``. Returns [(operator_before, segment)]."""
    masked, mapping = mask_placeholders(line)
    parts: list[tuple[str, str]] = []
    q: str | None = None
    buf = ""
    op = ""
    i = 0
    n = len(masked)
    while i < n:
        c = masked[i]
        if q:
            if c == q:
                q = None
            elif c == "\\" and q == '"' and i + 1 < n:
                buf += c + masked[i + 1]
                i += 2
                continue
            buf += c
            i += 1
            continue
        if c in "'\"":
            q = c
            buf += c
        elif c == "\\" and i + 1 < n:
            buf += c + masked[i + 1]
            i += 2
            continue
        elif c == "&" and masked[i + 1:i + 2] == "&":
            parts.append((op, buf.strip()))
            op = "&&"
            buf = ""
            i += 2
            continue
        elif c == ";":
            parts.append((op, buf.strip()))
            op = ";"
            buf = ""
        else:
            buf += c
        i += 1
    parts.append((op, buf.strip()))
    return [(o, unmask(s, mapping)) for o, s in parts if s]


def tokenize(line: str) -> list[str]:
    """POSIX shlex split that keeps placeholders intact. Raises ValueError on bad quoting."""
    masked, mapping = mask_placeholders(line)
    return [unmask(t, mapping) for t in shlex.split(masked, comments=True, posix=True)]


def parse_console(code: str) -> list[tuple[str, list[str]]]:
    """Split a console transcript into (command, output lines)."""
    lines = code.split("\n")
    has_prompt = any(PROMPT_RE.match(l) for l in lines)
    if not has_prompt:
        return [(l, []) for l, _ in logical_lines(code)]
    out: list[tuple[str, list[str]]] = []
    cur: str | None = None
    outbuf: list[str] = []
    cont = False
    for l in lines:
        m = PROMPT_RE.match(l)
        if cont and cur is not None:
            cur += " " + l.strip().rstrip("\\").strip()
            cont = l.rstrip().endswith("\\")
            continue
        if m:
            if cur is not None:
                out.append((cur, _trim(outbuf)))
            cur = m.group(1).rstrip()
            cont = cur.endswith("\\")
            cur = cur.rstrip("\\").strip()
            outbuf = []
        elif cur is not None:
            outbuf.append(l)
    if cur is not None:
        out.append((cur, _trim(outbuf)))
    return out


def parse_pycon(code: str) -> tuple[str, list[str]]:
    src: list[str] = []
    output: list[str] = []
    for l in code.split("\n"):
        m = PYCON_RE.match(l)
        if m:
            src.append(m.group(2) or "")
        elif l.strip():
            output.append(l)
    if not src:
        return code, []
    return "\n".join(src), output


def _trim(lines: list[str]) -> list[str]:
    out = [l.rstrip() for l in lines]
    while out and not out[-1].strip():
        out.pop()
    while out and not out[0].strip():
        out.pop(0)
    return out


def first_word(line: str) -> str:
    try:
        toks = tokenize(line)
    except ValueError:
        toks = line.split()
    while toks and re.match(r"^[A-Za-z_]\w*=", toks[0]):
        toks = toks[1:]
    if toks and toks[0] == "sudo" and len(toks) > 1:
        return toks[1]
    return toks[0] if toks else ""


def looks_like_command(text: str, extra: set[str] | frozenset[str] = frozenset()) -> bool:
    t = text.strip()
    if not t or "\n" in t and not t.split("\n")[0].strip():
        return False
    if PROMPT_RE.match(t.split("\n")[0]):
        return True
    fw = first_word(t.split("\n")[0])
    if not fw:
        return False
    base = fw.rsplit("/", 1)[-1]
    if base.lower().endswith(".exe"):
        base = base[:-4]
    return base in KNOWN_COMMANDS or base in extra or fw.startswith("./")


INTERACTIVE = {"vim", "vi", "nano", "emacs", "less", "more", "top", "htop", "watch", "mysql", "psql",
               "python", "python3", "node", "irb", "ssh", "sqlite3", "redis-cli", "mongosh", "bash", "sh", "zsh"}


def is_interactive(line: str) -> bool:
    """A command that would wait for a TTY (an editor/pager/REPL invoked without input)."""
    try:
        toks = tokenize(line)
    except ValueError:
        return False
    if not toks:
        return False
    prog = toks[0].rsplit("/", 1)[-1]
    if prog in ("vim", "vi", "nano", "emacs", "less", "more", "top", "htop", "watch"):
        return True
    if prog in INTERACTIVE and len(toks) == 1:
        return True
    if prog == "ssh" and len([t for t in toks[1:] if not t.startswith("-")]) <= 1:
        return True
    return False
