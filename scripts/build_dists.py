"""Staged PyPI-safe distribution builder for IronTools (root + all 15 tools).

Stages each package into an isolated temporary directory, rewrites relative Markdown
and HTML image/doc links in the staged ``README.md`` to GitHub raw/blob URLs for the
target ``--ref`` (without ever touching the git working tree), invokes
``python -m build --sdist --wheel``, optionally verifies every built wheel and sdist,
and optionally writes sorted ``SHA256SUMS.txt``.

Pure stdlib Python 3.10+ (requires only ``build`` installed to invoke ``python -m build``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GITHUB_REPO = "RealDealCPA-VR/IronTools"
DEFAULT_REF = "main"

_IMAGE_EXTENSIONS = frozenset(
    {".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".avif"}
)
_SKIP_PREFIXES = ("http://", "https://", "mailto:", "data:", "tel:", "javascript:", "//")

_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
_HTML_TAG_RE = re.compile(r"<(img|a)\b([^>]*)>", re.IGNORECASE | re.DOTALL)
_HTML_ATTR_RE = re.compile(
    r"""(\b(?:src|href)\s*=\s*)(["'])([^"']*)(\2)""",
    re.IGNORECASE,
)

# Verification patterns for unrewritten relative links in wheel METADATA / sdist README
_REL_ASSET_HTML_RE = re.compile(r"""(?:src|href)=["']assets/""", re.IGNORECASE)
_REL_LINK_HTML_RE = re.compile(
    r"""(?:src|href)=["'](?:\.\./|assets/|tools/|docs/|benchmarks/|examples/|\.github/|tests/|src/|LICENSE\b|PLAN\.md\b|CONVENTIONS\.md\b|CHANGELOG\.md\b|SECURITY\.md\b|CONTRIBUTING\.md\b)""",
    re.IGNORECASE,
)
_REL_LINK_MD_RE = re.compile(
    r"""\]\((?:\.\./|assets/|tools/|docs/|benchmarks/|examples/|\.github/|tests/|src/|LICENSE\b|PLAN\.md\b|CONVENTIONS\.md\b|CHANGELOG\.md\b|SECURITY\.md\b|CONTRIBUTING\.md\b)"""
)
_WHEEL_PY_TYPED_RE = re.compile(r"^[^/]+/py\.typed$")
_WHEEL_LICENSE_RE = re.compile(r"^[^/]+\.dist-info/licenses/LICENSE$")
_SDIST_LICENSE_RE = re.compile(r"^[^/]+/LICENSE$")
_SDIST_PY_TYPED_RE = re.compile(r"^[^/]+/src/[^/]+/py\.typed$")


@dataclass(frozen=True)
class PackageSpec:
    """One buildable IronTools Python distribution."""

    label: str
    dist_name: str
    path: Path
    base_rel_dir: str
    is_root: bool


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError, OSError):
            pass


def _read_dist_name(pyproject_path: Path, fallback: str) -> str:
    text = pyproject_path.read_text(encoding="utf-8-sig")
    m = re.search(r'(?m)^\s*name\s*=\s*["\']([^"\']+)["\']', text)
    return m.group(1).strip() if m else fallback


