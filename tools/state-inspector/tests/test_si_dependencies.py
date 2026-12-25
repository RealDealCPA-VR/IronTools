from __future__ import annotations

import importlib.metadata as md
import json
from pathlib import Path

from state_inspector.collectors import CollectContext, collect
from state_inspector.collectors.dependencies import (
    analyze_dependencies,
    detect_project_python,
    installed_npm_packages,
    installed_python_packages,
)

PYTEST_VERSION = md.version("pytest")


def make_project(root: Path) -> Path:
    (root / "requirements.txt").write_text(
        "pytest>=1.0\n"
        "zz-definitely-not-installed-pkg>=1.0\n"
        'zz-windows-only-missing ; sys_platform == "never-a-platform"\n',
        encoding="utf-8",
    )
    (root / "requirements-dev.txt").write_text("zz-dev-tool-missing\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\ndependencies = ["pytest<1"]\n'
        '[project.optional-dependencies]\nextra1 = ["zz-optional-missing"]\n',
        encoding="utf-8",
    )
    (root / "poetry.lock").write_text(f'[[package]]\nname = "pytest"\nversion = "0.0.1"\n', encoding="utf-8")
    web = root / "web"
    (web / "node_modules" / "express").mkdir(parents=True)
    (web / "node_modules" / "@scope" / "util").mkdir(parents=True)
    (web / "package.json").write_text(json.dumps({
        "dependencies": {"express": "^4.18.0", "left-pad": "^1.3.0", "@scope/util": "^2.0.0"},
        "devDependencies": {"jest": "^29.0.0"},
        "peerDependencies": {"react": ">=17"},
    }), encoding="utf-8")
    (web / "node_modules" / "express" / "package.json").write_text('{"name": "express", "version": "4.19.2"}', encoding="utf-8")
    (web / "node_modules" / "@scope" / "util" / "package.json").write_text('{"name": "@scope/util", "version": "1.9.0"}', encoding="utf-8")
    (web / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {
        "node_modules/express": {"version": "3.0.0"}, "node_modules/left-pad": {"version": "1.3.0"}}}), encoding="utf-8")
    other = root / "svc"
    other.mkdir()
    (other / "package.json").write_text('{"dependencies": {"lodash": "^4"}}', encoding="utf-8")
    return root


def issues_by(report):
    return {(i.ecosystem, i.name, i.issue): i for i in report.issues}


def test_analyze_dependencies_python_and_npm(tmp_path):
    rep = analyze_dependencies(make_project(tmp_path))
    assert "requirements.txt" in rep.manifests and "web/package.json" in rep.manifests and "poetry.lock" in rep.manifests
    assert "python" in rep.checked_ecosystems and "npm" in rep.checked_ecosystems
    iss = issues_by(rep)
    missing = iss[("python", "zz-definitely-not-installed-pkg", "missing")]
    assert missing.severity == "error"
    assert iss[("python", "zz-dev-tool-missing", "missing")].severity == "warning"
    assert iss[("python", "zz-optional-missing", "missing")].severity == "info"
    assert ("python", "zz-windows-only-missing", "missing") not in iss  # marker false
    mm = iss[("python", "pytest", "version_mismatch")]
    assert mm.installed == PYTEST_VERSION and mm.spec == "<1"
    assert ("python", "pytest", "lock_drift") in iss
    assert ("python", "pytest", "lock_mismatch") in iss  # lock 0.0.1 does not satisfy >=1.0
    # npm
    assert iss[("npm", "left-pad", "missing")].severity == "error"
    assert iss[("npm", "jest", "missing")].severity == "warning"
    assert ("npm", "react", "missing") not in iss  # peer deps are not required
    um = iss[("npm", "@scope/util", "version_mismatch")]
    assert um.installed == "1.9.0"
    assert ("npm", "express", "lock_mismatch") in iss  # lock says 3.0.0 vs ^4.18.0
    assert ("npm", "express", "version_mismatch") not in iss
    assert iss[("npm", "node_modules (svc)", "not_installed")].severity == "warning"
    # errors sort first
    assert rep.issues[0].severity == "error"
    locked = {d.name: d.locked_version for d in rep.declared}
    assert locked["express"] == "3.0.0" and locked["pytest"] == "0.0.1"


def test_analyze_dependencies_no_check(tmp_path):
    rep = analyze_dependencies(make_project(tmp_path), check_installed=False)
    assert rep.installed == [] and rep.checked_ecosystems == []
    assert all(i.issue in ("lock_mismatch",) for i in rep.issues)


