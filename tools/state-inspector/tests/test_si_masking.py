from __future__ import annotations

import pytest

from state_inspector.masking import is_secret_name, is_secret_value, mask_env_value, mask_text, mask_url_credentials


@pytest.mark.parametrize("name", ["GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "DB_PASSWORD", "OPENAI_API_KEY", "my_apikey", "SESSION_COOKIE", "DATABASE_DSN"])
def test_secret_names(name):
    assert is_secret_name(name)


@pytest.mark.parametrize("name", ["PATH", "HOME", "SSH_AUTH_SOCK", "SESSIONNAME", "LANG", "EDITOR"])
def test_safe_names(name):
    assert not is_secret_name(name)


@pytest.mark.parametrize(
    "value",
    ["ghp_" + "a" * 36, "sk-" + "b" * 40, "AKIAABCDEFGHIJKLMNOP", "xoxb-1234567890-abcdef", "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4"],
)
def test_secret_values(value):
    assert is_secret_value(value)


def test_mask_env_value_by_name_and_value():
    shown, masked = mask_env_value("API_TOKEN", "abcdef")
    assert masked and "abcdef" not in shown and "6 chars" in shown
    shown, masked = mask_env_value("SOMETHING", "ghp_" + "x" * 36)
    assert masked
    shown, masked = mask_env_value("EDITOR", "vim")
    assert (shown, masked) == ("vim", False)
    shown, masked = mask_env_value("API_TOKEN", "")
    assert (shown, masked) == ("", False)


def test_mask_url_credentials():
    assert mask_url_credentials("postgres://bob:hunter2@db:5432/app") == "postgres://bob:****@db:5432/app"
    shown, masked = mask_env_value("DB_URL", "mysql://root:pw@localhost/db")
    assert masked and "pw@" not in shown and shown.startswith("mysql://root:****@")


def test_mask_text_cmdline():
    out = mask_text("python app.py --password=hunter2 --token abc123 --name ok API_KEY=zzz")
    assert "hunter2" not in out and "abc123" not in out and "zzz" not in out
    assert "--name ok" in out