def discover_packages(root: Path, selected: Sequence[str] | None = None) -> list[PackageSpec]:
    """Return buildable packages (all ``tools/*`` sorted + root ``irontools``)."""
    repo_root = root.resolve()
    packages: list[PackageSpec] = []

    tools_dir = repo_root / "tools"
    if tools_dir.is_dir():
        for tdir in sorted(tools_dir.iterdir()):
            pp = tdir / "pyproject.toml"
            if tdir.is_dir() and pp.is_file():
                dist_name = _read_dist_name(pp, f"irontools-{tdir.name}")
                packages.append(
                    PackageSpec(
                        label=tdir.name,
                        dist_name=dist_name,
                        path=tdir,
                        base_rel_dir=f"tools/{tdir.name}",
                        is_root=False,
                    )
                )

    root_pp = repo_root / "pyproject.toml"
    if root_pp.is_file():
        dist_name = _read_dist_name(root_pp, "irontools")
        packages.append(
            PackageSpec(
                label=dist_name,
                dist_name=dist_name,
                path=repo_root,
                base_rel_dir=".",
                is_root=True,
            )
        )

    if not selected:
        return packages

    wanted = [s.strip() for s in selected if s.strip()]
    matched: list[PackageSpec] = []
    seen_labels: set[str] = set()
    for token in wanted:
        low = token.lower()
        found: PackageSpec | None = None
        for pkg in packages:
            aliases = {pkg.label.lower(), pkg.dist_name.lower()}
            if pkg.is_root:
                aliases.update({"root", "."})
            if low in aliases:
                found = pkg
                break
        if found is None:
            available = ", ".join(p.label for p in packages)
            raise ValueError(f"unknown package {token!r}; available: {available}")
        if found.label not in seen_labels:
            matched.append(found)
            seen_labels.add(found.label)
    return matched


# ---------------------------------------------------------------------------
# Relative Markdown & HTML link rewriter (fenced-code & inline-code safe)
# ---------------------------------------------------------------------------


def resolve_github_url(
    raw_target: str,
    *,
    base_rel_dir: str = ".",
    repo: str = DEFAULT_GITHUB_REPO,
    ref: str = DEFAULT_REF,
    is_image: bool = False,
) -> str:
    """Resolve a repo-relative target into a GitHub ``raw`` or ``blob`` URL.

    Preserves external URLs (``http://``, ``https://``, ``mailto:``, etc.),
    pure ``#anchors``, and any query/fragment suffixes on rewritten links.
    """
    stripped = raw_target.strip()
    if not stripped or stripped.startswith("#") or stripped.lower().startswith(_SKIP_PREFIXES):
        return raw_target

    # Preserve leading/trailing whitespace and optional Markdown title: `path/file.md "Title"`
    lead_ws_len = len(raw_target) - len(raw_target.lstrip())
    lead_ws = raw_target[:lead_ws_len]
    rest = raw_target[lead_ws_len:]

    angle_wrapped = False
    if rest.startswith("<") and ">" in rest:
        end_angle = rest.index(">")
        url_part = rest[1:end_angle]
        tail_part = rest[end_angle + 1 :]
        angle_wrapped = True
    else:
        m_split = re.match(r"^(\S+)(.*)$", rest, flags=re.DOTALL)
        if not m_split:
            return raw_target
        url_part, tail_part = m_split.group(1), m_split.group(2)

    if not url_part or url_part.startswith("#") or url_part.lower().startswith(_SKIP_PREFIXES):
        return raw_target

    # Separate #fragment and ?query from path
    frag = ""
    if "#" in url_part:
        url_no_frag, frag_body = url_part.split("#", 1)
        frag = "#" + frag_body
    else:
        url_no_frag = url_part

    query = ""
    if "?" in url_no_frag:
        path_only, query_body = url_no_frag.split("?", 1)
        query = "?" + query_body
    else:
        path_only = url_no_frag

    if not path_only:
        return raw_target

    # Normalize POSIX path relative to base_rel_dir (never escaping above repo root)
    base_posix = "." if not base_rel_dir or base_rel_dir == "." else base_rel_dir.strip("/")
    cleaned_path = path_only.lstrip("/")
    joined = posixpath.join(base_posix, cleaned_path) if base_posix != "." else cleaned_path
    norm = posixpath.normpath(joined)
    if norm in ("", ".") or norm == ".." or norm.startswith("../"):
        return raw_target
    if norm.startswith("./"):
        norm = norm[2:]

    ext = PurePosixPath(norm).suffix.lower()
    use_raw = is_image or norm.startswith("assets/") or ext in _IMAGE_EXTENSIONS
    if use_raw:
        rewritten = f"https://raw.githubusercontent.com/{repo}/{ref}/{norm}{query}{frag}"
    else:
        rewritten = f"https://github.com/{repo}/blob/{ref}/{norm}{query}{frag}"

    if angle_wrapped:
        return f"{lead_ws}<{rewritten}>{tail_part}"
    return f"{lead_ws}{rewritten}{tail_part}"


