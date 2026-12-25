"""Version parsing and specifier evaluation (stdlib-only).

* PEP 440 style versions and specifiers (``==``, ``!=``, ``>=``, ``<=``, ``>``, ``<``, ``~=``,
  ``===``, wildcards ``==1.2.*``) used by Python manifests.
* Poetry/npm/Cargo style ranges (``^1.2``, ``~1.2.3``, ``1.x``, ``>=1 <2``, ``a || b``,
  ``1.0.0 - 2.0.0``, bare ``1.2`` meaning ``^1.2`` for Cargo).
* PEP 508 environment markers (``python_version >= "3.8" and sys_platform == "win32"``).
"""

from __future__ import annotations

import functools
import platform
import re
import sys
from dataclasses import dataclass

_PRE_ORDER = {"dev": -3, "a": -2, "alpha": -2, "b": -1, "beta": -1, "c": 0, "rc": 0, "pre": 0, "preview": 0}

_VERSION_RE = re.compile(
    r"""^\s*v?
    (?:(?P<epoch>\d+)!)?
    (?P<release>\d+(?:\.\d+)*)
    (?:[-_.]?(?P<pre_l>a|alpha|b|beta|c|rc|pre|preview)[-_.]?(?P<pre_n>\d*))?
    (?:(?:-(?P<post_n1>\d+))|(?:[-_.]?(?:post|rev|r)[-_.]?(?P<post_n2>\d*)))?
    (?:[-_.]?dev[-_.]?(?P<dev_n>\d*))?
    (?:[+-](?P<local>[A-Za-z0-9.\-_]+))?
    \s*$""",
    re.VERBOSE | re.IGNORECASE,
)


@functools.total_ordering
@dataclass(frozen=True)
class Version:
    epoch: int
    release: tuple[int, ...]
    pre: tuple[int, int] | None
    post: int | None
    dev: int | None
    local: str | None
    text: str

    @classmethod
    def parse(cls, text: str) -> "Version":
        m = _VERSION_RE.match(str(text))
        if not m:
            raise ValueError(f"invalid version: {text!r}")
        pre = None
        if m.group("pre_l"):
            pre = (_PRE_ORDER[m.group("pre_l").lower()], int(m.group("pre_n") or 0))
        post = None
        if m.group("post_n1") is not None:
            post = int(m.group("post_n1"))
        elif m.group("post_n2") is not None:
            post = int(m.group("post_n2") or 0)
        dev = int(m.group("dev_n") or 0) if m.group("dev_n") is not None else None
        # semver pre-release like 1.0.0-beta.2 lands in "local" via '-'; treat as pre-release
        local = m.group("local")
        if local and pre is None and "-" in str(text) and not str(text).split("-", 1)[1][:1].isdigit():
            pre = (-1, 0)
            local = None
        return cls(
            epoch=int(m.group("epoch") or 0),
            release=tuple(int(p) for p in m.group("release").split(".")),
            pre=pre,
            post=post,
            dev=dev,
            local=local,
            text=str(text).strip(),
        )

    def _key(self) -> tuple:
        rel = list(self.release)
        while len(rel) > 1 and rel[-1] == 0:
            rel.pop()
        # dev releases sort before pre-releases, which sort before finals
        if self.pre is None and self.post is None and self.dev is not None:
            pre: tuple = (-10, 0)
        elif self.pre is None:
            pre = (10, 0)
        else:
            pre = self.pre
        post = self.post if self.post is not None else -1
        dev = self.dev if self.dev is not None else 10**9
        return (self.epoch, tuple(rel), pre, post, dev)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() < other._key()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    @property
    def is_prerelease(self) -> bool:
        return self.pre is not None or self.dev is not None

    def padded(self, n: int) -> tuple[int, ...]:
        return tuple(list(self.release) + [0] * max(0, n - len(self.release)))[: max(n, len(self.release))]


def parse_version(text: str) -> Version | None:
    try:
        return Version.parse(text)
    except ValueError:
        return None


# --------------------------------------------------------------------------- PEP 440


_PEP440_CLAUSE = re.compile(r"^\s*(===|==|!=|~=|>=|<=|>|<)\s*(\S+)\s*$")


