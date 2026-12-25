from __future__ import annotations

import pytest

from mp_fake_server import FakeLLMServer
from model_profiler import (
    MockProfile,
    MockProvider,
    OllamaProvider,
    OpenAICompatProvider,
    ProviderError,
    list_models,
    make_provider,
    parse_model_spec,
)
from model_profiler.providers import FunctionProvider, GenerationResult, http_json, unit_hash


@pytest.fixture()
def server():
    with FakeLLMServer() as srv:
        yield srv


def test_parse_model_spec():
    s = parse_model_spec("ollama:llama3.1:8b")
    assert (s.provider, s.model, s.base_url) == ("ollama", "llama3.1:8b", None)
    s = parse_model_spec("openai:meta/llama-3@http://localhost:1234")
    assert (s.provider, s.model, s.base_url) == ("openai", "meta/llama-3", "http://localhost:1234")
    assert parse_model_spec("lmstudio:qwen").provider == "openai"
    assert parse_model_spec("mock:atlas-8b").label == "mock:atlas-8b"
    for bad in ("nocolon", "foo:bar", "ollama:"):
        with pytest.raises(ValueError):
            parse_model_spec(bad)


def test_ollama_chat_generate_and_tags(server):
    p = OllamaProvider("llama3.1:8b", server.url)
    r = p.generate("What is 6*7?", system="be terse", temperature=0.1, max_tokens=5)
    assert r.text == "42" and r.tokens_in == 11 and r.tokens_out == 3
    assert r.gen_ms == pytest.approx(30.0) and r.tokens_per_sec == pytest.approx(100.0)
    method, path, payload = server.requests[-1]
    assert path == "/api/chat" and payload["stream"] is False
    assert payload["messages"][0] == {"role": "system", "content": "be terse"}
    assert payload["options"]["num_predict"] == 5 and payload["options"]["temperature"] == 0.1
    g = OllamaProvider("llama3.1:8b", server.url, use_chat=False).generate("hi", system="sys")
    assert g.text == "42" and "context" not in g.raw
    assert server.requests[-1][2]["system"] == "sys"
    assert p.list_models() == ["llama3.1:8b", "qwen2.5:7b"]
    assert list_models("ollama", server.url) == ["ollama:llama3.1:8b", "ollama:qwen2.5:7b"]


def test_ollama_json_lines_and_error_field(server):
    server.mode = "jsonlines"
    r = OllamaProvider("m", server.url).generate("x")
    assert r.text == "42" and r.tokens_out == 2
    server.mode = "error_field"
    with pytest.raises(ProviderError) as exc:
        OllamaProvider("m", server.url).generate("x")
    assert not exc.value.retryable


def test_openai_compat(server):
    p = OpenAICompatProvider("local-model", server.url + "/v1", api_key="test-token")
    r = p.generate("hi", system="s", max_tokens=9)
    assert r.text == "42" and r.tokens_in == 12 and r.tokens_out == 4 and r.gen_ms == 40.0
    _, path, payload = server.requests[-1]
    assert path == "/v1/chat/completions" and payload["max_tokens"] == 9 and payload["stream"] is False
    assert p.list_models() == ["local-model", "phi-4"]
    auth = [h for m, pth, h in server.requests if m == "GET"][-1]
    assert auth.get("Authorization") == "Bearer test-token"
    server.mode = "no_choices"
    with pytest.raises(ProviderError, match="no choices"):
        p.generate("x")
    server.mode = "error_field"
    with pytest.raises(ProviderError, match="bad model"):
        p.generate("x")


def test_http_errors(server):
    server.fail_next = 1
    with pytest.raises(ProviderError) as exc:
        OllamaProvider("m", server.url).generate("x")
    assert exc.value.retryable and exc.value.status == 500
    with pytest.raises(ProviderError) as exc:
        http_json(server.url + "/missing")
    assert exc.value.status == 404 and not exc.value.retryable
    server.mode = "badjson"
    with pytest.raises(ProviderError, match="invalid JSON"):
        OpenAICompatProvider("m", server.url).generate("x")


def test_timeout(server):
    server.delay = 1.0
    with pytest.raises(ProviderError, match="timeout"):
        OllamaProvider("m", server.url).generate("x", timeout=0.2)


def test_unreachable_server():
    with pytest.raises(ProviderError, match="cannot reach|connection|timeout"):
        http_json("http://127.0.0.1:9/api/tags", timeout=1.0)


def test_mock_provider_deterministic_by_skill():
    prof = MockProfile(skills={"math": 0.5}, base_latency_ms=100, ms_per_token=10, jitter=0.0)
    p = MockProvider("m", prof, seed=7)
    answers = [p.generate("q", context={"item_id": f"i{k}", "category": "math", "reference": "R", "wrong": "W"}).text
               for k in range(400)]
    frac = answers.count("R") / len(answers)
    assert 0.4 < frac < 0.6
    q = MockProvider("m", prof, seed=7)
    again = [q.generate("q", context={"item_id": f"i{k}", "category": "math", "reference": "R", "wrong": "W"}).text
             for k in range(400)]
    assert answers == again
    r = p.generate("hello there", context={"item_id": "z", "category": "math", "reference": "one two", "wrong": "x"})
    assert r.latency_ms == pytest.approx(100 + 10 * r.tokens_out)
    assert p.generate("no context").text == "[m] OK"


def test_mock_failure_injection_and_timeout():
    p = MockProvider("f", MockProfile(failure_rate=1.0))
    with pytest.raises(ProviderError, match="transient"):
        p.generate("x")
    slow = MockProvider("s", MockProfile(base_latency_ms=5000, jitter=0))
    with pytest.raises(ProviderError, match="timeout"):
        slow.generate("x", timeout=1.0)


def test_make_provider_and_list_models():
    assert isinstance(make_provider("ollama:x"), OllamaProvider)
    assert isinstance(make_provider("openai:y", openai_url="http://h:1"), OpenAICompatProvider)
    assert isinstance(make_provider("mock:atlas-8b"), MockProvider)
    custom = make_provider("mock:mine", mock_profiles={"mine": MockProfile(default_skill=1.0)})
    assert custom.skill("anything") == 1.0
    with pytest.raises(ValueError):
        make_provider("mock:unknown-model")
    assert "mock:atlas-8b" in list_models("mock")
    with pytest.raises(ValueError):
        list_models("bogus")


def test_function_provider_and_helpers():
    fp = FunctionProvider("echo", lambda p, s: p.upper())
    assert fp.generate("abc").text == "ABC"
    assert GenerationResult("x", 0.0, tokens_out=3).tokens_per_sec == 0.0
    assert 0 <= unit_hash("a", 1) < 1 and unit_hash("a", 1) == unit_hash("a", 1)
    assert MockProfile.from_dict({"default_skill": 0.3, "junk": 1}).default_skill == 0.3