def _rewrite_html_tag(
    match: re.Match[str],
    *,
    base_rel_dir: str,
    repo: str,
    ref: str,
) -> str:
    tag_name = match.group(1)
    attrs = match.group(2)
    is_img = tag_name.lower() == "img"

    def _sub_attr(am: re.Match[str]) -> str:
        prefix, quote, val, end_quote = am.groups()
        attr_key = prefix.split("=", 1)[0].strip().lower()
        if is_img and attr_key != "src":
            return am.group(0)
        if not is_img and attr_key != "href":
            return am.group(0)
        new_val = resolve_github_url(
            val,
            base_rel_dir=base_rel_dir,
            repo=repo,
            ref=ref,
            is_image=is_img,
        )
        return f"{prefix}{quote}{new_val}{end_quote}"

    new_attrs = _HTML_ATTR_RE.sub(_sub_attr, attrs)
    return f"<{tag_name}{new_attrs}>"


def _find_inline_code_end(text: str, start: int) -> int | None:
    """Given ``start`` pointing at a backtick, return index right after closing ticks (or None)."""
    n = len(text)
    tick_end = start
    while tick_end < n and text[tick_end] == "`":
        tick_end += 1
    delim = text[start:tick_end]
    pos = tick_end
    while pos < n:
        idx = text.find(delim, pos)
        if idx == -1:
            return None
        after = idx + len(delim)
        if (idx == 0 or text[idx - 1] != "`") and (after == n or text[after] != "`"):
            return after
        pos = idx + 1
    return None


def _find_matching_bracket(text: str, open_idx: int) -> int | None:
    """Find matching ``]`` for ``[`` at ``open_idx``, respecting escapes, inline code, and nesting."""
    n = len(text)
    depth = 0
    i = open_idx
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            end_code = _find_inline_code_end(text, i)
            if end_code is not None:
                i = end_code
                continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        elif ch == "\n" and i + 1 < n and text[i + 1] == "\n":
            return None
        i += 1
    return None


def _find_matching_paren(text: str, open_idx: int) -> int | None:
    """Find matching ``)`` for ``(`` at ``open_idx`` for a Markdown inline link destination."""
    n = len(text)
    depth = 0
    i = open_idx
    in_quote: str | None = None
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        elif ch == "\n":
            return None
        i += 1
    return None


def _rewrite_prose_chunk(
    text: str,
    *,
    base_rel_dir: str,
    repo: str,
    ref: str,
) -> str:
    """Rewrite Markdown and HTML relative links in non-fenced prose, preserving inline code spans."""
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]

        # Preserve inline code spans verbatim
        if ch == "`":
            end_code = _find_inline_code_end(text, i)
            if end_code is not None:
                out.append(text[i:end_code])
                i = end_code
                continue

        # Handle Markdown image ![...](...) or link [...](...)
        if ch == "[" or (ch == "!" and i + 1 < n and text[i + 1] == "["):
            is_img = ch == "!"
            bracket_start = i + 1 if is_img else i
            bracket_end = _find_matching_bracket(text, bracket_start)
            if bracket_end is not None and bracket_end + 1 < n and text[bracket_end + 1] == "(":
                paren_end = _find_matching_paren(text, bracket_end + 1)
                if paren_end is not None:
                    label_raw = text[bracket_start + 1 : bracket_end]
                    dest_raw = text[bracket_end + 2 : paren_end]
                    # Recursively rewrite nested images/links inside label (e.g. linked badges)
                    label_rewritten = _rewrite_prose_chunk(
                        label_raw,
                        base_rel_dir=base_rel_dir,
                        repo=repo,
                        ref=ref,
                    )
                    dest_rewritten = resolve_github_url(
                        dest_raw,
                        base_rel_dir=base_rel_dir,
                        repo=repo,
                        ref=ref,
                        is_image=is_img,
                    )
                    prefix = "![" if is_img else "["
                    out.append(f"{prefix}{label_rewritten}]({dest_rewritten})")
                    i = paren_end + 1
                    continue

        # Handle HTML <img ...> and <a ...> tags
        if ch == "<":
            m_tag = _HTML_TAG_RE.match(text, i)
            if m_tag is not None:
                out.append(
                    _rewrite_html_tag(
                        m_tag,
                        base_rel_dir=base_rel_dir,
                        repo=repo,
                        ref=ref,
                    )
                )
                i = m_tag.end()
                continue

        out.append(ch)
        i += 1
    return "".join(out)