def _release_prefix_match(version: Version, prefix: str) -> bool:
    parts = [int(p) for p in prefix.split(".") if p.isdigit()]
    return version.padded(len(parts))[: len(parts)] == tuple(parts)


def pep440_satisfies(version: str | Version, spec: str) -> bool:
    """Evaluate a comma separated PEP 440 specifier set."""
    v = version if isinstance(version, Version) else Version.parse(version)
    spec = spec.strip()
    if not spec or spec == "*":
        return True
    for clause in spec.split(","):
        clause = clause.strip()
        if not clause:
            continue
        m = _PEP440_CLAUSE.match(clause)
        if not m:
            # Poetry-style constraint inside a Python manifest
            if not range_satisfies(v, clause, style="poetry"):
                return False
            continue
        op, target = m.groups()
        if op == "===":
            if v.text != target:
                return False
            continue
        if target.endswith(".*"):
            prefix = target[:-2]
            match = _release_prefix_match(v, prefix)
            if (op == "==" and not match) or (op == "!=" and match):
                return False
            continue
        t = Version.parse(target)
        if op == "==":
            ok = v == t if t.local else Version.parse(v.text.split("+")[0]) == t
        elif op == "!=":
            ok = v != t
        elif op == ">=":
            ok = v >= t
        elif op == "<=":
            ok = v <= t
        elif op == ">":
            ok = v > t
        elif op == "<":
            ok = v < t and not (v.is_prerelease and not t.is_prerelease and v.release == t.release)
        else:  # ~=
            if len(t.release) < 2:
                raise ValueError("~= requires at least two release segments")
            ok = v >= t and _release_prefix_match(v, ".".join(str(p) for p in t.release[:-1]))
        if not ok:
            return False
    return True


# --------------------------------------------------------------------------- npm / cargo / poetry ranges


def _partial(text: str) -> tuple[list[int | None], str]:
    """Parse ``1``, ``1.2``, ``1.x``, ``1.2.*`` into parts with ``None`` for wildcards."""
    text = text.strip().lstrip("=v")
    core, _, _pre = text.partition("-")
    core = core.split("+")[0]
    parts: list[int | None] = []
    for p in core.split("."):
        if p in ("x", "X", "*", ""):
            parts.append(None)
        elif p.isdigit():
            parts.append(int(p))
        else:
            raise ValueError(f"bad version part {p!r} in {text!r}")
    return parts, text


def _cmp(v: Version, op: str, target: str) -> bool:
    t = Version.parse(target)
    return {
        ">": v > t,
        ">=": v >= t,
        "<": v < t,
        "<=": v <= t,
        "=": v == t,
        "==": v == t,
    }[op]


def _bounds_for(op: str, text: str) -> list[tuple[str, str]]:
    """Translate a single range token into (op, version) comparator pairs."""
    parts, raw = _partial(text)
    # number of concrete leading parts
    n = 0
    for p in parts:
        if p is None:
            break
        n += 1
    nums = [p if p is not None else 0 for p in parts] + [0, 0, 0]
    major, minor, patch = nums[0], nums[1], nums[2]
    if op == "^":
        lower = raw if n >= 1 else "0.0.0"
        if n == 0:
            return []
        if major > 0 or n == 1:
            upper = f"{major + 1}.0.0"
        elif minor > 0 or n == 2:
            upper = f"0.{minor + 1}.0"
        else:
            upper = f"0.0.{patch + 1}"
        return [(">=", _fill(lower)), ("<", upper)]
    if op == "~":
        if n == 0:
            return []
        if n == 1:
            return [(">=", _fill(raw)), ("<", f"{major + 1}.0.0")]
        return [(">=", _fill(raw)), ("<", f"{major}.{minor + 1}.0")]
    if op in ("", "=", "=="):
        if n == 0:
            return []
        if n >= 3:
            return [("==", raw)]
        # partial: 1 -> >=1.0.0 <2.0.0 ; 1.2 -> >=1.2.0 <1.3.0
        if n == 1:
            return [(">=", f"{major}.0.0"), ("<", f"{major + 1}.0.0")]
        if n == 2:
            return [(">=", f"{major}.{minor}.0"), ("<", f"{major}.{minor + 1}.0")]
        return [("==", raw)]
    if op in (">", ">=", "<", "<="):
        if n == 0:
            return [] if op in (">=", "<=") else [("<", "0.0.0")]
        if n < len(parts) or n < 3:
            # partial comparisons: >1.2 means >=1.3.0 ; <=1.2 means <1.3.0
            if op == ">":
                bumped = _bump(nums, n)
                return [(">=", bumped)]
            if op == "<=":
                return [("<", _bump(nums, n))]
            return [(op, _fill(".".join(str(x) for x in nums[:n])))]
        return [(op, raw)]
    raise ValueError(f"unknown operator {op!r}")


