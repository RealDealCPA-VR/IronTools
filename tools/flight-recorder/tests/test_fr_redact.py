from __future__ import annotations

import pytest

from flight_recorder import Redactor


@pytest.mark.parametrize(
    "text, secret",
    [
        ("key=" + "sk-ant-" + "api03" + "x" * 30, "sk-ant-api03"),
        ("openai " + "sk-proj-" + "Ab1" * 10, "sk-proj-"),
        ("token ghp_" + "a" * 36, "ghp_"),
        ("AKIA" + "ABCDEFGHIJKLMNOP", "ABCDEFGHIJKLMNOP"),
        ("Authorization: Bearer abc123def456ghi789", "abc123def456ghi789"),
        ("postgres://admin:hunter2pass@db:5432/x", "hunter2pass"),
        ("password=correct-horse-battery", "correct-horse-battery"),
        ('{"client_secret": "s3cr3tvalue"}', "s3cr3tvalue"),
        ("jwt " + ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiJkZW1vIn0", "c2lnbmF0dXJlLWRlbW8"]),
         "eyJhbGciOiJIUzI1NiJ9"),
        ("-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow\n-----END RSA " + "PRIVATE KEY-----", "MIIEow"),
    ],
)
def test_value_patterns(text: str, secret: str) -> None:
    r = Redactor()
    out = r.redact_text(text)
    assert secret not in out
    assert "[REDACTED" in out
    assert r.total >= 1


def test_ordinary_text_untouched() -> None:
    r = Redactor()
    for text in ["the token count was 120", "Sum 120.50 and 79.50", "bearer of bad news", "a/b/c.json"]:
        assert r.redact_text(text) == text


def test_sensitive_keys_masked_recursively() -> None:
    r = Redactor()
    data = {"user": "bob", "password": "pw1", "nested": {"OPENAI_API_KEY": "abc", "headers": {"Authorization": "x"}},
            "items": [{"token": "t"}], "tokens_in": 5, "max_tokens": 10}
    out = r.redact(data)
    assert out["user"] == "bob"
    assert out["password"] == "[REDACTED]"
    assert out["nested"]["OPENAI_API_KEY"] == "[REDACTED]"
    assert out["nested"]["headers"]["Authorization"] == "[REDACTED]"
    assert out["items"][0]["token"] == "[REDACTED]"
    assert out["tokens_in"] == 5 and out["max_tokens"] == 10
    assert data["password"] == "pw1", "input must not be mutated"


def test_emails_optional_and_extra_patterns_and_literals() -> None:
    assert "a@b.io" in Redactor().redact_text("mail a@b.io")
    assert "a@b.io" not in Redactor(redact_emails=True).redact_text("mail a@b.io")
    r = Redactor(extra_patterns={"ticket": r"TCK-\d+"}, literals=["my-literal-secret"])
    out = r.redact_text("TCK-42 and my-literal-secret")
    assert "TCK-42" not in out and "my-literal-secret" not in out
    assert r.counts["ticket"] == 1 and r.counts["literal"] == 1


def test_disabled_and_custom_mask() -> None:
    assert Redactor.disabled().redact({"password": "x"}) == {"password": "x"}
    assert Redactor(mask="***").redact_text("password=abcdef") == "password=***"


@pytest.mark.parametrize(
    "text, secret",
    [
        ('password="quoted-secret-1"', "quoted-secret-1"),
        ("api_key='single-quoted-key'", "single-quoted-key"),
        ('password: "yaml-secret-val"', "yaml-secret-val"),
    ],
)
def test_quoted_password_assignments_redacted(text: str, secret: str) -> None:
    r = Redactor()
    out = r.redact_text(text)
    assert secret not in out
    assert "[REDACTED:password_assignment]" in out


def test_redaction_is_idempotent_on_already_redacted_text() -> None:
    r1 = Redactor()
    once = r1.redact_text("api_key=supersecret123")
    r2 = Redactor()
    twice = r2.redact_text(once)
    assert twice == once
    assert r2.total == 0


def test_sensitive_keys_mask_nested_lists_and_dicts() -> None:
    r = Redactor()
    data = {
        "set-cookie": ["session=abc123", "csrf=xyz789"],
        "credentials": {"user": "admin", "pin": "9876", "empty": ""},
        "ok_field": ["public"],
    }
    out = r.redact(data)
    assert out["set-cookie"] == ["[REDACTED]", "[REDACTED]"]
    assert out["credentials"] == {"user": "[REDACTED]", "pin": "[REDACTED]", "empty": ""}
    assert out["ok_field"] == ["public"]