def rewrite_readme_links(
    markdown_text: str,
    *,
    base_rel_dir: str = ".",
    repo: str = DEFAULT_GITHUB_REPO,
    ref: str = DEFAULT_REF,
) -> str:
    """Rewrite relative Markdown & HTML links/images in ``markdown_text`` for PyPI rendering.

    Fenced code blocks (`` ``` `` / ``~~~``) and inline code spans (`` `...` ``) are left
    completely untouched.
    """
    lines = markdown_text.splitlines(keepends=True)
    result_chunks: list[str] = []
    prose_buf: list[str] = []
    fence_char: str | None = None
    fence_len = 0

    def _flush_prose() -> None:
        if prose_buf:
            chunk = "".join(prose_buf)
            result_chunks.append(
                _rewrite_prose_chunk(
                    chunk,
                    base_rel_dir=base_rel_dir,
                    repo=repo,
                    ref=ref,
                )
            )
            prose_buf.clear()

    for line in lines:
        if fence_char is None:
            m_open = _FENCE_OPEN_RE.match(line)
            if m_open:
                _flush_prose()
                marker = m_open.group(1)
                fence_char = marker[0]
                fence_len = len(marker)
                result_chunks.append(line)
            else:
                prose_buf.append(line)
        else:
            result_chunks.append(line)
            close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*\r?\n?$")
            if close_re.match(line):
                fence_char = None
                fence_len = 0

    _flush_prose()
    return "".join(result_chunks)


# ---------------------------------------------------------------------------
# Staging, building, content verification, and SHA-256 checksums
# ---------------------------------------------------------------------------


def stage_package(
    pkg: PackageSpec,
    stage_dir: Path,
    *,
    repo: str = DEFAULT_GITHUB_REPO,
    ref: str = DEFAULT_REF,
) -> Path:
    """Copy a package's build inputs into ``stage_dir`` with PyPI-rewritten ``README.md``."""
    stage_dir.mkdir(parents=True, exist_ok=True)

    pyproject_src = pkg.path / "pyproject.toml"
    if not pyproject_src.is_file():
        raise FileNotFoundError(f"missing pyproject.toml in {pkg.path}")
    shutil.copy2(pyproject_src, stage_dir / "pyproject.toml")

    license_src = pkg.path / "LICENSE"
    if license_src.is_file():
        shutil.copy2(license_src, stage_dir / "LICENSE")

    readme_src = pkg.path / "README.md"
    if readme_src.is_file():
        raw_readme = readme_src.read_text(encoding="utf-8")
        rewritten = rewrite_readme_links(
            raw_readme,
            base_rel_dir=pkg.base_rel_dir,
            repo=repo,
            ref=ref,
        )
        (stage_dir / "README.md").write_text(rewritten, encoding="utf-8", newline="\n")

    src_dir = pkg.path / "src"
    if src_dir.is_dir():
        shutil.copytree(
            src_dir,
            stage_dir / "src",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.egg-info"),
        )

    return stage_dir


def _strip_code_for_verify(text: str) -> str:
    stripped = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    stripped = re.sub(r"~~~.*?~~~", "", stripped, flags=re.DOTALL)
    stripped = re.sub(r"`[^`\n]+`", "", stripped)
    return stripped


