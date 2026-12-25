"""Offline tests for Skill Compiler stdlib HttpLLMProvider and live skill execution."""
from __future__ import annotations

import importlib.util
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from skill_compiler import HttpLLMProvider, ProviderError, compile_traces, http_llm_provider, run_program


class _MockSkillLLMServer:
    """Ephemeral 127.0.0.1:0 server mocking OpenAI, Anthropic, Gemini, and Ollama."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.reply: str | None = None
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

            def _compute_reply(self, prompt_text: str) -> str:
                if outer.reply is not None:
                    return outer.reply
                # Smart deterministic responder for the invoice skill prompts
                if "Extract the invoice amount" in prompt_text:
                    m = re.search(r'"amount"\s*:\s*([0-9.]+)', prompt_text)
                    return m.group(1) if m else "0"
                if "Add these amounts" in prompt_text:
                    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", prompt_text)]
                    return f"{sum(nums):.2f}"
                return "OK"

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
                    detail = "rejected"
                    if outer.echo_secret:
                        detail = f"leaked {hdrs.get('authorization') or hdrs.get('x-api-key') or hdrs.get('x-goog-api-key') or ''}"
                    self._send(outer.status_override, {"error": {"message": detail}})
                    return
                if self.path == "/v1/chat/completions":
                    prompt = payload["messages"][-1]["content"]
                    self._send(200, {
                        "choices": [{"message": {"role": "assistant", "content": self._compute_reply(prompt)}}],
                        "usage": {"prompt_tokens": 11, "completion_tokens": 4},
                    })
                elif self.path == "/v1/messages":
                    prompt = payload["messages"][-1]["content"]
                    self._send(200, {
                        "type": "message",
                        "content": [{"type": "text", "text": self._compute_reply(prompt)}],
                        "usage": {"input_tokens": 13, "output_tokens": 5},
                    })
                elif self.path.startswith("/v1beta/models/") and self.path.endswith(":generateContent"):
                    prompt = payload["contents"][-1]["parts"][0]["text"]
                    self._send(200, {
                        "candidates": [{"content": {"parts": [{"text": self._compute_reply(prompt)}]}}],
                        "usageMetadata": {"promptTokenCount": 15, "candidatesTokenCount": 6},
                    })
                elif self.path == "/api/chat":
                    prompt = payload["messages"][-1]["content"]
                    self._send(200, {
                        "message": {"role": "assistant", "content": self._compute_reply(prompt)},
                        "prompt_eval_count": 9,
                        "eval_count": 3,
                    })
                else:
                    self._send(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_MockSkillLLMServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def mock_srv():
    with _MockSkillLLMServer() as srv:
        yield srv


def test_http_llm_provider_all_four_schemes(mock_srv: _MockSkillLLMServer, monkeypatch: pytest.MonkeyPatch) -> None:
    mock_srv.reply = "SKILL_OK"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-sc-oai-12345")
    monkeypatch.setenv("OPENAI_BASE_URL", mock_srv.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-sc-ant-12345")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", mock_srv.url)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaScGem12345")
    monkeypatch.setenv("GEMINI_BASE_URL", mock_srv.url)
    monkeypatch.setenv("OLLAMA_HOST", mock_srv.url)

    # Keyword invocation `llm(prompt=...)` matches compiled skill call convention
    p_oai = http_llm_provider("openai://gpt-4o-mini")
    assert isinstance(p_oai, HttpLLMProvider)
    assert p_oai(prompt="hello") == "SKILL_OK"
    assert p_oai.last_usage == {"tokens_in": 11, "tokens_out": 4}

    p_ant = http_llm_provider("anthropic://claude-3-5-sonnet-20241022")
    assert p_ant(prompt="hello") == "SKILL_OK"
    assert p_ant.last_usage == {"tokens_in": 13, "tokens_out": 5}

    p_gem = http_llm_provider("gemini://gemini-2.0-flash/beta")
    assert p_gem(prompt="hello") == "SKILL_OK"
    assert mock_srv.calls[-1][0] == "/v1beta/models/gemini-2.0-flash%2Fbeta:generateContent"
    assert mock_srv.calls[-1][1]["x-goog-api-key"] == "AIzaScGem12345"

    p_oll = http_llm_provider("ollama://llama3.1:8b")
    assert p_oll(prompt="hello") == "SKILL_OK"


def test_http_llm_provider_errors_security_and_timeouts(
    mock_srv: _MockSkillLLMServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    for spec, env_var in [
        ("openai://gpt-4o-mini", "OPENAI_API_KEY"),
        ("anthropic://claude-3-5-sonnet-20241022", "ANTHROPIC_API_KEY"),
        ("gemini://gemini-2.0-flash", "GEMINI_API_KEY"),
    ]:
        with pytest.raises(ProviderError, match=env_var):
            http_llm_provider(spec)(prompt="hi")

    with pytest.raises(ProviderError, match="unsupported URL scheme"):
        http_llm_provider("openai://m", base_url="file:///etc/passwd", api_key="sk-12345")

    secret = "sk-sc-TOPSECRET88888"
    mock_srv.status_override = 403
    mock_srv.echo_secret = True
    with pytest.raises(ProviderError) as exc:
        http_llm_provider("anthropic://claude-3-5-sonnet-20241022", base_url=mock_srv.url, api_key=secret)(prompt="hi")
    assert exc.value.status == 403
    assert secret not in str(exc.value)
    assert "[REDACTED]" in str(exc.value)

    mock_srv.status_override = None
    mock_srv.delay = 0.5
    with pytest.raises(ProviderError, match="timeout"):
        http_llm_provider("ollama://llama3.1:8b", base_url=mock_srv.url, timeout=0.1)(prompt="hi")


def test_compiled_skill_runs_with_http_llm_provider(
    mock_srv: _MockSkillLLMServer, examples_dir: Path, tmp_path: Path
) -> None:
    invoice_dir = examples_dir / "traces" / "invoice"
    res = compile_traces([str(invoice_dir)])
    assert res.ok and res.program is not None

    written_reports: dict[str, str] = {}
    fake_files = {
        "./inv/a.json": '{"amount": 120.50}',
        "./inv/b.json": '{"amount": 79.50}',
    }

    tools = {
        "list_files": lambda path: ["a.json", "b.json"],
        "read_file": lambda path: fake_files[path],
        "write_report": lambda content, path: written_reports.setdefault(path, content) and {"path": path},
        "llm": http_llm_provider("openai://gpt-4o-mini", base_url=mock_srv.url, api_key="sk-skill-test-123"),
    }

    # Execute via run_program interpreter
    outcome = run_program(res.program, {"dir": "./inv"}, tools)
    assert outcome["total"] == pytest.approx(200.0)
    assert outcome["files"] == 2
    assert len(mock_srv.calls) == 3  # 2 extraction calls + 1 sum call

    # Also execute the generated standalone skill.py package
    pkg = res.write(tmp_path / "skills")
    spec = importlib.util.spec_from_file_location("sc_live_skill_mod", pkg / "skill.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mock_srv.calls.clear()
    outcome2 = mod.run({"dir": "./inv"}, tools)
    assert outcome2["total"] == pytest.approx(200.0)
    assert len(mock_srv.calls) == 3


def test_redirect_blocked_http200_scrub_no_cause_inf_timeout_and_whitespace_key(
    mock_srv: _MockSkillLLMServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "sk-sc-REDIRECTSECRET777"
    with _MockSkillLLMServer() as victim:
        mock_srv.redirect_to = f"{victim.url}/steal"
        with pytest.raises(ProviderError) as exc_r:
            http_llm_provider("anthropic://claude-3-5-sonnet-20241022", base_url=mock_srv.url, api_key=secret)(prompt="hi")
        assert exc_r.value.status == 302 and exc_r.value.retryable is False
        assert exc_r.value.__cause__ is None and exc_r.value.__suppress_context__ is True
        assert victim.calls == []

    mock_srv.redirect_to = None
    mock_srv.http200_error_echo = True
    for spec in ("openai://gpt-4o-mini", "anthropic://claude-3-5-sonnet-20241022", "gemini://gemini-2.0-flash"):
        with pytest.raises(ProviderError) as exc200:
            http_llm_provider(spec, base_url=mock_srv.url, api_key=secret)(prompt="hi")
        assert secret not in str(exc200.value) and "[REDACTED]" in str(exc200.value)

    for bad_t in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValueError, match="timeout"):
            http_llm_provider("gemini://gemini-2.0-flash", timeout=bad_t)

    monkeypatch.setenv("GEMINI_API_KEY", "  \t ")
    with pytest.raises(ProviderError, match="GEMINI_API_KEY") as exc_ws:
        http_llm_provider("gemini://gemini-2.0-flash", base_url=mock_srv.url)(prompt="hi")
    assert exc_ws.value.retryable is False
