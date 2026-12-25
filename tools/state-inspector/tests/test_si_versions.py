from __future__ import annotations

import pytest

from state_inspector.parsers.versions import (
    Version,
    evaluate_marker,
    parse_version,
    pep440_satisfies,
    range_satisfies,
    satisfies,
)


@pytest.mark.parametrize(
    "a,b",
    [
        ("1.0", "1.0.0"),
        ("1.0.0", "1"),
        ("v2.1", "2.1.0"),
    ],
)
def test_version_equality_ignores_trailing_zeros(a, b):
    assert Version.parse(a) == Version.parse(b)


def test_version_ordering():
    order = ["1.0.dev1", "1.0a1", "1.0b2", "1.0rc1", "1.0", "1.0.post1", "1.1", "2.0"]
    parsed = [Version.parse(v) for v in order]
    assert parsed == sorted(parsed)
    assert Version.parse("1.0.0-beta.2").is_prerelease
    assert Version.parse("10.0") > Version.parse("9.9.9")


def test_parse_version_invalid():
    assert parse_version("not-a-version") is None


@pytest.mark.parametrize(
    "version,spec,ok",
    [
        ("2.31.0", ">=2.0,<3", True),
        ("3.0.0", ">=2.0,<3", False),
        ("1.4.2", "~=1.4", True),
        ("2.0", "~=1.4", False),
        ("1.4.5", "~=1.4.2", True),
        ("1.5.0", "~=1.4.2", False),
        ("1.2.7", "==1.2.*", True),
        ("1.3.0", "==1.2.*", False),
        ("1.3.0", "!=1.2.*", True),
        ("2.0", "!=2.0", False),
        ("1.0+local", "==1.0", True),
        ("3.0rc1", "<3.0", False),
        ("1.0", "", True),
        ("1.0", "===1.0", True),
    ],
)
def test_pep440(version, spec, ok):
    assert pep440_satisfies(version, spec) is ok


@pytest.mark.parametrize(
    "version,spec,ok",
    [
        ("1.2.3", "^1.2.0", True),
        ("2.0.0", "^1.2.0", False),
        ("0.2.5", "^0.2.3", True),
        ("0.3.0", "^0.2.3", False),
        ("0.0.3", "^0.0.3", True),
        ("0.0.4", "^0.0.3", False),
        ("1.2.9", "~1.2.3", True),
        ("1.3.0", "~1.2.3", False),
        ("1.9.0", "1.x", True),
        ("2.0.0", "1.x", False),
        ("1.5.0", ">=1.2.0 <2.0.0", True),
        ("2.5.0", ">=1.2.0 <2.0.0", False),
        ("3.1.0", "^1.0.0 || ^3.0.0", True),
        ("1.5.0", "1.0.0 - 2.0.0", True),
        ("2.0.1", "1.0.0 - 2.0.0", False),
        ("2.3.9", "1.0 - 2.3", True),
        ("2.4.0", "1.0 - 2.3", False),
        ("4.17.21", "*", True),
        ("1.2.3", "1.2.3", True),
        ("1.2.4", "1.2.3", False),
        ("1.2.9", "1.2", True),
        ("1.3.0", ">1.2", True),
        ("1.2.9", ">1.2", False),
        ("1.2.9", "<=1.2", True),
        ("1.3.0", "<=1.2", False),
        ("1.2.0", ">= 1.2", True),
    ],
)
def test_npm_ranges(version, spec, ok):
    assert range_satisfies(version, spec) is ok


def test_cargo_bare_version_is_caret():
    assert satisfies("1.4.0", "1.2", "cargo") is True
    assert satisfies("2.0.0", "1.2", "cargo") is False
    assert satisfies("1.2.5", "=1.2.5", "cargo") is True


def test_poetry_style_in_python():
    assert satisfies("1.9.0", "^1.2", "python") is True
    assert satisfies("2.0.0", "^1.2", "python") is False
    assert satisfies("1.2.0", "1.2", "python") is True
    assert satisfies("1.2.1", "1.2", "python") is False


def test_satisfies_undecidable():
    assert satisfies("1.0.0", "github:user/repo", "npm") is None
    assert satisfies("1.0.0", "file:../lib", "npm") is None
    assert satisfies("garbage", ">=1", "python") is None


def test_go_minimum_version():
    assert satisfies("v1.9.1", "v1.9.0", "go") is True
    assert satisfies("v1.8.0", "v1.9.0", "go") is False


@pytest.mark.parametrize(
    "marker,env,expected",
    [
        ('python_version >= "3.8"', {"python_version": "3.11"}, True),
        ('python_version < "3.8"', {"python_version": "3.11"}, False),
        ('python_version >= "3.10"', {"python_version": "3.9"}, False),
        ('sys_platform == "win32"', {"sys_platform": "linux"}, False),
        ('sys_platform == "win32" or sys_platform == "linux"', {"sys_platform": "linux"}, True),
        ('(os_name == "nt" and python_version > "3.6") or extra == "dev"', {"os_name": "posix", "extra": "dev"}, True),
        ('extra == "docs"', {"extra": ""}, False),
        ('"linux" in sys_platform', {"sys_platform": "linux2"}, True),
        ("platform_system != 'Windows'", {"platform_system": "Darwin"}, True),
    ],
)
def test_markers(marker, env, expected):
    assert evaluate_marker(marker, env) is expected


def test_marker_bad_syntax():
    for bad in ('python_version >= "3.8" $$', "", '(python_version >= "3.8"', 'python_version >= "3.8")', 'python_version >= "3.8" extra', "a b c"):
        with pytest.raises((ValueError, IndexError)):
            evaluate_marker(bad)


def test_version_local_hyphen_not_prerelease():
    v = Version.parse("1.0.0+foo-bar")
    assert not v.is_prerelease
    assert v.local == "foo-bar"
    assert Version.parse("1.0.0-canary.1").is_prerelease


@pytest.mark.parametrize(
    "version,spec,ok",
    [
        ("1.0+foo", "==1.0+bar", False),
        ("1.0+foo", "==1.0+FOO", True),
        ("1.0+foo", "!=1.0+bar", True),
        ("1.0", "==1.0+bar", False),
        ("3.0.0rc1", "<3.0", False),
        ("1.0.post1", ">1.0", False),
        ("1!1.2.3", "==1!1.2.*", True),
        ("1.2.3", "==1!1.2.*", False),
    ],
)
def test_pep440_edge_cases(version, spec, ok):
    assert pep440_satisfies(version, spec) is ok


def test_pep440_invalid_wildcards_raise():
    with pytest.raises(ValueError):
        pep440_satisfies("1.2.3", ">=1.2.*")
    with pytest.raises(ValueError):
        pep440_satisfies("1.2.3", "==abc.*")


def test_npm_hyphen_wildcard_upper():
    assert range_satisfies("2.5.0", "1.0.0 - *") is True
    assert range_satisfies("0.9.0", "1.0.0 - *") is False


def test_marker_wildcard_and_reversed_operands():
    assert evaluate_marker('python_version == "3.10.*"', {"python_version": "3.10"}) is True
    assert evaluate_marker('python_version == "3.10.*"', {"python_version": "3.11"}) is False
    assert evaluate_marker('"3.8" <= python_version', {"python_version": "3.11"}) is True
    assert evaluate_marker('"3.12" <= python_version', {"python_version": "3.11"}) is False
