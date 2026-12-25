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


def http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
    method: str | None = None,
) -> Any:
    """GET (payload None) or POST JSON to *url* and decode the JSON response."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ProviderError(f"unsupported URL scheme {parsed.scheme!r}", retryable=False)
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "irontools-model-profiler/0.1"}
    if headers:
        hdrs.update(headers)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method or ("POST" if data else "GET"))
    opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}))
              if (parsed.hostname or "").lower() in _LOCAL_HOSTS else urllib.request.build_opener())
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
        retryable = exc.code >= 500 or exc.code == 429
        raise ProviderError(f"HTTP {exc.code} from {url}: {detail}", retryable=retryable, status=exc.code) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise ProviderError(f"timeout after {timeout}s calling {url}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise ProviderError(f"timeout after {timeout}s calling {url}") from exc
        raise ProviderError(f"cannot reach {url}: {exc.reason}") from exc
    except (ConnectionError, OSError) as exc:
        raise ProviderError(f"connection error calling {url}: {exc}") from exc
    try:
        return json.loads(body) if body.strip() else {}
    except json.JSONDecodeError as exc:
        # Some servers ignore stream=false and send JSON lines; merge them.
        merged = _merge_json_lines(body)
        if merged is not None:
            return merged
        raise ProviderError(f"invalid JSON from {url}: {body[:200]!r}", retryable=False) from exc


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

    def __init__(self, model: str, base_url: str = DEFAULT_OLLAMA_URL, *, use_chat: bool = True,
                 options: dict[str, Any] | None = None, keep_alive: str | None = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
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
        self.api_key = api_key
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
            raise ProviderError(f"server error: {err.get('message', err) if isinstance(err, dict) else err}",
                                retryable=False)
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

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


def parse_model_spec(spec: str) -> ModelSpec:
    """Parse ``provider:model[@base_url]``. The provider is split on the first colon."""
    spec = spec.strip()
    if ":" not in spec:
        raise ValueError(f"model spec {spec!r} must look like provider:model (e.g. ollama:llama3.1:8b)")
    provider, rest = spec.split(":", 1)
    provider = provider.lower()
    base_url = None
    at = rest.rfind("@")
    if at != -1 and rest[at + 1:].startswith(("http://", "https://")):
        rest, base_url = rest[:at], rest[at + 1:]
    if provider in ("lmstudio", "llamacpp", "llama.cpp", "vllm", "openai-compat"):
        provider = "openai"
    if provider not in ("ollama", "openai", "mock"):
        raise ValueError(f"unknown provider {provider!r}; use ollama, openai or mock")
    if not rest:
        raise ValueError(f"model spec {spec!r} has an empty model name")
    return ModelSpec(provider, rest, base_url)


def make_provider(spec: str | ModelSpec, *, seed: int = 0, mock_profiles: dict[str, MockProfile] | None = None,
                  ollama_url: str = DEFAULT_OLLAMA_URL, openai_url: str = DEFAULT_OPENAI_URL,
                  api_key: str | None = None) -> Provider:
    """Build a provider from a model spec."""
    ms = parse_model_spec(spec) if isinstance(spec, str) else spec
    if ms.provider == "ollama":
        return OllamaProvider(ms.model, ms.base_url or ollama_url)
    if ms.provider == "openai":
        return OpenAICompatProvider(ms.model, ms.base_url or openai_url, api_key=api_key)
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
        names = OllamaProvider("_", base_url or DEFAULT_OLLAMA_URL).list_models(timeout)
    elif provider == "openai":
        names = OpenAICompatProvider("_", base_url or DEFAULT_OPENAI_URL, api_key=api_key).list_models(timeout)
    elif provider == "mock":
        names = sorted({**BUILTIN_MOCKS, **(mock_profiles or {})})
    else:
        raise ValueError(f"unknown provider {provider!r}")
    return [f"{provider}:{n}" for n in names if n]
