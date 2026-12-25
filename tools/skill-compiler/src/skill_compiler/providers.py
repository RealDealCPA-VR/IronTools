"""Optional stdlib-only live HTTP LLM providers for compiled Skill Compiler ``llm`` steps.

Supports ``openai://<model>``, ``anthropic://<model>``, ``gemini://<model>``, and
``ollama://<model>`` using Python's built-in :mod:`urllib.request` with zero third-party
dependencies. Designed as a drop-in ``"llm"`` tool callable when running compiled skills::

    from skill_compiler import http_llm_provider
    from skill import run

    result = run({"dir": "./inv"}, tools={
        "list_files": list_files,
        "read_file": read_file,
        "write_report": write_report,
        "llm": http_llm_provider("openai://gpt-4o-mini"),
    })
"""
from __future__ import annotations

import json
import math
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_OPENAI_URL = "https://api.openai.com/v1"
DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com"
DEFAULT_GEMINI_URL = "https://generativelanguage.googleapis.com"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_ANTHROPIC_VERSION = "2023-06-01"

SUPPORTED_PROVIDERS: tuple[str, ...] = ("openai", "anthropic", "gemini", "ollama")

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_SENSITIVE_QUERY_KEYS = {"key", "api_key", "apikey", "token", "access_token", "secret"}
_SENSITIVE_HEADER_KEYS = {"authorization", "x-api-key", "x-goog-api-key", "api-key"}


class ProviderError(RuntimeError):
    """Raised when an HTTP LLM provider call fails cleanly (no retries)."""

    def __init__(self, message: str, *, retryable: bool = False, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


def _sanitize_url(url: str) -> str:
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
        query = urllib.parse.urlencode(
            [(k, "[REDACTED]" if k.lower() in _SENSITIVE_QUERY_KEYS else v) for k, v in pairs]
        )
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))


def _scrub(text: str, secrets: list[str]) -> str:
    out = text
    for sec in secrets:
        if sec and len(sec) >= 4 and sec in out:
            out = out.replace(sec, "[REDACTED]")
    return out


def _validate_base_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ProviderError(f"unsupported URL scheme {parsed.scheme!r}", retryable=False)
    if not parsed.hostname:
        raise ProviderError(f"base URL has no host: {_sanitize_url(url)!r}", retryable=False)
    return url.rstrip("/")


def _parse_spec(spec: str) -> tuple[str, str, str | None]:
    raw = spec.strip()
    colon = raw.find(":")
    if colon == -1:
        raise ValueError(
            f"provider spec {spec!r} must look like <provider>://<model> "
            f"(e.g. openai://gpt-4o-mini, anthropic://claude-3-5-sonnet-20241022, "
            f"gemini://gemini-2.0-flash, ollama://llama3.1:8b)"
        )
    is_uri = raw[colon:colon + 3] == "://"
    provider = raw[:colon].lower()
    rest = raw[colon + 3:] if is_uri else raw[colon + 1:]
    base_url = None
    at = rest.rfind("@")
    if at != -1 and rest[at + 1:].startswith(("http://", "https://")):
        rest, base_url = rest[:at], rest[at + 1:]
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}; use one of {', '.join(SUPPORTED_PROVIDERS)}")
    if not rest:
        raise ValueError(f"provider spec {spec!r} has an empty model name")
    return provider, rest, base_url


def _clean_key(key: str | None) -> str | None:
    if key is None:
        return None
    stripped = key.strip()
    return stripped or None


def _scrub_key(text: str, api_key: str | None) -> str:
    if not api_key:
        return text
    return _scrub(text, [api_key, f"Bearer {api_key}"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP 3xx redirects to prevent SSRF and credential forwarding."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise urllib.error.HTTPError(req.full_url, code, f"redirect blocked ({msg})", headers, fp)


def _http_post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    if not (isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and math.isfinite(timeout) and timeout > 0):
        raise ValueError("timeout must be a positive finite number")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ProviderError(f"invalid URL: {_sanitize_url(url)!r}", retryable=False)
    safe_url = _sanitize_url(url)
    secrets: list[str] = []
    req_headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "irontools-skill-compiler/0.1",
        **headers,
    }
    for k, v in headers.items():
        if k.lower() in _SENSITIVE_HEADER_KEYS and v:
            secrets.append(v)
            if v.lower().startswith("bearer "):
                secrets.append(v[7:].strip())
    body_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method="POST")
    handlers: list[Any] = [_NoRedirect()]
    if (parsed.hostname or "").lower() in _LOCAL_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:  # pragma: no cover - defensive
            pass
        finally:
            exc.close()
        detail = _scrub(detail, secrets)
        retryable = exc.code >= 500 or exc.code == 429
        raise ProviderError(f"HTTP {exc.code} from {safe_url}: {detail}", retryable=retryable, status=exc.code) from None
    except (socket.timeout, TimeoutError):
        raise ProviderError(f"timeout after {timeout}s calling {safe_url}", retryable=True) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise ProviderError(f"timeout after {timeout}s calling {safe_url}", retryable=True) from None
        raise ProviderError(f"cannot reach {safe_url}: {_scrub(str(exc.reason), secrets)}", retryable=True) from None
    except (ConnectionError, OSError) as exc:
        raise ProviderError(f"connection error calling {safe_url}: {_scrub(str(exc), secrets)}", retryable=True) from None
    try:
        parsed_body = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        raise ProviderError(
            f"invalid JSON from {safe_url}: {_scrub(raw[:200], secrets)!r}", retryable=False
        ) from None
    if not isinstance(parsed_body, dict):
        raise ProviderError(f"unexpected JSON response type from {safe_url}: {type(parsed_body).__name__}", retryable=False)
    return parsed_body