def _fill(text: str) -> str:
    parts, raw = _partial(text)
    if all(p is not None for p in parts) and len(parts) >= 3:
        return raw
    nums = [p if p is not None else 0 for p in parts] + [0, 0, 0]
    return ".".join(str(x) for x in nums[:3])


def _bump(nums: list[int], n: int) -> str:
    vals = list(nums[:3])
    idx = n - 1
    vals[idx] += 1
    for j in range(idx + 1, 3):
        vals[j] = 0
    return ".".join(str(x) for x in vals)


_RANGE_TOKEN = re.compile(r"(\^|~>|~=|~|>=|<=|>|<|==|=)?\s*(v?[0-9xX*][0-9A-Za-z.\-+*]*)")


def range_satisfies(version: str | Version, spec: str, style: str = "npm") -> bool:
    """Evaluate an npm/Cargo/Poetry range.

    ``style="cargo"`` treats a bare version as a caret requirement (Cargo semantics);
    ``style="poetry"`` treats ``1.2`` as an exact-ish ``==1.2`` match like PEP 440.
    """
    v = version if isinstance(version, Version) else Version.parse(version)
    spec = spec.strip()
    if spec in ("", "*", "latest", "x", "X"):
        return True
    for alt in spec.split("||"):
        alt = alt.strip()
        if not alt or alt in ("*", "x"):
            return True
        # hyphen range: 1.2.3 - 2.3.4
        hm = re.match(r"^(\S+)\s+-\s+(\S+)$", alt)
        if hm:
            lo, hi = hm.groups()
            bounds = [(">=", _fill(lo))]
            hparts, _ = _partial(hi)
            nconcrete = len([p for p in hparts if p is not None])
            if nconcrete >= 3:
                bounds.append(("<=", hi))
            else:
                bounds.append(("<", _bump([p or 0 for p in hparts] + [0, 0, 0], max(nconcrete, 1))))
            if all(_cmp(v, op, t) for op, t in bounds):
                return True
            continue
        ok = True
        tokens = [t for t in re.split(r"[\s,]+", alt) if t]
        # rejoin operators separated from versions by whitespace (">= 1.2")
        merged: list[str] = []
        for t in tokens:
            if merged and merged[-1] in ("^", "~", ">=", "<=", ">", "<", "=", "==", "~>", "~=", "!="):
                merged[-1] += t
            else:
                merged.append(t)
        for tok in merged:
            if tok.startswith("!="):
                if v == Version.parse(tok[2:]):
                    ok = False
                continue
            m = _RANGE_TOKEN.fullmatch(tok)
            if not m:
                raise ValueError(f"cannot parse range token {tok!r}")
            op, ver = m.group(1) or "", m.group(2)
            if op == "~>":  # Ruby/Cargo-ish pessimistic operator
                op = "~"
            if op == "~=":
                if not pep440_satisfies(v, tok):
                    ok = False
                continue
            if op == "" and style == "cargo":
                op = "^"
            if style == "poetry" and op in ("", "=", "==") and not re.search(r"[xX*]", ver):
                if v != Version.parse(ver):
                    ok = False
                    break
                continue
            bounds = _bounds_for(op, ver)
            for bop, target in bounds:
                if not _cmp(v, bop, target):
                    ok = False
                    break
            if not ok:
                break
        if ok:
            return True
    return False


def satisfies(version: str, spec: str, ecosystem: str = "python") -> bool | None:
    """Return whether *version* satisfies *spec* for *ecosystem*; ``None`` if undecidable."""
    spec = (spec or "").strip()
    if not spec or spec == "*":
        return True
    try:
        if ecosystem == "python":
            return pep440_satisfies(version, spec)
        if ecosystem == "npm":
            if re.match(r"^(file:|link:|git|github:|https?:|workspace:|npm:)", spec) or "/" in spec:
                return None
            return range_satisfies(version, spec, style="npm")
        if ecosystem == "cargo":
            return range_satisfies(version, spec, style="cargo")
        if ecosystem == "go":
            return Version.parse(version.lstrip("v").split("+")[0]) >= Version.parse(spec.lstrip("v").split("+")[0])
        return range_satisfies(version, spec)
    except ValueError:
        return None


