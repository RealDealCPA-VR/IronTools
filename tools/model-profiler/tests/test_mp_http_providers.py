"""Offline tests for stdlib live HTTP providers (openai://, anthropic://, gemini://, ollama://)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from model_profiler import (
    AnthropicProvider,
    GeminiProvider,
    OllamaProvider,
    OpenAIProvider,
    ProviderError,
    list_models,
    make_provider,
    parse_model_spec,
)
from model_profiler.providers import http_json

SRC = Path(__file__).resolve().parents[1] / "src"


class _MultiProviderServer:
    """Ephemeral 127.0.0.1:0 server mocking OpenAI, Anthropic, Gemini, and Ollama endpoints."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str], Any]] = []
        self.delay: float = 0.0
        self.status_override: int | None = None
        self.redirect_to: str | None = None
        self.http200_error_echo: bool = False
        self.echo_secret_on_error: bool = False
        self.reply: str = "42"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, body: Any) -> None:
                data = json.dumps(body).encode("utf-8")
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_GET(self) -> None:
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                outer.requests.append(("GET", self.path, hdrs, None))
                if outer.redirect_to is not None:
                    try:
                        self.send_response(302)
                        self.send_header("Location", outer.redirect_to)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    except OSError:
                        pass
                    return
                if self.path == "/v1/models":
                    if "x-api-key" in hdrs:
                        self._send(200, {"data": [{"id": "claude-3-5-sonnet-20241022"}]})
                    else:
                        self._send(200, {"data": [{"id": "gpt-4o-mini"}]})
                elif self.path == "/v1beta/models":
                    self._send(200, {"models": [{"name": "models/gemini-2.0-flash"}]})
                elif self.path == "/api/tags":
                    self._send(200, {"models": [{"name": "llama3.1:8b"}]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                outer.requests.append(("POST", self.path, hdrs, payload))
                if outer.delay:
                    time.sleep(outer.delay)
                if outer.redirect_to is not None:
                    try:
                        self.send_response(302)
                        self.send_header("Location", outer.redirect_to)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    except OSError:
                        pass
                    return
                if outer.http200_error_echo:
                    leaked = hdrs.get("authorization") or hdrs.get("x-api-key") or hdrs.get("x-goog-api-key") or ""
                    self._send(200, {"error": {"message": f"bad auth {leaked}"}})
                    return
                if outer.status_override is not None:
                    detail = "upstream rejected"
                    if outer.echo_secret_on_error:
                        leaked = hdrs.get("authorization") or hdrs.get("x-api-key") or hdrs.get("x-goog-api-key") or ""
                        detail = f"invalid key {leaked}"
                    self._send(outer.status_override, {"error": {"message": detail}})
                    return
                if self.path == "/v1/chat/completions":
                    self._send(200, {
                        "id": "chatcmpl-1",
                        "model": payload.get("model", "gpt-4o-mini"),
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": outer.reply}}],
                        "usage": {"prompt_tokens": 13, "completion_tokens": 5},
                    })
                elif self.path == "/v1/messages":
                    self._send(200, {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "model": payload.get("model", "claude-3-5-sonnet-20241022"),
                        "content": [{"type": "text", "text": outer.reply}],
                        "usage": {"input_tokens": 19, "output_tokens": 7},
                    })
                elif self.path.startswith("/v1beta/models/") and self.path.endswith(":generateContent"):
                    self._send(200, {
                        "modelVersion": "gemini-2.0-flash",
                        "candidates": [{"content": {"role": "model", "parts": [{"text": outer.reply}]}}],
                        "usageMetadata": {"promptTokenCount": 23, "candidatesTokenCount": 9},
                    })
                elif self.path == "/api/chat":
                    self._send(200, {
                        "model": payload.get("model", "llama3.1:8b"),
                        "message": {"role": "assistant", "content": outer.reply},
                        "done": True,
                        "prompt_eval_count": 11,
                        "eval_count": 4,
                    })
                else:
                    self._send(404, {"error": "unknown endpoint"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_MultiProviderServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def multi_server():
    with _MultiProviderServer() as srv:
        yield srv


def test_parse_uri_model_specs() -> None:
    s1 = parse_model_spec("openai://gpt-4o-mini")
    assert (s1.provider, s1.model, s1.base_url, s1.is_uri) == ("openai", "gpt-4o-mini", None, True)
    assert s1.label == "openai://gpt-4o-mini"

    s2 = parse_model_spec("anthropic://claude-3-5-sonnet-20241022@http://127.0.0.1:9000")
    assert (s2.provider, s2.model, s2.base_url, s2.is_uri) == (
        "anthropic", "claude-3-5-sonnet-20241022", "http://127.0.0.1:9000", True
    )

    s3 = parse_model_spec("gemini://gemini-2.0-flash")
    assert (s3.provider, s3.model, s3.is_uri) == ("gemini", "gemini-2.0-flash", True)

    s4 = parse_model_spec("ollama://llama3.1:8b")
    assert (s4.provider, s4.model, s4.is_uri) == ("ollama", "llama3.1:8b", True)

    for bad in ("openai://", "anthropic://", "gemini://", "bogus://model"):
        with pytest.raises(ValueError):
            parse_model_spec(bad)


def test_all_four_uri_providers_via_env_vars(multi_server: _MultiProviderServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-123456")
    monkeypatch.setenv("OPENAI_BASE_URL", multi_server.url + "/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-123456")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", multi_server.url)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestGeminiKey123456")
    monkeypatch.setenv("GEMINI_BASE_URL", multi_server.url)
    monkeypatch.setenv("OLLAMA_HOST", multi_server.url.replace("http://", ""))

    # 1. OpenAI
    p_oai = make_provider("openai://gpt-4o-mini")
    assert isinstance(p_oai, OpenAIProvider)
    r_oai = p_oai.generate("6*7?", system="be terse", max_tokens=16)
    assert r_oai.text == "42" and r_oai.tokens_in == 13 and r_oai.tokens_out == 5 and r_oai.latency_ms >= 0
    assert multi_server.requests[-1][2]["authorization"] == "Bearer sk-test-openai-123456"

    # 2. Anthropic
    p_ant = make_provider("anthropic://claude-3-5-sonnet-20241022")
    assert isinstance(p_ant, AnthropicProvider)
    r_ant = p_ant.generate("6*7?", system="be terse", max_tokens=32)
    assert r_ant.text == "42" and r_ant.tokens_in == 19 and r_ant.tokens_out == 7 and r_ant.latency_ms >= 0
    _, path, hdrs, body = multi_server.requests[-1]
    assert path == "/v1/messages"
    assert hdrs["x-api-key"] == "sk-ant-test-123456" and hdrs["anthropic-version"] == "2023-06-01"
    assert body["system"] == "be terse" and body["max_tokens"] == 32

    # 3. Gemini (with URL quoting & key strictly in header, never in URL!)
    p_gem = make_provider("gemini://gemini-2.0-flash/exp?bad=1")
    assert isinstance(p_gem, GeminiProvider)
    r_gem = p_gem.generate("6*7?", system="be terse", max_tokens=20)
    assert r_gem.text == "42" and r_gem.tokens_in == 23 and r_gem.tokens_out == 9 and r_gem.latency_ms >= 0
    _, gpath, ghdrs, gbody = multi_server.requests[-1]
    assert gpath == "/v1beta/models/gemini-2.0-flash%2Fexp%3Fbad%3D1:generateContent"
    assert "AIzaTestGeminiKey123456" not in gpath
    assert ghdrs["x-goog-api-key"] == "AIzaTestGeminiKey123456"
    assert gbody["systemInstruction"]["parts"][0]["text"] == "be terse"

    # 4. Ollama (via bare OLLAMA_HOST without scheme)
    p_oll = make_provider("ollama://llama3.1:8b")
    assert isinstance(p_oll, OllamaProvider)
    r_oll = p_oll.generate("6*7?")
    assert r_oll.text == "42" and r_oll.tokens_in == 11 and r_oll.tokens_out == 4

    # list_models for all 4
    assert list_models("anthropic") == ["anthropic:claude-3-5-sonnet-20241022"]
    assert list_models("gemini") == ["gemini:gemini-2.0-flash"]
    assert list_models("ollama") == ["ollama:llama3.1:8b"]
    assert list_models("openai") == ["openai:gpt-4o-mini"]


def test_missing_api_keys_fail_fast_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    for spec, env_name in [
        ("openai://gpt-4o-mini", "OPENAI_API_KEY"),
        ("anthropic://claude-3-5-sonnet-20241022", "ANTHROPIC_API_KEY"),
        ("gemini://gemini-2.0-flash", "GEMINI_API_KEY"),
    ]:
        prov = make_provider(spec)
        with pytest.raises(ProviderError, match=env_name) as exc:
            prov.generate("hello")
        assert exc.value.retryable is False


def test_secrets_never_leaked_in_errors_and_strict_url_validation(
    multi_server: _MultiProviderServer,
) -> None:
    secret = "sk-ant-ULTRASECRETKEY987654321"
    multi_server.status_override = 401
    multi_server.echo_secret_on_error = True

    prov = AnthropicProvider("claude-3-5-sonnet-20241022", base_url=multi_server.url, api_key=secret)
    with pytest.raises(ProviderError) as exc:
        prov.generate("hi")
    assert exc.value.status == 401 and exc.value.retryable is False
    assert secret not in str(exc.value)
    assert "[REDACTED]" in str(exc.value)

    # Bad URL scheme and empty host rejected
    with pytest.raises(ProviderError, match="unsupported URL scheme"):
        http_json("ftp://example.com/v1/models")
    with pytest.raises(ProviderError, match="no host"):
        http_json("http:///no-host")
    with pytest.raises(ValueError, match="timeout"):
        http_json(multi_server.url + "/v1/models", timeout=0)

    # Timeout clean error
    multi_server.status_override = None
    multi_server.delay = 0.6
    with pytest.raises(ProviderError, match="timeout"):
        GeminiProvider("gemini-2.0-flash", base_url=multi_server.url, api_key="key12345").generate("hi", timeout=0.1)


def test_cli_live_uri_providers_offline(multi_server: _MultiProviderServer, tmp_path: Path) -> None:
    env = {
        **os.environ,
        "PYTHONPATH": str(SRC),
        "PYTHONIOENCODING": "utf-8",
        "OPENAI_API_KEY": "sk-cli-oai-1234",
        "OPENAI_BASE_URL": multi_server.url,
        "ANTHROPIC_API_KEY": "sk-cli-ant-1234",
        "ANTHROPIC_BASE_URL": multi_server.url,
        "GEMINI_API_KEY": "sk-cli-gem-1234",
        "GEMINI_BASE_URL": multi_server.url,
        "OLLAMA_HOST": multi_server.url,
    }
    p_models = subprocess.run(
        [sys.executable, "-m", "model_profiler", "models", "--provider", "anthropic", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
    )
    assert p_models.returncode == 0, p_models.stderr
    assert json.loads(p_models.stdout)["models"] == ["anthropic:claude-3-5-sonnet-20241022"]

    out_dir = tmp_path / "offline_run"
    p_run = subprocess.run(
        [
            sys.executable, "-m", "model_profiler", "run",
            "-m", "openai://gpt-4o-mini",
            "-m", "anthropic://claude-3-5-sonnet-20241022",
            "-m", "gemini://gemini-2.0-flash",
            "-m", "ollama://llama3.1:8b",
            "--suite", "math", "--limit", "1", "--warmup", "0", "--retries", "0",
            "--out", str(out_dir), "--json",
        ],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
    )
    assert p_run.returncode == 0, p_run.stderr
    summary = json.loads(p_run.stdout)
    assert summary["status"] == "complete" and summary["new_results"] == 4


def test_redirects_blocked_no_ssrf_or_key_forwarding(multi_server: _MultiProviderServer) -> None:
    with _MultiProviderServer() as victim:
        multi_server.redirect_to = f"{victim.url}/steal"
        secret = "sk-mp-REDIRECTSECRET999"
        oai = OpenAIProvider("gpt-4o-mini", base_url=multi_server.url, api_key=secret)
        with pytest.raises(ProviderError) as exc_post:
            oai.generate("hi")
        assert exc_post.value.status == 302 and exc_post.value.retryable is False
        assert exc_post.value.__cause__ is None

        with pytest.raises(ProviderError) as exc_get:
            oai.list_models()
        assert exc_get.value.status == 302 and exc_get.value.retryable is False
        assert victim.requests == []


def test_exception_chain_http200_scrub_inf_timeout_and_whitespace_key(
    multi_server: _MultiProviderServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unsanitized URL query key must not leak via __cause__
    secret = "sk-mp-CHAINSECRET12345"
    multi_server.status_override = 401
    with pytest.raises(ProviderError) as exc:
        http_json(f"{multi_server.url}/v1/models?key={secret}")
    assert secret not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__suppress_context__ is True

    # HTTP 200 JSON error body echoing key must be scrubbed
    multi_server.status_override = None
    multi_server.http200_error_echo = True
    for prov in (
        OpenAIProvider("gpt-4o-mini", base_url=multi_server.url, api_key=secret),
        AnthropicProvider("claude-3-5-sonnet-20241022", base_url=multi_server.url, api_key=secret),
        GeminiProvider("gemini-2.0-flash", base_url=multi_server.url, api_key=secret),
    ):
        with pytest.raises(ProviderError) as exc200:
            prov.generate("hi")
        assert secret not in str(exc200.value) and "[REDACTED]" in str(exc200.value)

    # Non-finite timeout rejected
    for bad_t in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValueError, match="timeout"):
            http_json(multi_server.url + "/v1/models", timeout=bad_t)

    # Whitespace-only API keys fail fast with missing-key error
    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    monkeypatch.setenv("ANTHROPIC_API_KEY", " \t ")
    monkeypatch.setenv("GEMINI_API_KEY", "\n  ")
    for spec, env_var in [
        ("openai://gpt-4o-mini", "OPENAI_API_KEY"),
        ("anthropic://claude-3-5-sonnet-20241022", "ANTHROPIC_API_KEY"),
        ("gemini://gemini-2.0-flash", "GEMINI_API_KEY"),
    ]:
        with pytest.raises(ProviderError, match=env_var) as exc_ws:
            make_provider(spec, openai_url=multi_server.url, anthropic_url=multi_server.url, gemini_url=multi_server.url).generate("hi")
        assert exc_ws.value.retryable is False
