from __future__ import annotations

import pytest

from environment_cloner.gitignore import IgnoreMatcher, parse_line, translate_glob


def rule_matches(pattern: str, path: str, is_dir: bool = False) -> bool:
    r = parse_line(pattern)
    assert r is not None
    return r.matches(path, is_dir)


@pytest.mark.parametrize(
    "pattern,path,is_dir,expected",
    [
        ("*.log", "a.log", False, True),
        ("*.log", "deep/dir/a.log", False, True),
        ("*.log", "a.log.txt", False, False),
        ("build/", "build", True, True),
        ("build/", "build", False, False),  # dir-only
        ("build/", "src/build", True, True),  # unanchored dir pattern
        ("/build", "build", True, True),
        ("/build", "src/build", True, False),  # anchored
        ("doc/frotz", "doc/frotz", False, True),
        ("doc/frotz", "a/doc/frotz", False, False),  # middle slash anchors
        ("**/foo", "foo", False, True),
        ("**/foo", "a/b/foo", False, True),
        ("**/foo/bar", "x/foo/bar", False, True),
        ("abc/**", "abc/x", False, True),
        ("abc/**", "abc/x/y.z", False, True),
        ("abc/**", "abc", True, False),
        ("a/**/b", "a/b", False, True),
        ("a/**/b", "a/x/b", False, True),
        ("a/**/b", "a/x/y/b", False, True),
        ("a/**/b", "a/x/c", False, False),
        ("file?.txt", "file1.txt", False, True),
        ("file?.txt", "file10.txt", False, False),
        ("file?.txt", "file/.txt", False, False),
        ("[abc].py", "b.py", False, True),
        ("[abc].py", "d.py", False, False),
        ("[!abc].py", "d.py", False, True),
        ("[a-c]x", "bx", False, True),
        ("*.py[cod]", "m.pyc", False, True),
        ("\\#notcomment", "#notcomment", False, True),
        ("\\!important", "!important", False, True),
        ("trailing   ", "trailing", False, True),
        ("space\\ ", "space ", False, True),
        ("*", "anything/at/all", False, True),
        ("foo*bar", "foo/bar", False, False),  # * never crosses '/'
        ("**", "x/y", False, True),
    ],
)
def test_rule_matching(pattern, path, is_dir, expected):
    assert rule_matches(pattern, path, is_dir) is expected


def test_comments_and_blanks():
    assert parse_line("# comment") is None
    assert parse_line("") is None
    assert parse_line("   ") is None
    assert parse_line("/") is None


def test_translate_glob_unterminated_class():
    assert translate_glob("[abc") == r"\[abc"


def make_tree(root, files):
    for rel in files:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")


def test_matcher_negation_and_parent_exclusion(tmp_path):
    (tmp_path / ".gitignore").write_text("*.log\n!keep.log\nlogs/\n!logs/important.log\n", encoding="utf-8")
    make_tree(tmp_path, ["a.log", "keep.log", "logs/important.log", "logs/x.txt", "src/a.py"])
    m = IgnoreMatcher(tmp_path, defaults=())
    assert m.is_ignored("a.log")
    assert not m.is_ignored("keep.log")
    # a file cannot be re-included if its parent directory is excluded
    assert m.is_ignored("logs/important.log")
    assert m.is_ignored("logs/x.txt")
    assert not m.is_ignored("src/a.py")
    assert sorted(m.walk()) == [".gitignore", "keep.log", "src/a.py"]


def test_nested_gitignore_precedence(tmp_path):
    (tmp_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".gitignore").write_text("!special.tmp\n/local-only.txt\n", encoding="utf-8")
    make_tree(tmp_path, ["a.tmp", "sub/b.tmp", "sub/special.tmp", "sub/local-only.txt", "sub/deeper/local-only.txt", "local-only.txt"])
    m = IgnoreMatcher(tmp_path, defaults=())
    files = sorted(m.walk())
    assert "a.tmp" not in files and "sub/b.tmp" not in files
    assert "sub/special.tmp" in files
    assert "sub/local-only.txt" not in files  # anchored to sub/
    assert "sub/deeper/local-only.txt" in files
    assert "local-only.txt" in files
    assert "sub/.gitignore" in m.explain("sub/local-only.txt")


def test_defaults_extra_and_disable(tmp_path):
    make_tree(tmp_path, [".git/config", "node_modules/x/index.js", "pkg/__pycache__/m.pyc", "a.py", "secret.env"])
    (tmp_path / ".gitignore").write_text("a.py\n", encoding="utf-8")
    m = IgnoreMatcher(tmp_path, extra=("*.env",))
    assert sorted(m.walk()) == [".gitignore"]
    m2 = IgnoreMatcher(tmp_path, use_gitignore=False, defaults=(".git/",))
    assert sorted(m2.walk()) == [".gitignore", "a.py", "node_modules/x/index.js", "pkg/__pycache__/m.pyc", "secret.env"]


def test_git_info_exclude(tmp_path):
    make_tree(tmp_path, ["notes.txt", "b.txt"])
    (tmp_path / ".git" / "info").mkdir(parents=True)
    (tmp_path / ".git" / "info" / "exclude").write_text("notes.txt\n", encoding="utf-8")
    m = IgnoreMatcher(tmp_path)
    assert m.is_ignored("notes.txt") and not m.is_ignored("b.txt")


def test_include_overrides(tmp_path):
    make_tree(tmp_path, ["dist/app.js", "x.log"])
    (tmp_path / ".gitignore").write_text("*.log\n", encoding="utf-8")
    m = IgnoreMatcher(tmp_path, include_overrides=("x.log",))
    assert not m.is_ignored("x.log")


def test_explain(tmp_path):
    (tmp_path / ".gitignore").write_text("build/\n", encoding="utf-8")
    make_tree(tmp_path, ["build/out.o", "src/a.c"])
    m = IgnoreMatcher(tmp_path, defaults=())
    assert m.explain("build/out.o").startswith("ignored: parent build/")
    assert m.explain("src/a.c") == "not ignored: no rule matched"
    assert m.is_ignored("") is False


def test_anchored_double_star_bom_and_dot_slash(tmp_path):
    # /** matches both top-level and nested paths per gitignore(5)
    assert rule_matches("/**", "a", False)
    assert rule_matches("/**", "a/b/c.txt", False)
    # escaped backslash before trailing space does NOT keep the trailing space
    assert rule_matches("foo\\\\   ", "foo\\", False)
    assert not rule_matches("foo\\\\   ", "foo\\ ", False)
    # UTF-8 BOM in .gitignore does not break the first rule, and ./ paths normalize
    (tmp_path / ".gitignore").write_bytes("\ufeffbuild/\n".encode("utf-8"))
    make_tree(tmp_path, ["build/out.o", "src/a.py"])
    m = IgnoreMatcher(tmp_path, defaults=())
    assert m.is_ignored("build/out.o")
    assert m.is_ignored("./build/out.o")
    assert m.explain("./build/out.o").startswith("ignored: parent build/")
