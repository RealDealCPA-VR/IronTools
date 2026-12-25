"""Model providers: Ollama, OpenAI-compatible HTTP endpoints and deterministic mocks.

Every provider implements the :class:`Provider` protocol::

    provider.generate(prompt, system=None, timeout=60.0, max_tokens=None, temperature=0.0)
        -> GenerationResult

All HTTP traffic goes through :func:`http_json`, a thin urllib wrapper with timeouts, so the
real clients can be exercised in tests against a localhost fake server.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable

DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_OPENAI_URL = "http://localhost:8080"
DEFAULT_OPENAI_CLOUD_URL = "https://api.openai.com/v1"
DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com"
DEFAULT_GEMINI_URL = "https://generativelanguage.googleapis.com"
DEFAULT_ANTHROPIC_VERSION = "2023-06-01"

CATEGORIES: tuple[str, ...] = (
    "math",
    "extraction",
    "classification",
    "code",
    "summarization",
    "instruction",
    "reasoning",
    "tool_call",
)


class ProviderError(RuntimeError):
    """Raised when a provider call fails (network, HTTP status, malformed payload)."""

    def __init__(self, message: str, *, retryable: bool = True, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


@dataclass
class GenerationResult:
    """The outcome of one generation call."""

    text: str
    latency_ms: float
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    gen_ms: float | None = None  # pure decode time when the server reports it

    @property
    def tokens_per_sec(self) -> float:
        ms = self.gen_ms if self.gen_ms else self.latency_ms
        if ms <= 0 or self.tokens_out <= 0:
            return 0.0
        return self.tokens_out / (ms / 1000.0)


@runtime_checkable
class Provider(Protocol):
    """A text-generation backend for one model."""

    name: str

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        timeout: float = 60.0,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        context: dict[str, Any] | None = None,
    ) -> GenerationResult: ...


def approx_tokens(text: str) -> int:
    """Rough token count (whitespace words * 1.3) used when a server reports none."""
    words = len(text.split())
    return max(1, int(round(words * 1.3))) if text else 0


# --------------------------------------------------------------------------- HTTP helper


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_SENSITIVE_QUERY_KEYS = {"key", "api_key", "apikey", "token", "access_token", "secret"}
_SENSITIVE_HEADER_KEYS = {"authorization", "x-api-key", "x-goog-api-key", "api-key"}


def _sanitize_url(url: str) -> str:
    """Strip embedded credentials and sensitive query parameters before logging/errors."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return "<invalid-url>"
    netloc = parsed.netloc
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]
    query = parsed.query
    if query:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
        redacted = [
            (k, "[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS else v)
            for k, v in pairs
        ]
        query = urllib.parse.urlencode(redacted)
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))


def _scrub_secrets(text: str, secrets: list[str]) -> str:
    out = text
    for sec in secrets:
        if sec and len(sec) >= 4 and sec in out:
            out = out.replace(sec, "[REDACTED]")
    return out


def _normalize_ollama_url(url: str | None) -> str:
    raw = (url or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).strip()
    if "://" not in raw:
        raw = "http://" + raw
    return raw.rstrip("/")


def _clean_key(key: str | None) -> str | None:
    if key is None:
        return None
    stripped = key.strip()
    return stripped or None