def test_bad_manifest_is_reported_not_raised(tmp_path):
    (tmp_path / "package.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    rep = analyze_dependencies(tmp_path)
    assert any(i.issue == "parse_error" and i.name == "package.json" for i in rep.issues)
    assert any(d.name == "pytest" for d in rep.declared)


def test_installed_python_packages_current_and_subprocess():
    from state_inspector.runner import FakeRunner

    cur = installed_python_packages()
    assert any(p.name.lower() == "pytest" for p in cur)
    fake = FakeRunner({"python -I -c": '[["Requests", "2.31.0", "/venv/lib"], ["requests", "1.0", "/other"], ["idna", "3.6", ""]]\n'})
    ctx = CollectContext(runner=fake)
    pkgs = installed_python_packages("/venv/bin/python", ctx)
    assert [(p.name, p.version) for p in pkgs] == [("idna", "3.6"), ("Requests", "2.31.0")]  # first wins
    assert fake.calls[0][0] == "/venv/bin/python"


def test_installed_python_packages_subprocess_failure():
    import pytest

    from state_inspector.runner import FakeRunner

    with pytest.raises(RuntimeError):
        installed_python_packages("/nope/python", CollectContext(runner=FakeRunner({})))


def test_installed_npm_packages(tmp_path):
    assert installed_npm_packages(tmp_path) is None
    make_project(tmp_path)
    names = {p.name: p.version for p in installed_npm_packages(tmp_path / "web")}
    assert names == {"express": "4.19.2", "@scope/util": "1.9.0"}


def test_detect_project_python(tmp_path):
    assert detect_project_python(tmp_path) is None
    p = tmp_path / ".venv" / "bin"
    p.mkdir(parents=True)
    (p / "python").write_text("")
    assert detect_project_python(tmp_path) == str(p / "python")


def test_dependencies_collector(tmp_path):
    make_project(tmp_path)
    res = collect("dependencies", CollectContext(root=tmp_path, use_psutil=False, options={"include_installed": False}))
    assert res.ok
    assert res.data["installed"] == []
    assert res.data["issues"]
    res = collect("dependencies", CollectContext(root=tmp_path / "svc" / "..", use_psutil=False))
    assert res.ok
    empty = tmp_path / "empty"
    empty.mkdir()
    res = collect("dependencies", CollectContext(root=empty))
    assert res.ok and res.warnings and "no dependency manifests" in res.warnings[0]


def test_runtime_missing_upgrades_dev_warning_and_sorts_before_parse_error(tmp_path):
    # requirements-dev.txt sorts before requirements.txt because '-' (45) < '.' (46)
    (tmp_path / "requirements-dev.txt").write_text("zz-shared-missing-pkg>=1.0\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("zz-shared-missing-pkg>=1.0\n", encoding="utf-8")
    (tmp_path / "package.json").write_text("{broken json", encoding="utf-8")
    rep = analyze_dependencies(tmp_path)
    iss = issues_by(rep)
    assert iss[("python", "zz-shared-missing-pkg", "missing")].severity == "error"
    assert rep.issues[0].severity == "error"


def test_npm_lock_drift_and_bom_lockfiles(tmp_path):
    (tmp_path / "package.json").write_text('{"dependencies": {"express": "^4.18.0"}}', encoding="utf-8")
    (tmp_path / "package-lock.json").write_text(
        '\ufeff{"lockfileVersion": 3, "packages": {"node_modules/express": {"version": "4.18.1"}}}',
        encoding="utf-8",
    )
    (tmp_path / "node_modules" / "express").mkdir(parents=True)
    (tmp_path / "node_modules" / "express" / "package.json").write_text(
        '{"name": "express", "version": "4.19.2"}', encoding="utf-8"
    )
    (tmp_path / "requirements.txt").write_text("pytest>=1.0\n", encoding="utf-8")
    (tmp_path / "poetry.lock").write_text('\ufeff[[package]]\nname = "pytest"\nversion = "0.0.1"\n', encoding="utf-8")
    rep = analyze_dependencies(tmp_path)
    iss = issues_by(rep)
    assert ("npm", "express", "lock_drift") in iss
    assert ("python", "pytest", "lock_drift") in iss


def test_installed_python_packages_empty_stdout():
    import pytest

    from state_inspector.runner import FakeRunner

    with pytest.raises(RuntimeError, match="empty output"):
        installed_python_packages("/venv/bin/python", CollectContext(runner=FakeRunner({"python -I -c": "   \n"})))
