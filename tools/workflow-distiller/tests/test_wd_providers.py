"""Offline tests for Workflow Distiller stdlib HttpLLMProvider & DistilledLLM fallback."""
from __future__ import annotations

import importlib.util
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from workflow_distiller import HttpLLMProvider, ProviderError, collect, distill, http_llm_provider


class _MockHTTPServer:
    """Ephemeral 127.0.0.1:0 server mocking OpenAI, Anthropic, Gemini, and Ollama."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.reply = "LIVE_FALLBACK_REPLY"
        self.status_override: int | None = None
        self.redirect_to: str | None = None
        self.http200_error_echo: bool = False
        self.echo_secret: bool = False
        self.delay: float = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, body: Any) -> None:
                raw = json.dumps(body).encode("utf-8")
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                outer.calls.append((self.path, hdrs, payload))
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
                    detail = "error"
                    if outer.echo_secret:
                        detail = f"bad key {hdrs.get('authorization') or hdrs.get('x-api-key') or hdrs.get('x-goog-api-key') or ''}"
                    self._send(outer.status_override, {"error": {"message": detail}})
                    return
                if self.path == "/v1/chat/completions":
                    self._send(200, {
                        "choices": [{"message": {"role": "assistant", "content": outer.reply}}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 4},
                    })
                elif self.path == "/v1/messages":
                    self._send(200, {
                        "type": "message",
                        "content": [{"type": "text", "text": outer.reply}],
                        "usage": {"input_tokens": 12, "output_tokens": 5},
                    })
                elif self.path.startswith("/v1beta/models/") and self.path.endswith(":generateContent"):
                    self._send(200, {
                        "candidates": [{"content": {"parts": [{"text": outer.reply}]}}],
                        "usageMetadata": {"promptTokenCount": 14, "candidatesTokenCount": 6},
                    })
                elif self.path == "/api/chat":
                    self._send(200, {
                        "message": {"role": "assistant", "content": outer.reply},
                        "prompt_eval_count": 8,
                        "eval_count": 3,
                    })
                else:
                    self._send(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_MockHTTPServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def mock_srv():
    with _MockHTTPServer() as srv:
        yield srv


def test_http_llm_provider_all_four_schemes(mock_srv: _MockHTTPServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-wd-oai-12345")
    monkeypatch.setenv("OPENAI_BASE_URL", mock_srv.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-wd-ant-12345")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", mock_srv.url)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaWdGem12345")
    monkeypatch.setenv("GEMINI_BASE_URL", mock_srv.url)
    monkeypatch.setenv("OLLAMA_HOST", mock_srv.url)

    p_oai = http_llm_provider("openai://gpt-4o-mini")
    assert isinstance(p_oai, HttpLLMProvider)
    assert p_oai([{"role": "system", "content": "sys"}, {"role": "user", "content": "hello"}]) == "LIVE_FALLBACK_REPLY"
    assert p_oai.last_usage == {"tokens_in": 10, "tokens_out": 4}
    assert mock_srv.calls[-1][1]["authorization"] == "Bearer sk-wd-oai-12345"

    p_ant = http_llm_provider("anthropic://claude-3-5-sonnet-20241022")
    assert p_ant("hello", system="sys") == "LIVE_FALLBACK_REPLY"
    assert p_ant.last_usage == {"tokens_in": 12, "tokens_out": 5}
    assert mock_srv.calls[-1][1]["x-api-key"] == "sk-wd-ant-12345"

    p_gem = http_llm_provider("gemini://gemini-2.0-flash/v1")
    assert p_gem("hello") == "LIVE_FALLBACK_REPLY"
    assert p_gem.last_usage == {"tokens_in": 14, "tokens_out": 6}
    assert mock_srv.calls[-1][0] == "/v1beta/models/gemini-2.0-flash%2Fv1:generateContent"
    assert mock_srv.calls[-1][1]["x-goog-api-key"] == "AIzaWdGem12345"

    p_oll = http_llm_provider("ollama://llama3.1:8b")
    assert p_oll("hello") == "LIVE_FALLBACK_REPLY"
    assert p_oll.last_usage == {"tokens_in": 8, "tokens_out": 3}


def test_http_llm_provider_errors_security_and_timeouts(
    mock_srv: _MockHTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    for spec, env_var in [
        ("openai://gpt-4o-mini", "OPENAI_API_KEY"),
        ("anthropic://claude-3-5-sonnet-20241022", "ANTHROPIC_API_KEY"),
        ("gemini://gemini-2.0-flash", "GEMINI_API_KEY"),
    ]:
        with pytest.raises(ProviderError, match=env_var):
            http_llm_provider(spec)("hi")

    with pytest.raises(ValueError):
        http_llm_provider("badspec")
    with pytest.raises(ValueError):
        http_llm_provider("unknown://m")
    with pytest.raises(ValueError):
        http_llm_provider("openai://m", timeout=0)
    with pytest.raises(ProviderError, match="unsupported URL scheme"):
        http_llm_provider("openai://m", base_url="file:///etc/passwd", api_key="sk-12345")

    secret = "sk-wd-SUPERSECRET99999"
    mock_srv.status_override = 401
    mock_srv.echo_secret = True
    with pytest.raises(ProviderError) as exc:
        http_llm_provider("openai://gpt-4o-mini", base_url=mock_srv.url, api_key=secret)("hi")
    assert exc.value.status == 401
    assert secret not in str(exc.value)
    assert "[REDACTED]" in str(exc.value)

    mock_srv.status_override = None
    mock_srv.delay = 0.5
    with pytest.raises(ProviderError, match="timeout"):
        http_llm_provider("ollama://llama3.1:8b", base_url=mock_srv.url, timeout=0.1)("hi")


def test_distilled_workflow_uses_http_llm_provider_as_fallback(
    mock_srv: _MockHTTPServer, examples_dir: Path, tmp_path: Path
) -> None:
    train_dir = examples_dir / "traces" / "support" / "train"
    out_dir = tmp_path / "distilled"
    plan, _ = distill([str(train_dir)], out_dir)
    assert plan.replaced

    mod_path = out_dir / "distilled_workflow.py"
    spec = importlib.util.spec_from_file_location("wd_live_test_mod", mod_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    fallback = http_llm_provider("openai://gpt-4o-mini", base_url=mock_srv.url, api_key="sk-test-key-999")
    llm = mod.DistilledLLM(fallback=fallback)

    # Prompt matching a distilled site must be answered locally with ZERO HTTP requests
    examples, _ = collect([str(train_dir)])
    matched_example = next(ex for ex in examples if mod.route(ex.prompt).distilled)
    assert llm(matched_example.prompt) == matched_example.response
    assert len(mock_srv.calls) == 0
    assert llm.stats["distilled"] == 1 and llm.stats["fallback"] == 0

    # Prompt NOT matching any distilled site falls back to live HTTP provider
    assert llm("Write a haiku about rainy Tuesdays.") == "LIVE_FALLBACK_REPLY"
    assert len(mock_srv.calls) == 1
    assert llm.stats["fallback"] == 1


def test_redirect_blocked_http200_scrub_no_cause_inf_timeout_and_whitespace_key(
    mock_srv: _MockHTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "sk-wd-REDIRECTSECRET777"
    with _MockHTTPServer() as victim:
        mock_srv.redirect_to = f"{victim.url}/steal"
        with pytest.raises(ProviderError) as exc_r:
            http_llm_provider("openai://gpt-4o-mini", base_url=mock_srv.url, api_key=secret)("hi")
        assert exc_r.value.status == 302 and exc_r.value.retryable is False
        assert exc_r.value.__cause__ is None and exc_r.value.__suppress_context__ is True
        assert victim.calls == []

    mock_srv.redirect_to = None
    mock_srv.http200_error_echo = True
    for spec in ("openai://gpt-4o-mini", "anthropic://claude-3-5-sonnet-20241022", "gemini://gemini-2.0-flash"):
        with pytest.raises(ProviderError) as exc200:
            http_llm_provider(spec, base_url=mock_srv.url, api_key=secret)("hi")
        assert secret not in str(exc200.value) and "[REDACTED]" in str(exc200.value)

    for bad_t in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValueError, match="timeout"):
            http_llm_provider("openai://gpt-4o-mini", timeout=bad_t)

    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    with pytest.raises(ProviderError, match="OPENAI_API_KEY") as exc_ws:
        http_llm_provider("openai://gpt-4o-mini", base_url=mock_srv.url)("hi")
    assert exc_ws.value.retryable is False