# --------------------------------------------------------------------------- PEP 508 markers


def default_marker_env() -> dict[str, str]:
    impl = sys.implementation
    iver = "{0.major}.{0.minor}.{0.micro}".format(impl.version)
    return {
        "python_version": "{0}.{1}".format(*sys.version_info[:2]),
        "python_full_version": platform.python_version(),
        "sys_platform": sys.platform,
        "platform_system": platform.system(),
        "platform_machine": platform.machine(),
        "platform_release": platform.release(),
        "platform_version": platform.version(),
        "platform_python_implementation": platform.python_implementation(),
        "implementation_name": impl.name,
        "implementation_version": iver,
        "os_name": __import__("os").name,
        "extra": "",
    }


_MARKER_TOKEN = re.compile(
    r"""\s*(?:
    (?P<lp>\()|(?P<rp>\))|
    (?P<op>===|==|!=|<=|>=|~=|<|>|not\s+in\b|in\b)|
    (?P<bool>and\b|or\b)|
    (?P<str>'[^']*'|"[^"]*")|
    (?P<var>[A-Za-z_][A-Za-z0-9_.]*)
    )""",
    re.VERBOSE,
)


def evaluate_marker(marker: str, env: dict[str, str] | None = None) -> bool:
    """Evaluate a PEP 508 marker expression. Unknown variables compare as empty strings."""
    env = {**default_marker_env(), **(env or {})}
    tokens: list[tuple[str, str]] = []
    pos = 0
    marker = marker.strip()
    while pos < len(marker):
        m = _MARKER_TOKEN.match(marker, pos)
        if not m or m.end() == pos:
            if marker[pos:].strip() == "":
                break
            raise ValueError(f"bad marker near {marker[pos:]!r}")
        pos = m.end()
        kind = m.lastgroup or ""
        tokens.append((kind, m.group(kind)))
    idx = 0

    def peek() -> tuple[str, str] | None:
        return tokens[idx] if idx < len(tokens) else None

    def take() -> tuple[str, str]:
        nonlocal idx
        t = tokens[idx]
        idx += 1
        return t

    def value(tok: tuple[str, str]) -> str:
        kind, text = tok
        if kind == "str":
            return text[1:-1]
        return env.get(text, "")

    def atom() -> bool:
        t = peek()
        if t and t[0] == "lp":
            take()
            r = expr()
            take()  # rp
            return r
        left_tok = take()
        op = " ".join(take()[1].split())
        right_tok = take()
        lhs, rhs = value(left_tok), value(right_tok)
        var = left_tok[1] if left_tok[0] == "var" else right_tok[1]
        if op in ("in", "not in"):
            r = lhs in rhs
            return r if op == "in" else not r
        if var in ("python_version", "python_full_version", "implementation_version", "platform_release"):
            lv, rv = parse_version(lhs), parse_version(rhs)
            if lv is not None and rv is not None:
                if op in ("==", "!=") and rhs.endswith(".*"):
                    return pep440_satisfies(lv, f"{op}{rhs}")
                return pep440_satisfies(lv, f"{op}{rhs}")
        if var == "extra":
            lhs, rhs = lhs.lower().replace("_", "-"), rhs.lower().replace("_", "-")
        return {
            "==": lhs == rhs,
            "===": lhs == rhs,
            "!=": lhs != rhs,
            "<": lhs < rhs,
            "<=": lhs <= rhs,
            ">": lhs > rhs,
            ">=": lhs >= rhs,
            "~=": lhs == rhs,
        }[op]

    def conj() -> bool:
        r = atom()
        while peek() and peek()[1] == "and":  # type: ignore[index]
            take()
            r2 = atom()
            r = r and r2
        return r

    def expr() -> bool:
        r = conj()
        while peek() and peek()[1] == "or":  # type: ignore[index]
            take()
            r2 = conj()
            r = r or r2
        return r

    return expr()