def _extract_metadata_description(metadata_text: str) -> str:
    normalized = metadata_text.replace("\r\n", "\n")
    parts = normalized.split("\n\n", 1)
    return parts[1] if len(parts) == 2 else ""


def _verify_readme_text(
    artifact_name: str,
    label: str,
    text: str,
    *,
    is_root: bool,
    expected_hero: str,
) -> list[str]:
    """Validate that a built artifact's README/METADATA contains no unrewritten relative links."""
    errors: list[str] = []
    stripped = _strip_code_for_verify(text)
    if _REL_ASSET_HTML_RE.search(stripped):
        errors.append(f"{artifact_name}: {label} still contains relative assets/ link")
    if _REL_LINK_HTML_RE.search(stripped) or _REL_LINK_MD_RE.search(stripped):
        errors.append(f"{artifact_name}: {label} still contains unrewritten repo-relative link")
    if is_root and expected_hero not in text:
        errors.append(
            f"{artifact_name}: root {label} missing rewritten hero image URL ({expected_hero})"
        )
    return errors


def _verify_wheel_artifact(
    wheel_path: Path,
    *,
    is_root: bool,
    expected_hero: str,
    require_py_typed: bool,
    require_license: bool,
) -> list[str]:
    errors: list[str] = []
    try:
        with zipfile.ZipFile(wheel_path, "r") as zf:
            names = zf.namelist()
            meta_names = [n for n in names if n.endswith(".dist-info/METADATA")]
            if not meta_names:
                errors.append(f"{wheel_path.name}: missing *.dist-info/METADATA")
            else:
                meta_text = zf.read(meta_names[0]).decode("utf-8", errors="replace")
                desc = _extract_metadata_description(meta_text)
                errors.extend(
                    _verify_readme_text(
                        wheel_path.name, "METADATA", desc, is_root=is_root, expected_hero=expected_hero
                    )
                )
            if require_py_typed and not any(_WHEEL_PY_TYPED_RE.match(n) for n in names):
                errors.append(f"{wheel_path.name}: missing PEP 561 py.typed marker")
            if require_license and not any(_WHEEL_LICENSE_RE.match(n) for n in names):
                errors.append(f"{wheel_path.name}: missing *.dist-info/licenses/LICENSE")
    except (OSError, zipfile.BadZipFile) as exc:
        errors.append(f"{wheel_path.name}: failed to read wheel: {exc}")
    return errors


def _verify_sdist_artifact(
    sdist_path: Path,
    *,
    is_root: bool,
    expected_hero: str,
    require_py_typed: bool,
    require_license: bool,
) -> list[str]:
    errors: list[str] = []
    try:
        with tarfile.open(sdist_path, "r:gz") as tf:
            members = tf.getnames()
            readme_members = [m for m in members if re.match(r"^[^/]+/README\.md$", m)]
            if not readme_members:
                errors.append(f"{sdist_path.name}: missing README.md in sdist")
            else:
                fh = tf.extractfile(readme_members[0])
                if fh is None:
                    errors.append(f"{sdist_path.name}: could not extract README.md from sdist")
                else:
                    sdist_readme = fh.read().decode("utf-8", errors="replace")
                    errors.extend(
                        _verify_readme_text(
                            sdist_path.name,
                            "sdist README.md",
                            sdist_readme,
                            is_root=is_root,
                            expected_hero=expected_hero,
                        )
                    )
            if require_py_typed and not any(_SDIST_PY_TYPED_RE.match(m) for m in members):
                errors.append(f"{sdist_path.name}: missing src/<pkg>/py.typed in sdist")
            if require_license and not any(_SDIST_LICENSE_RE.match(m) for m in members):
                errors.append(f"{sdist_path.name}: missing LICENSE in sdist")
    except (OSError, tarfile.TarError) as exc:
        errors.append(f"{sdist_path.name}: failed to read sdist: {exc}")
    return errors


