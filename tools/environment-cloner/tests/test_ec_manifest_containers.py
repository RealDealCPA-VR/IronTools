from __future__ import annotations

import copy
import json
import sys

import pytest

from environment_cloner.containers import generate_devcontainer, generate_dockerfile, generate_dockerignore, write_container_files
from environment_cloner.manifest import ManifestError, capture_manifest, drift, load_manifest, render_drift, save_manifest, validate_manifest
from environment_cloner.masking import is_secret, mask_env, select_env


def test_capture_manifest(project):
    env = {"LANG": "C.UTF-8", "PYTHONHASHSEED": "0", "APP_API_TOKEN": "abc123", "HOME": "/home/x", "APP_DB": "postgres://u:pw@h/db"}
    m = capture_manifest(project, environ=env)
    assert validate_manifest(m) == []
    paths = [f["path"] for f in m["files"]]
    assert paths == sorted(paths)
    assert "README.md" in paths and "src/pkg/core.py" in paths and "keep.log" in paths and "data/blob.bin" in paths
    for excluded in ("build/out.bin", "app.log", "secret.txt", "src/scratch.tmp"):
        assert excluded not in paths
    assert m["totals"]["files"] == len(paths)
    assert m["env"]["LANG"] == "C.UTF-8" and "HOME" not in m["env"]
    assert "abc123" not in m["env"]["APP_API_TOKEN"]
    assert m["env"]["APP_DB"] == "postgres://u:****@h/db"
    assert m["python"]["version"] == "{0}.{1}.{2}".format(*sys.version_info[:3])
    assert any(d["name"].lower() == "pytest" for d in m["distributions"])
    assert isinstance(m["git"]["is_repo"], bool)
    assert m["os"]["platform"] == sys.platform


def test_capture_no_files_and_errors(project, tmp_path):
    m = capture_manifest(project, include_files=False, environ={})
    assert m["files"] == [] and m["env"] == {}
    with pytest.raises(ManifestError):
        capture_manifest(tmp_path / "nope")


def test_capture_with_broken_interpreter(project):
    m = capture_manifest(project, python=str(project / "no-python"), environ={})
    assert "error" in m["python"] and m["distributions"] == []


def test_save_load_validate(project, tmp_path):
    m = capture_manifest(project, environ={})
    p = save_manifest(m, tmp_path / "m" / "manifest.json")
    assert load_manifest(p) == m
    p.write_text(json.dumps({"schema": "x"}))
    with pytest.raises(ManifestError):
        load_manifest(p)
    with pytest.raises(ManifestError):
        load_manifest(tmp_path / "missing.json")
    assert validate_manifest([]) == ["manifest must be a JSON object"]


def test_drift(project):
    a = capture_manifest(project, environ={"LANG": "C"})
    assert drift(a, copy.deepcopy(a))["identical"] is True
    assert render_drift(drift(a, a)).startswith("no drift")
    b = copy.deepcopy(a)
    b["os"]["system"] = "Plan9"
    b["python"]["version"] = "3.99.0"
    b["distributions"] = [d for d in b["distributions"] if d["name"].lower() != "pytest"] + [{"name": "newpkg", "version": "1.0"}]
    b["distributions"][0] = {**b["distributions"][0], "version": "0.0.0-changed"}
    b["env"] = {"LANG": "de_DE", "TZ": "UTC"}
    b["files"] = b["files"][1:] + [{"path": "zzz.txt", "size": 1, "sha256": "0" * 64, "mode": 420}]
    b["files"][0] = {**b["files"][0], "sha256": "f" * 64}
    b["git"] = {"is_repo": True, "head": "abc", "branch": "main", "dirty": True}
    r = drift(a, b)
    assert not r["identical"]
    assert r["os"]["system"]["to"] == "Plan9"
    assert r["python"]["version"]["to"] == "3.99.0"
    assert "pytest" in r["packages"]["removed"] and "newpkg" in r["packages"]["added"]
    assert len(r["packages"]["changed"]) == 1
    assert r["env"]["changed"]["LANG"] == {"from": "C", "to": "de_DE"} and r["env"]["added"] == {"TZ": "UTC"}
    assert r["files"]["added"] == ["zzz.txt"] and len(r["files"]["removed"]) == 1 and len(r["files"]["modified"]) == 1
    assert r["git"]["is_repo"]["to"] is True
    text = render_drift(r)
    assert "+ packages newpkg 1.0" in text and "- packages pytest" in text and "+ file zzz.txt" in text
    assert "files" not in drift(a, b, ignore_files=True)


def test_masking():
    assert is_secret("GITHUB_TOKEN", "x") and is_secret("X", "ghp_" + "a" * 30)
    assert not is_secret("LANG", "C") and not is_secret("PATH", "/bin")
    assert mask_env("DB_PASSWORD", "hunter2") == "****(7 chars)"
    assert select_env({"LC_ALL": "C", "lc_ctype": "x", "OTHER": "1"}, ["LC_*"]) == {"LC_ALL": "C", "lc_ctype": "x"}
    assert select_env({"APP_SECRET": "s"}, ["APP_*"], mask_secrets=False) == {"APP_SECRET": "s"}