def _scrub_key(text: str, api_key: str | None) -> str:
    if not api_key:
        return text
    return _scrub_secrets(text, [api_key, f"Bearer {api_key}"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP 3xx redirects to prevent SSRF and credential forwarding."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise urllib.error.HTTPError(req.full_url, code, f"redirect blocked ({msg})", headers, fp)


def http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
    method: str | None = None,
) -> Any:
    """GET (payload None) or POST JSON to *url* and decode the JSON response."""
    if not (isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and math.isfinite(timeout) and timeout > 0):
        raise ValueError("timeout must be a positive finite number")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ProviderError(f"unsupported URL scheme {parsed.scheme!r}", retryable=False)
    if not parsed.hostname:
        raise ProviderError(f"URL has no host: {_sanitize_url(url)!r}", retryable=False)
    safe_url = _sanitize_url(url)
    secret_vals: list[str] = []
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "irontools-model-profiler/0.1"}
    if headers:
        hdrs.update(headers)
        for k, v in headers.items():
            if k.lower() in _SENSITIVE_HEADER_KEYS and v:
                secret_vals.append(v)
                if v.lower().startswith("bearer "):
                    secret_vals.append(v[7:].strip())
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method or ("POST" if data else "GET"))
    handlers: list[Any] = [_NoRedirect()]
    if (parsed.hostname or "").lower() in _LOCAL_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:  # pragma: no cover - defensive
            pass
        finally:
            exc.close()
        detail = _scrub_secrets(detail, secret_vals)
        retryable = exc.code >= 500 or exc.code == 429
        raise ProviderError(f"HTTP {exc.code} from {safe_url}: {detail}", retryable=retryable, status=exc.code) from None
    except (socket.timeout, TimeoutError):
        raise ProviderError(f"timeout after {timeout}s calling {safe_url}") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise ProviderError(f"timeout after {timeout}s calling {safe_url}") from None
        raise ProviderError(f"cannot reach {safe_url}: {_scrub_secrets(str(exc.reason), secret_vals)}") from None
    except (ConnectionError, OSError) as exc:
        raise ProviderError(f"connection error calling {safe_url}: {_scrub_secrets(str(exc), secret_vals)}") from None
    try:
        return json.loads(body) if body.strip() else {}
    except json.JSONDecodeError:
        # Some servers ignore stream=false and send JSON lines; merge them.
        merged = _merge_json_lines(body)
        if merged is not None:
            return merged
        raise ProviderError(
            f"invalid JSON from {safe_url}: {_scrub_secrets(body[:200], secret_vals)!r}", retryable=False
        ) from None


def _merge_json_lines(body: str) -> dict[str, Any] | None:
    chunks = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            chunks.append(json.loads(line))
        except json.JSONDecodeError:
            return None
    if not chunks:
        return None
    merged = dict(chunks[-1])
    text = "".join(str(c.get("response", "")) for c in chunks)
    msg = "".join(str((c.get("message") or {}).get("content", "")) for c in chunks)
    if text:
        merged["response"] = text
    if msg:
        merged["message"] = {"role": "assistant", "content": msg}
    return merged


# --------------------------------------------------------------------------- Ollama


class OllamaProvider:
    """Client for an Ollama server (``/api/tags``, ``/api/chat``, ``/api/generate``)."""

    def __init__(self, model: str, base_url: str | None = None, *, use_chat: bool = True,
                 options: dict[str, Any] | None = None, keep_alive: str | None = None) -> None:
        self.model = model
        self.base_url = _normalize_ollama_url(base_url)
        self.use_chat = use_chat
        self.options = dict(options or {})
        self.keep_alive = keep_alive
        self.name = f"ollama:{model}"

    def list_models(self, timeout: float = 10.0) -> list[str]:
        data = http_json(f"{self.base_url}/api/tags", timeout=timeout)
        if not isinstance(data, dict):
            raise ProviderError(f"unexpected /api/tags response type: {type(data).__name__}", retryable=False)
        return [m.get("name") or m.get("model", "") for m in data.get("models", []) if isinstance(m, dict)]

    def generate(self, prompt: str, *, system: str | None = None, timeout: float = 60.0,
                 max_tokens: int | None = None, temperature: float = 0.0,
                 context: dict[str, Any] | None = None) -> GenerationResult:
        options = {"temperature": temperature, **self.options}
        if max_tokens:
            options["num_predict"] = max_tokens
        start = time.perf_counter()
        if self.use_chat:
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt})
            payload: dict[str, Any] = {"model": self.model, "messages": messages, "stream": False, "options": options}
            if self.keep_alive:
                payload["keep_alive"] = self.keep_alive
            data = http_json(f"{self.base_url}/api/chat", payload, timeout=timeout)
            if not isinstance(data, dict):
                raise ProviderError(f"unexpected /api/chat response type: {type(data).__name__}", retryable=False)
            text = str((data.get("message") or {}).get("content", ""))
        else:
            payload = {"model": self.model, "prompt": prompt, "stream": False, "options": options}
            if system:
                payload["system"] = system
            data = http_json(f"{self.base_url}/api/generate", payload, timeout=timeout)
            if not isinstance(data, dict):
                raise ProviderError(f"unexpected /api/generate response type: {type(data).__name__}", retryable=False)
            text = str(data.get("response", ""))
        latency = (time.perf_counter() - start) * 1000.0
        if "error" in data and not text:
            raise ProviderError(f"ollama error: {data['error']}", retryable=False)
        tokens_in = int(data.get("prompt_eval_count") or approx_tokens(prompt + (system or "")))
        tokens_out = int(data.get("eval_count") or approx_tokens(text))
        eval_ns = data.get("eval_duration")
        gen_ms = float(eval_ns) / 1e6 if eval_ns else None
        return GenerationResult(text=text, latency_ms=latency, tokens_in=tokens_in, tokens_out=tokens_out,
                                model=self.model, raw={k: v for k, v in data.items() if k != "context"},
                                gen_ms=gen_ms)