def verify_artifact_contents(
    wheel_path: Path,
    sdist_path: Path,
    *,
    is_root: bool,
    repo: str = DEFAULT_GITHUB_REPO,
    ref: str = DEFAULT_REF,
    require_py_typed: bool = False,
    require_license: bool = False,
) -> list[str]:
    """Verify wheel & sdist contents (rewritten README/METADATA, optional py.typed & LICENSE)."""
    expected_hero = f"https://raw.githubusercontent.com/{repo}/{ref}/assets/hero.svg"
    return _verify_wheel_artifact(
        wheel_path,
        is_root=is_root,
        expected_hero=expected_hero,
        require_py_typed=require_py_typed,
        require_license=require_license,
    ) + _verify_sdist_artifact(
        sdist_path,
        is_root=is_root,
        expected_hero=expected_hero,
        require_py_typed=require_py_typed,
        require_license=require_license,
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_sha256sums(outdir: Path, artifact_paths: Sequence[Path]) -> Path:
    """Write sorted ``SHA256SUMS.txt`` inside ``outdir`` for ``artifact_paths``."""
    out_file = outdir / "SHA256SUMS.txt"
    lines = [
        f"{_sha256_file(p)}  {p.name}"
        for p in sorted(artifact_paths, key=lambda item: item.name)
    ]
    out_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return out_file


def build_distributions(
    root: Path,
    outdir: Path,
    *,
    ref: str = DEFAULT_REF,
    repo: str = DEFAULT_GITHUB_REPO,
    selected: Sequence[str] | None = None,
    no_isolation: bool = False,
    verify_contents: bool = False,
    require_py_typed: bool = False,
    require_license: bool = False,
    write_sha256: bool = False,
    clean: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """Stage and build all requested packages into ``outdir``."""
    packages = discover_packages(root, selected)
    if not packages:
        raise ValueError(f"no buildable packages found under {root}")

    outdir = outdir.resolve()
    if clean and outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    built_records: list[dict[str, Any]] = []
    all_artifacts: list[Path] = []
    errors: list[str] = []

    for pkg in packages:
        if not quiet:
            kind = "root" if pkg.is_root else "tool"
            print(f"Building {pkg.dist_name} ({kind}, ref={ref})...", flush=True)

        with tempfile.TemporaryDirectory(prefix=f"irontools-stage-{pkg.label}-") as tmp:
            tmp_path = Path(tmp)
            stage_dir = stage_package(pkg, tmp_path / "pkg", repo=repo, ref=ref)
            pkg_out = tmp_path / "out"
            pkg_out.mkdir(parents=True, exist_ok=True)

            cmd = [sys.executable, "-m", "build", "--sdist", "--wheel", "--outdir", str(pkg_out)]
            if no_isolation:
                cmd.append("--no-isolation")
            cmd.append(str(stage_dir))

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0:
                msg = (proc.stderr or proc.stdout or "build failed").strip()[-2000:]
                errors.append(f"{pkg.dist_name}: build failed (rc={proc.returncode}): {msg}")
                built_records.append(
                    {"package": pkg.dist_name, "label": pkg.label, "wheel": None, "sdist": None, "ok": False}
                )
                continue

            wheels = sorted(pkg_out.glob("*.whl"))
            sdists = sorted(pkg_out.glob("*.tar.gz"))
            if len(wheels) != 1 or len(sdists) != 1:
                errors.append(
                    f"{pkg.dist_name}: expected 1 wheel and 1 sdist, got {len(wheels)} wheel(s) and {len(sdists)} sdist(s)"
                )
                built_records.append(
                    {"package": pkg.dist_name, "label": pkg.label, "wheel": None, "sdist": None, "ok": False}
                )
                continue

            dest_wheel = outdir / wheels[0].name
            dest_sdist = outdir / sdists[0].name
            shutil.copy2(wheels[0], dest_wheel)
            shutil.copy2(sdists[0], dest_sdist)
            all_artifacts.extend([dest_wheel, dest_sdist])

            pkg_errors: list[str] = []
            if verify_contents:
                pkg_errors = verify_artifact_contents(
                    dest_wheel,
                    dest_sdist,
                    is_root=pkg.is_root,
                    repo=repo,
                    ref=ref,
                    require_py_typed=require_py_typed,
                    require_license=require_license,
                )
                errors.extend(pkg_errors)

            built_records.append(
                {
                    "package": pkg.dist_name,
                    "label": pkg.label,
                    "is_root": pkg.is_root,
                    "wheel": dest_wheel.name,
                    "sdist": dest_sdist.name,
                    "ok": len(pkg_errors) == 0,
                    "errors": pkg_errors,
                }
            )

    sha256_path: Path | None = None
    if write_sha256 and all_artifacts:
        sha256_path = write_sha256sums(outdir, all_artifacts)

    return {
        "ok": len(errors) == 0,
        "outdir": str(outdir),
        "ref": ref,
        "repo": repo,
        "packages_built": len(built_records),
        "artifacts_built": len(all_artifacts),
        "sha256sums": str(sha256_path) if sha256_path is not None else None,
        "packages": built_records,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_dists.py",
        description="Build staged PyPI-safe wheels and sdists for IronTools without modifying the git worktree.",
    )
    parser.add_argument("--root", default=str(DEFAULT_REPO_ROOT), help="Repository root directory.")
    parser.add_argument("--outdir", default="dist", help="Output directory for built distributions (default: dist).")
    parser.add_argument(
        "--ref",
        default=DEFAULT_REF,
        help="Git ref (branch or tag, e.g. main or v0.1.0) used for rewritten GitHub asset/doc URLs.",
    )
    parser.add_argument(
        "--repo",
        default=DEFAULT_GITHUB_REPO,
        help=f"GitHub owner/repo for rewritten URLs (default: {DEFAULT_GITHUB_REPO}).",
    )
    parser.add_argument(
        "--packages",
        nargs="*",
        default=None,
        help="Optional subset of package names/dirs to build (default: all 15 tools + root irontools).",
    )
    parser.add_argument(
        "--no-isolation",
        action="store_true",
        help="Pass --no-isolation to 'python -m build' (uses installed setuptools/wheel).",
    )
    parser.add_argument(
        "--verify-contents",
        action="store_true",
        help="Inspect every built wheel and sdist for rewritten links and optional markers.",
    )
    parser.add_argument(
        "--require-py-typed",
        action="store_true",
        help="With --verify-contents, fail if any wheel or sdist is missing PEP 561 py.typed.",
    )
    parser.add_argument(
        "--require-license",
        action="store_true",
        help="With --verify-contents, fail if any wheel lacks dist-info/licenses/LICENSE or sdist lacks LICENSE.",
    )
    parser.add_argument(
        "--sha256",
        action="store_true",
        help="Write sorted SHA256SUMS.txt into --outdir.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove existing --outdir contents before building.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON summary to stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return int(exc.code) if isinstance(exc.code, int) else 2

    ref = args.ref.strip()
    repo = args.repo.strip().strip("/")
    if not ref:
        print("error: --ref must not be empty", file=sys.stderr)
        return 2
    if "/" not in repo:
        print(f"error: --repo must be in 'owner/name' format, got {repo!r}", file=sys.stderr)
        return 2

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"error: --root directory does not exist: {root}", file=sys.stderr)
        return 2

    try:
        report = build_distributions(
            root,
            Path(args.outdir),
            ref=ref,
            repo=repo,
            selected=args.packages,
            no_isolation=args.no_isolation,
            verify_contents=args.verify_contents,
            require_py_typed=args.require_py_typed,
            require_license=args.require_license,
            write_sha256=args.sha256,
            clean=args.clean,
            quiet=args.json,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(
            f"\n[{status}] Built {report['artifacts_built']} artifact(s) across "
            f"{report['packages_built']} package(s) in {report['outdir']} (ref={ref})"
        )
        if report["sha256sums"]:
            print(f"  checksums: {report['sha256sums']}")
        if report["errors"]:
            print("Errors:")
            for err in report["errors"]:
                print(f"  - {err}")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
