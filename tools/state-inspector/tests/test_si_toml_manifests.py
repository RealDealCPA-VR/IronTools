from __future__ import annotations

import json

import pytest

from state_inspector.parsers import toml
from state_inspector.parsers.manifests import (
    find_manifests,
    normalize_name,
    parse_cargo_toml,
    parse_go_mod,
    parse_package_json,
    parse_package_lock,
    parse_pipfile,
    parse_pyproject,
    parse_requirement,
    parse_requirements_txt,
    parse_setup_cfg,
    parse_toml_lock,
)

TOML_DOC = '''
# comment
title = "demo"
count = 3
ratio = 0.5
enabled = true
dotted.key = "x"
literal = 'C:\\path'
multi = """
line1
line2"""
arr = [
  "a",  # trailing comment
  "b",
]
inline = { version = "1.0", features = ["x", "y"] }

[tool.poetry.dependencies]
python = "^3.10"
requests = "^2.31"

[[package]]
name = "alpha"
version = "1.0.0"

[[package]]
name = "Beta_Pkg"
version = "2.0.0"

[package.metadata]
note = "attached to last package"
'''


@pytest.mark.parametrize("loader", [toml.loads, toml.loads_fallback])
def test_toml_parsers_agree(loader):
    d = loader(TOML_DOC)
    assert d["title"] == "demo" and d["count"] == 3 and d["ratio"] == 0.5 and d["enabled"] is True
    assert d["dotted"]["key"] == "x"
    assert d["literal"] == "C:\\path"
    assert d["multi"] == "line1\nline2"
    assert d["arr"] == ["a", "b"]
    assert d["inline"] == {"version": "1.0", "features": ["x", "y"]}
    assert d["tool"]["poetry"]["dependencies"]["requests"] == "^2.31"
    assert [p["name"] for p in d["package"]] == ["alpha", "Beta_Pkg"]
    assert d["package"][1]["metadata"]["note"] == "attached to last package"


def test_toml_fallback_errors():
    with pytest.raises(toml.TomlError):
        toml.loads_fallback('key = "unterminated\n')
    with pytest.raises(toml.TomlError):
        toml.loads_fallback("[table\n")


def test_toml_fallback_escapes():
    d = toml.loads_fallback('a = "tab\\there \\u00e9"\n')
    assert d["a"] == "tab\there \u00e9"


@pytest.mark.parametrize("loader", [toml.loads, toml.loads_fallback])
def test_toml_bom_and_uniform_error(loader):
    assert loader("\ufefftitle = 'ok'\n")["title"] == "ok"
    with pytest.raises(toml.TomlError):
        loader("[unclosed\n")


def test_toml_fallback_edge_cases():
    d = toml.loads_fallback(
        'q4 = """hello""""\n'
        "l4 = '''world''''\n"
        'cont = """foo\\   \n   bar"""\n'
        "dt = 2024-01-02 12:34:56Z\n"
        "hexn = 0x10\n"
    )
    assert d["q4"] == 'hello"'
    assert d["l4"] == "world'"
    assert d["cont"] == "foobar"
    assert d["dt"] == "2024-01-02 12:34:56Z"
    assert d["hexn"] == 16
    for bad in ('a = "\\', 'a = "\\uZZZZ"', 'a = """\\', "n = 0xZZ\n", "a = 'line1\nline2'\n"):
        with pytest.raises(toml.TomlError):
            toml.loads_fallback(bad)


def test_normalize_name():
    assert normalize_name("Foo_Bar.baz") == "foo-bar-baz"


@pytest.mark.parametrize(
    "line,name,spec,extras,marker",
    [
        ("requests>=2.0,<3", "requests", ">=2.0,<3", [], None),
        ("requests [security, socks] >= 2.0", "requests", ">=2.0", ["security", "socks"], None),
        ('pywin32>=300; sys_platform == "win32"', "pywin32", ">=300", [], 'sys_platform == "win32"'),
        ("Django (>=4.0)", "Django", ">=4.0", [], None),
        ("flask", "flask", "", [], None),
    ],
)
def test_parse_requirement(line, name, spec, extras, marker):
    r = parse_requirement(line)
    assert (r["name"], r["spec"], r["extras"], r["marker"]) == (name, spec, extras, marker)