def _split_messages(prompt: Any, system: str | None) -> tuple[str | None, list[dict[str, str]]]:
    sys_parts: list[str] = [system] if system else []
    msgs: list[dict[str, str]] = []
    if isinstance(prompt, list):
        for item in prompt:
            if isinstance(item, dict):
                role = str(item.get("role") or "user")
                content = item.get("content")
                if isinstance(content, list):
                    text = "".join(
                        str(p.get("text", "")) if isinstance(p, dict) else str(p)
                        for p in content
                    )
                else:
                    text = "" if content is None else str(content)
                if role == "system":
                    if text:
                        sys_parts.append(text)
                else:
                    msgs.append({"role": role, "content": text})
            else:
                msgs.append({"role": "user", "content": str(item)})
    else:
        msgs.append({"role": "user", "content": "" if prompt is None else str(prompt)})
    if not msgs:
        msgs.append({"role": "user", "content": ""})
    return ("\n".join(sys_parts) if sys_parts else None), msgs


class HttpLLMProvider:
    """Stdlib live HTTP LLM callable supporting ``openai://``, ``anthropic://``, ``gemini://``, ``ollama://``.

    Accepts both positional ``provider("...")`` and keyword ``provider(prompt="...")`` calls
    so it plugs directly into compiled skills as ``tools={"llm": provider}``.
    """

    def __init__(
        self,
        spec: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
        system: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        anthropic_version: str = DEFAULT_ANTHROPIC_VERSION,
    ) -> None:
        if not (isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and math.isfinite(timeout) and timeout > 0):
            raise ValueError("timeout must be a positive finite number")
        provider, model, spec_url = _parse_spec(spec)
        self.provider = provider
        self.model = model[7:] if (provider == "gemini" and model.startswith("models/")) else model
        self.spec = f"{provider}://{self.model}"
        self.timeout = float(timeout)
        self.system = system
        self.temperature = float(temperature)
        self.max_tokens = max_tokens
        self.anthropic_version = anthropic_version
        self.last_latency_ms: float = 0.0
        self.last_usage: dict[str, int] = {}

        chosen_url = base_url or spec_url
        if provider == "openai":
            raw_url = chosen_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_URL
            url = _validate_base_url(raw_url)
            self.base_url = url[:-3] if url.endswith("/v1") else url
            self.api_key = _clean_key(api_key if api_key is not None else os.environ.get("OPENAI_API_KEY"))
        elif provider == "anthropic":
            raw_url = chosen_url or os.environ.get("ANTHROPIC_BASE_URL") or DEFAULT_ANTHROPIC_URL
            url = _validate_base_url(raw_url)
            self.base_url = url[:-3] if url.endswith("/v1") else url
            self.api_key = _clean_key(api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY"))
        elif provider == "gemini":
            raw_url = chosen_url or os.environ.get("GEMINI_BASE_URL") or DEFAULT_GEMINI_URL
            url = _validate_base_url(raw_url)
            self.base_url = url[:-7] if url.endswith("/v1beta") else url
            self.api_key = _clean_key(api_key if api_key is not None else os.environ.get("GEMINI_API_KEY"))
        else:  # ollama
            raw_url = (chosen_url or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).strip()
            if "://" not in raw_url:
                raw_url = "http://" + raw_url
            self.base_url = _validate_base_url(raw_url)
            self.api_key = _clean_key(api_key)

    def _require_key(self, env_var: str) -> str:
        if not self.api_key:
            raise ProviderError(
                f"missing API key for {self.provider}: set {env_var} or pass api_key",
                retryable=False,
            )
        return self.api_key

    def __call__(
        self,
        prompt: Any = "",
        *,
        model: str | None = None,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> str:
        active_model = model or self.model
        temp = self.temperature if temperature is None else float(temperature)
        mtok = self.max_tokens if max_tokens is None else max_tokens
        tout = self.timeout if timeout is None else float(timeout)
        sys_text, msgs = _split_messages(prompt, system if system is not None else self.system)

        t0 = time.perf_counter()
        if self.provider == "openai":
            key = self._require_key("OPENAI_API_KEY")
            full_msgs = ([{"role": "system", "content": sys_text}] if sys_text else []) + msgs
            payload: dict[str, Any] = {
                "model": active_model,
                "messages": full_msgs,
                "temperature": temp,
                "stream": False,
            }
            if mtok:
                payload["max_tokens"] = int(mtok)
            data = _http_post_json(
                f"{self.base_url}/v1/chat/completions",
                payload,
                headers={"Authorization": f"Bearer {key}"},
                timeout=tout,
            )
            if "error" in data and "choices" not in data:
                err = data["error"]
                msg = str(err.get("message", err) if isinstance(err, dict) else err)
                raise ProviderError(f"openai error: {_scrub_key(msg, key)}")
            choices = data.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                raise ProviderError("openai response has no choices")
            msg = choices[0].get("message") or {}
            text = str(msg.get("content") if msg.get("content") is not None else choices[0].get("text", ""))
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            self.last_usage = {
                "tokens_in": int(usage.get("prompt_tokens") or 0),
                "tokens_out": int(usage.get("completion_tokens") or 0),
            }

        elif self.provider == "anthropic":
            key = self._require_key("ANTHROPIC_API_KEY")
            payload = {
                "model": active_model,
                "max_tokens": int(mtok) if mtok else 1024,
                "messages": msgs,
                "temperature": temp,
            }
            if sys_text:
                payload["system"] = sys_text
            data = _http_post_json(
                f"{self.base_url}/v1/messages",
                payload,
                headers={"x-api-key": key, "anthropic-version": self.anthropic_version},
                timeout=tout,
            )
            if data.get("type") == "error" or ("error" in data and "content" not in data):
                err = data.get("error")
                msg = str(err.get("message", err) if isinstance(err, dict) else err)
                raise ProviderError(f"anthropic error: {_scrub_key(msg, key)}")
            blocks = data.get("content")
            if not isinstance(blocks, list):
                raise ProviderError("anthropic response missing 'content' blocks")
            parts = [str(b["text"]) for b in blocks if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
            text = "\n".join(parts) if len(parts) > 1 else (parts[0] if parts else "")
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            self.last_usage = {
                "tokens_in": int(usage.get("input_tokens") or 0),
                "tokens_out": int(usage.get("output_tokens") or 0),
            }

        elif self.provider == "gemini":
            key = self._require_key("GEMINI_API_KEY")
            contents = [
                {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in msgs
            ]
            gen_cfg: dict[str, Any] = {"temperature": temp}
            if mtok:
                gen_cfg["maxOutputTokens"] = int(mtok)
            payload = {"contents": contents, "generationConfig": gen_cfg}
            if sys_text:
                payload["systemInstruction"] = {"parts": [{"text": sys_text}]}
            clean_model = active_model[7:] if active_model.startswith("models/") else active_model
            quoted = urllib.parse.quote(clean_model, safe="")
            data = _http_post_json(
                f"{self.base_url}/v1beta/models/{quoted}:generateContent",
                payload,
                headers={"x-goog-api-key": key},
                timeout=tout,
            )
            if "error" in data and "candidates" not in data:
                err = data["error"]
                msg = str(err.get("message", err) if isinstance(err, dict) else err)
                raise ProviderError(f"gemini error: {_scrub_key(msg, key)}")
            cands = data.get("candidates") or []
            if not cands or not isinstance(cands[0], dict):
                raise ProviderError("gemini response has no candidates")
            parts_raw = (cands[0].get("content") or {}).get("parts") or []
            parts = [str(p["text"]) for p in parts_raw if isinstance(p, dict) and isinstance(p.get("text"), str)]
            text = "\n".join(parts) if len(parts) > 1 else (parts[0] if parts else "")
            usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
            self.last_usage = {
                "tokens_in": int(usage.get("promptTokenCount") or 0),
                "tokens_out": int(usage.get("candidatesTokenCount") or 0),
            }

        else:  # ollama
            full_msgs = ([{"role": "system", "content": sys_text}] if sys_text else []) + msgs
            opts: dict[str, Any] = {"temperature": temp}
            if mtok:
                opts["num_predict"] = int(mtok)
            payload = {
                "model": active_model,
                "messages": full_msgs,
                "stream": False,
                "options": opts,
            }
            data = _http_post_json(
                f"{self.base_url}/api/chat",
                payload,
                headers={},
                timeout=tout,
            )
            if "error" in data and not (data.get("message") or {}).get("content"):
                raise ProviderError(f"ollama error: {_scrub_key(str(data['error']), self.api_key)}")
            text = str((data.get("message") or {}).get("content", ""))
            self.last_usage = {
                "tokens_in": int(data.get("prompt_eval_count") or 0),
                "tokens_out": int(data.get("eval_count") or 0),
            }

        self.last_latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return text


def http_llm_provider(
    spec: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: float = 60.0,
    system: str | None = None,
    temperature: float = 0.0,
    max_tokens: int | None = None,
) -> HttpLLMProvider:
    """Create a stdlib :class:`HttpLLMProvider` callable from ``openai://``, ``anthropic://``, ``gemini://``, or ``ollama://``."""
    return HttpLLMProvider(
        spec,
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        system=system,
        temperature=temperature,
        max_tokens=max_tokens,
    )