def manifest_for(files, **extra):
    base = {"schema": "irontools.environment-cloner/manifest", "version": 1, "source": "/work/shop",
            "python": {"version": "3.11.7", "implementation": "CPython"}, "os": {"system": "Linux"},
            "distributions": [{"name": "Django", "version": "5.0.1"}, {"name": "pip", "version": "24.0"}],
            "env": {"DJANGO_SETTINGS_MODULE": "shop.settings", "APP_TOKEN": "****(9 chars)", "VIRTUAL_ENV": "/home/x/.venv"},
            "git": {"is_repo": True}, "excludes": {"defaults": [".git/", "__pycache__/", "*.py[cod]"], "extra": ["data/"]},
            "files": [{"path": p, "size": 1, "sha256": "0" * 64, "mode": 420} for p in files]}
    base.update(extra)
    return base


def test_dockerfile_requirements_strategy():
    df = generate_dockerfile(manifest_for(["requirements.txt", "manage.py"]))
    assert "FROM python:3.11-slim" in df
    assert "COPY requirements.txt ./requirements.txt" in df and "pip install -r requirements.txt" in df
    assert 'ENV DJANGO_SETTINGS_MODULE="shop.settings"' in df
    assert "APP_TOKEN" not in df and "VIRTUAL_ENV" not in df
    assert 'CMD ["python", "manage.py"]' in df
    assert "install -y --no-install-recommends git" in df


def test_dockerfile_pyproject_node_and_pins(tmp_path):
    df = generate_dockerfile(manifest_for(["pyproject.toml", "package.json", "package-lock.json"]))
    assert "pip install ." in df and "npm ci" in df and 'CMD ["npm", "start"]' in df and "nodejs" in df
    m = manifest_for(["src/x.py"], python={"version": "3.10.2", "implementation": "PyPy"})
    df = generate_dockerfile(m)
    assert df.startswith("# syntax") and "FROM pypy:3" in df and "requirements.lock.txt" in df
    written = write_container_files(m, tmp_path / "out", devcontainer=True)
    names = sorted(p.name for p in written)
    assert names == [".dockerignore", "Dockerfile", "devcontainer.json", "requirements.lock.txt"]
    lock = (tmp_path / "out" / "requirements.lock.txt").read_text()
    assert lock.strip() == "Django==5.0.1"  # pip is skipped
    dc = json.loads((tmp_path / "out" / ".devcontainer" / "devcontainer.json").read_text())
    assert dc["build"]["dockerfile"] == "../Dockerfile"
    assert generate_dockerfile(m, base_image="custom:1").count("FROM custom:1") == 1


def test_dockerignore_and_devcontainer_image():
    di = generate_dockerignore(manifest_for([]))
    lines = di.splitlines()
    assert ".git" in lines and "__pycache__" in lines and "**/__pycache__" in lines and "*.py[cod]" in lines and "data" in lines
    dc = generate_devcontainer(manifest_for(["requirements.txt", "package.json"]), use_dockerfile=False)
    assert dc["image"].endswith("python:3.11")
    assert dc["postCreateCommand"] == "pip install -r requirements.txt"
    assert "ghcr.io/devcontainers/features/node:1" in dc["features"]
    assert dc["containerEnv"] == {"DJANGO_SETTINGS_MODULE": "shop.settings"}


def test_dockerfile_never_leaks_unmasked_secrets_or_duplicate_copy():
    m = manifest_for(
        ["pyproject.toml"],
        env={
            "DJANGO_SETTINGS_MODULE": "shop.settings",
            "APP_API_TOKEN": "raw-unmasked-secret",
            "APP_DB_URL": "postgres://user:pass@host/db",
            "GH": "ghp_" + "a" * 30,
        },
    )
    df = generate_dockerfile(m)
    assert "raw-unmasked-secret" not in df
    assert "postgres://user:pass" not in df
    assert "ghp_" not in df
    assert df.count("COPY . .") == 1
    dc = generate_devcontainer(m)
    assert dc["containerEnv"] == {"DJANGO_SETTINGS_MODULE": "shop.settings"}
    assert validate_manifest({**m, "version": True}) != []
    assert validate_manifest({**m, "version": 0}) != []


def test_git_remote_credentials_masked(project, monkeypatch):
    import subprocess
    from environment_cloner import manifest as manifest_mod

    def fake_run(argv, cwd=None, timeout=15.0):
        cmd = argv[3:]
        if cmd == ["rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(argv, 0, str(project) + "\n", "")
        if cmd == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, "abc123\n", "")
        if cmd == ["rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(argv, 0, "main\n", "")
        if cmd[:1] == ["status"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if cmd == ["remote", "get-url", "origin"]:
            return subprocess.CompletedProcess(argv, 0, "https://alice:ghp_SuperSecretToken123456@github.com/org/repo.git\n", "")
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(manifest_mod, "_run", fake_run)
    m_masked = capture_manifest(project, include_files=False, environ={}, mask_secrets=True)
    assert m_masked["git"]["remote"] == "https://alice:****@github.com/org/repo.git"
    assert "SuperSecretToken" not in m_masked["git"]["remote"]
    m_raw = capture_manifest(project, include_files=False, environ={}, mask_secrets=False)
    assert "SuperSecretToken" in m_raw["git"]["remote"]
    from environment_cloner.masking import mask_url
    assert mask_url("https://ghp_SuperSecretToken123456@github.com/org/repo.git") == "https://****@github.com/org/repo.git"