def test_parse_requirement_url_and_garbage():
    r = parse_requirement("pkg @ https://example.com/pkg.whl")
    assert r["url"] == "https://example.com/pkg.whl"
    assert parse_requirement("# comment") is None
    assert parse_requirement("weird thing here") is None


def test_requirements_txt_with_includes(tmp_path):
    (tmp_path / "base.txt").write_text("requests==2.31.0\n", encoding="utf-8")
    (tmp_path / "requirements-dev.txt").write_text(
        "-r base.txt\n"
        "-c constraints.txt\n"
        "--index-url https://example.invalid/simple\n"
        "pytest>=7 \\\n    --hash=sha256:abc\n"
        "-e git+https://example.invalid/x.git#egg=localpkg\n"
        "black ; python_version >= '3.8'  # formatter\n",
        encoding="utf-8",
    )
    deps = parse_requirements_txt((tmp_path / "requirements-dev.txt").read_text(), "requirements-dev.txt", tmp_path)
    names = {d.name: d for d in deps}
    assert set(names) == {"requests", "pytest", "localpkg", "black"}
    assert names["requests"].spec == "==2.31.0" and names["requests"].source == "base.txt"
    assert names["pytest"].kind == "dev" and names["pytest"].spec == ">=7"
    assert names["black"].marker == "python_version >= '3.8'"