# --------------------------------------------------------------------------- OpenAI-compatible


class OpenAICompatProvider:
    """Client for OpenAI-compatible servers (llama.cpp server, LM Studio, vLLM, ...)."""

    def __init__(self, model: str, base_url: str = DEFAULT_OPENAI_URL, *, api_key: str | None = None,
                 extra: dict[str, Any] | None = None) -> None:
        self.model = model
        base = base_url.rstrip("/")
        self.base_url = base[:-3] if base.endswith("/v1") else base
        self.api_key = _clean_key(api_key)
        self.extra = dict(extra or {})
        self.name = f"openai:{model}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def list_models(self, timeout: float = 10.0) -> list[str]:
        data = http_json(f"{self.base_url}/v1/models", timeout=timeout, headers=self._headers())
        if not isinstance(data, dict):
            raise ProviderError(f"unexpected /v1/models response type: {type(data).__name__}", retryable=False)
        return [m.get("id", "") for m in data.get("data", []) if isinstance(m, dict)]

    def generate(self, prompt: str, *, system: str | None = None, timeout: float = 60.0,
                 max_tokens: int | None = None, temperature: float = 0.0,
                 context: dict[str, Any] | None = None) -> GenerationResult:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": temperature,
                                   "stream": False, **self.extra}
        if max_tokens:
            payload["max_tokens"] = max_tokens
        start = time.perf_counter()
        data = http_json(f"{self.base_url}/v1/chat/completions", payload, timeout=timeout, headers=self._headers())
        latency = (time.perf_counter() - start) * 1000.0
        if not isinstance(data, dict):
            raise ProviderError(f"unexpected /v1/chat/completions response type: {type(data).__name__}", retryable=False)
        if "error" in data and "choices" not in data:
            err = data["error"]
            msg = str(err.get("message", err) if isinstance(err, dict) else err)
            raise ProviderError(f"server error: {_scrub_key(msg, self.api_key)}", retryable=False)
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError("response has no choices", retryable=False)
        choice = choices[0]
        text = (choice.get("message") or {}).get("content")
        if text is None:
            text = choice.get("text", "")
        usage = data.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens") or approx_tokens(prompt + (system or "")))
        tokens_out = int(usage.get("completion_tokens") or approx_tokens(str(text)))
        timings = data.get("timings") or {}  # llama.cpp extension
        gen_ms = float(timings["predicted_ms"]) if timings.get("predicted_ms") else None
        return GenerationResult(text=str(text), latency_ms=latency, tokens_in=tokens_in, tokens_out=tokens_out,
                                model=self.model, raw=data, gen_ms=gen_ms)


# --------------------------------------------------------------------------- OpenAI (cloud / URI)


class OpenAIProvider(OpenAICompatProvider):
    """Stdlib HTTP client for OpenAI Chat Completions (``openai://<model>``).

    Reads ``OPENAI_API_KEY`` and ``OPENAI_BASE_URL`` (default ``https://api.openai.com/v1``)
    when not passed explicitly. Fails fast (retryable=False) when the API key is missing.
    """

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        resolved_url = base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_CLOUD_URL
        resolved_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY")
        super().__init__(model, resolved_url, api_key=resolved_key, extra=extra)
        self.name = f"openai://{model}"

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ProviderError(
                "missing API key for openai: set OPENAI_API_KEY or pass api_key",
                retryable=False,
            )
        return {"Authorization": f"Bearer {self.api_key}"}