def test_requirements_include_cycle(tmp_path):
    (tmp_path / "a.txt").write_text("-r b.txt\nalpha\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("-r a.txt\nbeta\n", encoding="utf-8")
    deps = parse_requirements_txt((tmp_path / "a.txt").read_text(), "a.txt", tmp_path, {str((tmp_path / "a.txt").resolve())})
    assert sorted(d.name for d in deps) == ["alpha", "beta"]


def test_pyproject_pep621_groups_and_poetry():
    text = '''
[build-system]
requires = ["setuptools>=61"]

[project]
name = "demo"
dependencies = ["requests>=2", "click"]

[project.optional-dependencies]
docs = ["mkdocs>=1.5"]

[dependency-groups]
dev = ["pytest>=7"]

[tool.poetry.dependencies]
python = "^3.10"
httpx = {version = "^0.27", optional = true}
rich = "*"

[tool.poetry.group.lint.dependencies]
ruff = "^0.5"
'''
    deps = {(d.name, d.kind): d for d in parse_pyproject(text)}
    assert ("requests", "runtime") in deps and deps[("requests", "runtime")].spec == ">=2"
    assert ("mkdocs", "optional:docs") in deps
    assert ("pytest", "dev") in deps
    assert ("setuptools", "build") in deps
    assert ("httpx", "optional:poetry") in deps and deps[("httpx", "optional:poetry")].spec == "^0.27"
    assert ("rich", "runtime") in deps and deps[("rich", "runtime")].spec == ""
    assert ("ruff", "group:lint") in deps
    assert not any(n == "python" for n, _ in deps)


def test_setup_cfg():
    text = """
[options]
install_requires =
    requests>=2.0
    click
setup_requires = setuptools_scm

[options.extras_require]
test =
    pytest
"""
    deps = {(d.name, d.kind) for d in parse_setup_cfg(text)}
    assert deps == {("requests", "runtime"), ("click", "runtime"), ("pytest", "optional:test"), ("setuptools_scm", "build")}


def test_pipfile():
    deps = {(d.name, d.kind, d.spec) for d in parse_pipfile('[packages]\nrequests = "*"\nflask = ">=2"\n[dev-packages]\npytest = {version = ">=7"}\n')}
    assert deps == {("requests", "runtime", ""), ("flask", "runtime", ">=2"), ("pytest", "dev", ">=7")}


def test_package_json_and_lock():
    pkg = {"dependencies": {"express": "^4.18.0"}, "devDependencies": {"jest": "~29.0.0"}, "peerDependencies": {"react": ">=17"}, "optionalDependencies": {"fsevents": "*"}}
    deps = {(d.name, d.kind) for d in parse_package_json(json.dumps(pkg))}
    assert deps == {("express", "runtime"), ("jest", "dev"), ("react", "peer"), ("fsevents", "optional:npm")}
    lock3 = {"lockfileVersion": 3, "packages": {"": {"name": "x"}, "node_modules/express": {"version": "4.18.2"},
             "node_modules/@scope/pkg": {"version": "1.0.0"}, "node_modules/express/node_modules/debug": {"version": "2.6.9"}}}
    assert parse_package_lock(json.dumps(lock3)) == {"express": "4.18.2", "@scope/pkg": "1.0.0"}
    lock1 = {"lockfileVersion": 1, "dependencies": {"lodash": {"version": "4.17.21"}}}
    assert parse_package_lock(json.dumps(lock1)) == {"lodash": "4.17.21"}


def test_toml_lock():
    text = '[[package]]\nname = "Requests"\nversion = "2.31.0"\n\n[[package]]\nname = "idna"\nversion = "3.6"\n'
    assert parse_toml_lock(text) == {"requests": "2.31.0", "idna": "3.6"}


def test_go_mod():
    text = """module example.com/app

go 1.22
toolchain go1.22.3

require github.com/pkg/errors v0.9.1

require (
\tgolang.org/x/sync v0.7.0
\tgithub.com/stretchr/testify v1.9.0 // indirect
)

replace (
\tfoo => ../foo
)
"""
    meta, deps = parse_go_mod(text)
    assert meta == {"module": "example.com/app", "go": "1.22", "toolchain": "go1.22.3"}
    by = {d.name: d for d in deps}
    assert set(by) == {"github.com/pkg/errors", "golang.org/x/sync", "github.com/stretchr/testify"}
    assert by["github.com/stretchr/testify"].kind == "indirect"
    assert by["golang.org/x/sync"].locked_version == "v0.7.0"


def test_cargo_toml():
    text = """
[package]
name = "app"

[dependencies]
serde = { version = "1.0", features = ["derive"] }
tokio = "1.37"
local = { path = "../local" }
renamed = { package = "real-name", version = "0.3", optional = true }

[dev-dependencies]
criterion = "0.5"

[target.'cfg(windows)'.dependencies]
winapi = "0.3"
"""
    deps = {(d.name, d.kind, d.spec) for d in parse_cargo_toml(text)}
    assert ("serde", "runtime", "1.0") in deps
    assert ("tokio", "runtime", "1.37") in deps
    assert ("local", "runtime", "@ ../local") in deps
    assert ("real-name", "optional:cargo", "0.3") in deps
    assert ("criterion", "dev", "0.5") in deps
    assert ("winapi", "runtime", "0.3") in deps


def test_find_manifests(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    (tmp_path / "requirements.txt").write_text("a\n")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text("{}")
    (tmp_path / "web" / "package-lock.json").write_text("{}")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "package.json").write_text("{}")
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements" / "prod.txt").write_text("b\n")
    found = sorted(str(p.relative_to(tmp_path)).replace("\\", "/") for p in find_manifests(tmp_path))
    assert found == ["pyproject.toml", "requirements.txt", "requirements/prod.txt", "web/package-lock.json", "web/package.json"]


def test_requirements_bom_tabs_equals_and_hash_space(tmp_path):
    (tmp_path / "base.txt").write_text("\ufeffrequests>=2.0\t# inline tab comment\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text(
        "\ufeff--requirement=base.txt\n"
        "click>=8.0 --hash sha256:deadbeef\n",
        encoding="utf-8",
    )
    deps = parse_requirements_txt((tmp_path / "requirements.txt").read_text(encoding="utf-8"), "requirements.txt", tmp_path)
    assert {(d.name, d.spec) for d in deps} == {("requests", ">=2.0"), ("click", ">=8.0")}


def test_package_json_and_lock_validation_and_workspace_precedence():
    with pytest.raises(ValueError):
        parse_package_json("[]")
    with pytest.raises(ValueError):
        parse_package_lock("[]")
    lock = {
        "lockfileVersion": 3,
        "packages": {
            "packages/app/node_modules/express": {"version": "4.0.0"},
            "node_modules/express": {"version": "4.19.2"},
            "packages/app/node_modules/only-ws": {"version": "1.2.3"},
        },
    }
    assert parse_package_lock(json.dumps(lock)) == {"express": "4.19.2", "only-ws": "1.2.3"}