# --------------------------------------------------------------------------- Anthropic


class AnthropicProvider:
    """Stdlib HTTP client for Anthropic Messages API (``anthropic://<model>``).

    Reads ``ANTHROPIC_API_KEY`` and ``ANTHROPIC_BASE_URL`` (default ``https://api.anthropic.com``).
    """

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        anthropic_version: str = DEFAULT_ANTHROPIC_VERSION,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.model = model
        base = (base_url or os.environ.get("ANTHROPIC_BASE_URL") or DEFAULT_ANTHROPIC_URL).strip().rstrip("/")
        self.base_url = base[:-3] if base.endswith("/v1") else base
        self.api_key = _clean_key(api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY"))
        self.anthropic_version = anthropic_version
        self.extra = dict(extra or {})
        self.name = f"anthropic://{model}"

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ProviderError(
                "missing API key for anthropic: set ANTHROPIC_API_KEY or pass api_key",
                retryable=False,
            )
        return {
            "x-api-key": self.api_key,
            "anthropic-version": self.anthropic_version,
        }

    def list_models(self, timeout: float = 10.0) -> list[str]:
        data = http_json(f"{self.base_url}/v1/models", timeout=timeout, headers=self._headers())
        if not isinstance(data, dict):
            raise ProviderError(f"unexpected /v1/models response type: {type(data).__name__}", retryable=False)
        return [str(m.get("id", "")) for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        timeout: float = 60.0,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        context: dict[str, Any] | None = None,
    ) -> GenerationResult:
        headers = self._headers()
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": int(max_tokens) if max_tokens else 1024,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            **self.extra,
        }
        if system:
            payload["system"] = system
        start = time.perf_counter()
        data = http_json(f"{self.base_url}/v1/messages", payload, timeout=timeout, headers=headers)
        latency = (time.perf_counter() - start) * 1000.0
        if not isinstance(data, dict):
            raise ProviderError(f"unexpected /v1/messages response type: {type(data).__name__}", retryable=False)
        if data.get("type") == "error" or ("error" in data and "content" not in data):
            err = data.get("error")
            msg = str(err.get("message", err) if isinstance(err, dict) else err)
            raise ProviderError(f"anthropic error: {_scrub_key(msg, self.api_key)}", retryable=False)
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise ProviderError("anthropic response missing 'content' blocks", retryable=False)
        parts = [
            str(b.get("text", ""))
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
        text = "\n".join(p for p in parts if p) if len(parts) > 1 else (parts[0] if parts else "")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tokens_in = int(usage.get("input_tokens") or approx_tokens(prompt + (system or "")))
        tokens_out = int(usage.get("output_tokens") or approx_tokens(text))
        return GenerationResult(
            text=text,
            latency_ms=latency,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            model=str(data.get("model") or self.model),
            raw=data,
        )


# --------------------------------------------------------------------------- Gemini


class GeminiProvider:
    """Stdlib HTTP client for Google Gemini ``generateContent`` API (``gemini://<model>``).

    Reads ``GEMINI_API_KEY`` and ``GEMINI_BASE_URL``
    (default ``https://generativelanguage.googleapis.com``). Sends the API key via the
    ``x-goog-api-key`` header (never in the URL query string).
    """

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.model = model[7:] if model.startswith("models/") else model
        base = (base_url or os.environ.get("GEMINI_BASE_URL") or DEFAULT_GEMINI_URL).strip().rstrip("/")
        self.base_url = base[:-7] if base.endswith("/v1beta") else base
        self.api_key = _clean_key(api_key if api_key is not None else os.environ.get("GEMINI_API_KEY"))
        self.extra = dict(extra or {})
        self.name = f"gemini://{self.model}"

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise ProviderError(
                "missing API key for gemini: set GEMINI_API_KEY or pass api_key",
                retryable=False,
            )
        return {"x-goog-api-key": self.api_key}

    def list_models(self, timeout: float = 10.0) -> list[str]:
        data = http_json(f"{self.base_url}/v1beta/models", timeout=timeout, headers=self._headers())
        if not isinstance(data, dict):
            raise ProviderError(f"unexpected /v1beta/models response type: {type(data).__name__}", retryable=False)
        out: list[str] = []
        for m in data.get("models", []):
            if isinstance(m, dict) and m.get("name"):
                name = str(m["name"])
                out.append(name[7:] if name.startswith("models/") else name)
        return out

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        timeout: float = 60.0,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        context: dict[str, Any] | None = None,
    ) -> GenerationResult:
        headers = self._headers()
        gen_cfg: dict[str, Any] = {"temperature": temperature}
        if max_tokens:
            gen_cfg["maxOutputTokens"] = int(max_tokens)
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
            **self.extra,
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        quoted = urllib.parse.quote(self.model, safe="")
        url = f"{self.base_url}/v1beta/models/{quoted}:generateContent"
        start = time.perf_counter()
        data = http_json(url, payload, timeout=timeout, headers=headers)
        latency = (time.perf_counter() - start) * 1000.0
        if not isinstance(data, dict):
            raise ProviderError(f"unexpected generateContent response type: {type(data).__name__}", retryable=False)
        if "error" in data and "candidates" not in data:
            err = data["error"]
            msg = str(err.get("message", err) if isinstance(err, dict) else err)
            raise ProviderError(f"gemini error: {_scrub_key(msg, self.api_key)}", retryable=False)
        candidates = data.get("candidates") or []
        if not candidates or not isinstance(candidates[0], dict):
            raise ProviderError("gemini response has no candidates", retryable=False)
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        texts = [str(p["text"]) for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
        text = "\n".join(texts) if len(texts) > 1 else (texts[0] if texts else "")
        usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
        tokens_in = int(usage.get("promptTokenCount") or approx_tokens(prompt + (system or "")))
        tokens_out = int(usage.get("candidatesTokenCount") or approx_tokens(text))
        return GenerationResult(
            text=text,
            latency_ms=latency,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            model=str(data.get("modelVersion") or self.model),
            raw=data,
        )


# --------------------------------------------------------------------------- Mock


@dataclass
class MockProfile:
    """Skill and speed profile of a deterministic mock model."""

    skills: dict[str, float] = field(default_factory=dict)
    default_skill: float = 0.5
    base_latency_ms: float = 200.0
    ms_per_token: float = 10.0
    jitter: float = 0.15
    failure_rate: float = 0.0
    tokens_per_word: float = 1.3

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MockProfile":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})

    def to_dict(self) -> dict[str, Any]:
        return {
            "skills": dict(self.skills), "default_skill": self.default_skill,
            "base_latency_ms": self.base_latency_ms, "ms_per_token": self.ms_per_token,
            "jitter": self.jitter, "failure_rate": self.failure_rate,
            "tokens_per_word": self.tokens_per_word,
        }


BUILTIN_MOCKS: dict[str, MockProfile] = {
    "swift-3b": MockProfile(
        skills={"math": 0.55, "extraction": 0.80, "classification": 0.85, "code": 0.35,
                "summarization": 0.60, "instruction": 0.70, "reasoning": 0.40, "tool_call": 0.75},
        base_latency_ms=120.0, ms_per_token=4.0),
    "atlas-8b": MockProfile(
        skills={"math": 0.80, "extraction": 0.92, "classification": 0.88, "code": 0.65,
                "summarization": 0.80, "instruction": 0.88, "reasoning": 0.70, "tool_call": 0.93},
        base_latency_ms=350.0, ms_per_token=12.0),
    "sage-14b": MockProfile(
        skills={"math": 0.95, "extraction": 0.85, "classification": 0.90, "code": 0.88,
                "summarization": 0.92, "instruction": 0.80, "reasoning": 0.92, "tool_call": 0.80},
        base_latency_ms=900.0, ms_per_token=25.0),
}


def unit_hash(*parts: Any) -> float:
    """Deterministic pseudo-random number in [0, 1) derived from *parts*."""
    digest = hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


class MockProvider:
    """Deterministic model simulator.

    The runner passes the benchmark item in ``context`` (keys ``item_id``, ``category``,
    ``reference`` and ``wrong``). The mock answers with the reference when a seeded hash of
    (model, item) falls below its skill for the category, otherwise with the wrong answer.
    Without context it echoes a canned reply. Latency is simulated (not slept) unless
    ``sleep=True``.
    """

    def __init__(self, model: str, profile: MockProfile | None = None, *, seed: int = 0,
                 sleep: bool = False) -> None:
        self.model = model
        self.profile = profile or BUILTIN_MOCKS.get(model) or MockProfile()
        self.seed = seed
        self.sleep = sleep
        self.name = f"mock:{model}"
        self.calls = 0
        self._attempts: dict[str, int] = {}
        self._lock = threading.Lock()

    def list_models(self, timeout: float = 10.0) -> list[str]:
        return sorted(BUILTIN_MOCKS)

    def skill(self, category: str) -> float:
        return float(self.profile.skills.get(category, self.profile.default_skill))

    def generate(self, prompt: str, *, system: str | None = None, timeout: float = 60.0,
                 max_tokens: int | None = None, temperature: float = 0.0,
                 context: dict[str, Any] | None = None) -> GenerationResult:
        ctx = context or {}
        item_id = str(ctx.get("item_id", prompt[:64]))
        category = str(ctx.get("category", "general"))
        with self._lock:
            self.calls += 1
            attempt = self._attempts.get(item_id, 0)
            self._attempts[item_id] = attempt + 1
        if self.profile.failure_rate > 0 and unit_hash("fail", self.seed, self.model, item_id, attempt) < self.profile.failure_rate:
            raise ProviderError(f"mock transient failure ({self.model}, {item_id}, attempt {attempt})")
        if "reference" in ctx:
            correct = unit_hash("skill", self.seed, self.model, item_id) < self.skill(category)
            text = str(ctx["reference"] if correct else ctx.get("wrong", "I am not sure."))
        else:
            text = f"[{self.model}] OK"
        tokens_out = max(1, int(round(len(text.split()) * self.profile.tokens_per_word)))
        tokens_in = max(1, int(round(len((prompt + (system or "")).split()) * self.profile.tokens_per_word)))
        jitter = 1.0 + self.profile.jitter * (2 * unit_hash("lat", self.seed, self.model, item_id) - 1)
        gen_ms = self.profile.ms_per_token * tokens_out * jitter
        latency = (self.profile.base_latency_ms * jitter) + gen_ms
        if latency / 1000.0 > timeout:
            raise ProviderError(f"mock timeout: {latency:.0f} ms > {timeout}s")
        if self.sleep:
            time.sleep(latency / 1000.0)
        return GenerationResult(text=text, latency_ms=latency, tokens_in=tokens_in, tokens_out=tokens_out,
                                model=self.model, gen_ms=gen_ms)


class FunctionProvider:
    """Wrap a plain ``fn(prompt, system) -> str`` callable as a provider (handy in notebooks)."""

    def __init__(self, name: str, fn: Callable[[str, str | None], str]) -> None:
        self.name = name
        self.fn = fn

    def generate(self, prompt: str, *, system: str | None = None, timeout: float = 60.0,
                 max_tokens: int | None = None, temperature: float = 0.0,
                 context: dict[str, Any] | None = None) -> GenerationResult:
        start = time.perf_counter()
        text = self.fn(prompt, system)
        latency = (time.perf_counter() - start) * 1000.0
        return GenerationResult(text=text, latency_ms=latency, tokens_in=approx_tokens(prompt),
                                tokens_out=approx_tokens(text), model=self.name)


# --------------------------------------------------------------------------- specs & factory


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    base_url: str | None = None
    is_uri: bool = False

    @property
    def label(self) -> str:
        sep = "://" if self.is_uri else ":"
        return f"{self.provider}{sep}{self.model}"


def parse_model_spec(spec: str) -> ModelSpec:
    """Parse ``provider:model[@base_url]`` or ``provider://model[@base_url]``.

    Supported providers: ``ollama``, ``openai``, ``anthropic``, ``gemini``, ``mock``
    (plus OpenAI-compatible aliases ``lmstudio``, ``llamacpp``, ``vllm``, ``openai-compat``).
    """
    spec = spec.strip()
    colon = spec.find(":")
    if colon == -1:
        raise ValueError(
            f"model spec {spec!r} must look like provider:model or provider://model "
            f"(e.g. ollama:llama3.1:8b, openai://gpt-4o-mini)"
        )
    is_uri = spec[colon:colon + 3] == "://"
    provider = spec[:colon].lower()
    rest = spec[colon + 3:] if is_uri else spec[colon + 1:]
    base_url = None
    at = rest.rfind("@")
    if at != -1 and rest[at + 1:].startswith(("http://", "https://")):
        rest, base_url = rest[:at], rest[at + 1:]
    if provider in ("lmstudio", "llamacpp", "llama.cpp", "vllm", "openai-compat"):
        provider = "openai"
    if provider not in ("ollama", "openai", "anthropic", "gemini", "mock"):
        raise ValueError(f"unknown provider {provider!r}; use ollama, openai, anthropic, gemini or mock")
    if not rest:
        raise ValueError(f"model spec {spec!r} has an empty model name")
    return ModelSpec(provider, rest, base_url, is_uri=is_uri)


def make_provider(
    spec: str | ModelSpec,
    *,
    seed: int = 0,
    mock_profiles: dict[str, MockProfile] | None = None,
    ollama_url: str | None = None,
    openai_url: str | None = None,
    anthropic_url: str | None = None,
    gemini_url: str | None = None,
    api_key: str | None = None,
) -> Provider:
    """Build a provider from a model spec (``provider:model`` or ``provider://model``)."""
    ms = parse_model_spec(spec) if isinstance(spec, str) else spec
    if ms.provider == "ollama":
        return OllamaProvider(ms.model, ms.base_url or ollama_url)
    if ms.provider == "openai":
        if ms.is_uri:
            return OpenAIProvider(ms.model, ms.base_url or openai_url, api_key=api_key)
        return OpenAICompatProvider(
            ms.model,
            ms.base_url or openai_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_URL,
            api_key=api_key if api_key is not None else os.environ.get("OPENAI_API_KEY"),
        )
    if ms.provider == "anthropic":
        return AnthropicProvider(ms.model, ms.base_url or anthropic_url, api_key=api_key)
    if ms.provider == "gemini":
        return GeminiProvider(ms.model, ms.base_url or gemini_url, api_key=api_key)
    profiles = {**BUILTIN_MOCKS, **(mock_profiles or {})}
    if ms.model not in profiles:
        raise ValueError(f"unknown mock model {ms.model!r}; known: {', '.join(sorted(profiles))}")
    return MockProvider(ms.model, profiles[ms.model], seed=seed)


def load_mock_profiles(path: str) -> dict[str, MockProfile]:
    """Load ``{"name": {"skills": {...}, "base_latency_ms": ...}, ...}`` from JSON."""
    with open(path, encoding="utf-8-sig") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"mock profiles file {path!r} must contain a JSON object")
    out: dict[str, MockProfile] = {}
    for name, cfg in data.items():
        if not isinstance(cfg, dict):
            raise ValueError(f"mock profile {name!r} must be a JSON object")
        out[str(name)] = MockProfile.from_dict(cfg)
    return out


def list_models(provider: str, base_url: str | None = None, *, timeout: float = 10.0,
                api_key: str | None = None, mock_profiles: dict[str, MockProfile] | None = None) -> list[str]:
    """List models available from a provider endpoint (as full model specs)."""
    provider = provider.lower()
    if provider == "ollama":
        names = OllamaProvider("_", base_url).list_models(timeout)
    elif provider == "openai":
        resolved_url = base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_URL
        resolved_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY")
        names = OpenAICompatProvider("_", resolved_url, api_key=resolved_key).list_models(timeout)
    elif provider == "anthropic":
        names = AnthropicProvider("_", base_url, api_key=api_key).list_models(timeout)
    elif provider == "gemini":
        names = GeminiProvider("_", base_url, api_key=api_key).list_models(timeout)
    elif provider == "mock":
        names = sorted({**BUILTIN_MOCKS, **(mock_profiles or {})})
    else:
        raise ValueError(f"unknown provider {provider!r}")
    return [f"{provider}:{n}" for n in names if n]
