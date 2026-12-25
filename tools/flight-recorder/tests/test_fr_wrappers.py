"""Tests for 2-line zero-dependency duck-typed SDK wrappers and @trace_tool."""
from __future__ import annotations

import types
from pathlib import Path
from typing import Any

import pytest

from flight_recorder import (
    FakeClock,
    Recorder,
    trace_tool,
    validate_file,
    wrap_anthropic,
    wrap_gemini,
    wrap_openai,
)


def _rec(tmp_path: Path) -> Recorder:
    return Recorder(
        goal="wrapper test",
        agent="wrapped-agent",
        inputs={"q": "hello"},
        path=tmp_path / "wrapped.jsonl",
        clock=FakeClock(),
        deterministic=True,
        capture_env=False,
    )


# --------------------------------------------------------------------------- OpenAI


class _FakeOpenAIClient:
    def __init__(self) -> None:
        self.base_url = "https://api.example.test/v1"
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._chat_create))
        self.responses = types.SimpleNamespace(create=self._responses_create)
        self.fail_with: Exception | None = None
        self.next_chat_resp: Any = None
        self.next_resp_resp: Any = None

    def _chat_create(self, **kwargs: Any) -> Any:
        if self.fail_with is not None:
            raise self.fail_with
        return self.next_chat_resp

    def _responses_create(self, **kwargs: Any) -> Any:
        if self.fail_with is not None:
            raise self.fail_with
        return self.next_resp_resp


def test_wrap_openai_chat_responses_tools_and_errors(tmp_path: Path) -> None:
    raw_client = _FakeOpenAIClient()
    chat_resp = types.SimpleNamespace(
        model="gpt-4o-mini",
        choices=[
            types.SimpleNamespace(
                message=types.SimpleNamespace(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        types.SimpleNamespace(
                            id="call_1",
                            function=types.SimpleNamespace(name="lookup_price", arguments='{"sku":"WIDGET"}'),
                        )
                    ],
                )
            )
        ],
        usage=types.SimpleNamespace(prompt_tokens=21, completion_tokens=9),
    )
    responses_resp = types.SimpleNamespace(
        model="gpt-4o",
        output_text="The widget costs $19.99.",
        output=[
            types.SimpleNamespace(
                type="message",
                content=[types.SimpleNamespace(type="output_text", text="The widget costs $19.99.")],
            ),
            types.SimpleNamespace(
                type="function_call",
                call_id="fc_2",
                name="audit_log",
                arguments='{"event":"quoted"}',
            ),
        ],
        usage=types.SimpleNamespace(input_tokens=30, output_tokens=7),
    )
    raw_client.next_chat_resp = chat_resp
    raw_client.next_resp_resp = responses_resp

    with _rec(tmp_path) as rec:
        client = wrap_openai(raw_client, rec)
        assert client.base_url == "https://api.example.test/v1"

        @trace_tool(rec)
        def lookup_price(sku: str) -> float:
            return 19.99

        r1 = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": "Price of WIDGET?"}],
            temperature=0.0,
        )
        assert r1 is chat_resp
        assert lookup_price("WIDGET") == 19.99

        r2 = client.responses.create(model="gpt-4o", input="Quote WIDGET", instructions="Be brief.")
        assert r2 is responses_resp

    rep = validate_file(tmp_path / "wrapped.jsonl")
    assert rep.ok and rep.errors == [] and rep.warnings == [], rep.render()

    run = rec.to_run()
    llms = run.llm_calls
    assert len(llms) == 2
    assert llms[0].data["model"] == "gpt-4o-mini"
    assert (llms[0].data["tokens_in"], llms[0].data["tokens_out"]) == (21, 9)
    assert llms[0].data["tool_calls"] == [{"call_id": "call_1", "tool": "lookup_price", "args": {"sku": "WIDGET"}}]
    assert llms[1].data["response"] == "The widget costs $19.99."
    assert llms[1].data["tool_calls"] == [{"call_id": "fc_2", "tool": "audit_log", "args": {"event": "quoted"}}]
    assert len(run.tool_calls) == 1 and run.tool_calls[0].data["tool"] == "lookup_price"


def test_wrap_openai_preserves_exception_and_redacts_secrets(tmp_path: Path) -> None:
    raw_client = _FakeOpenAIClient()
    secret = "sk-proj-SUPERSECRETKEY1234567890"
    raw_client.fail_with = RuntimeError(f"auth failed with {secret}")

    with pytest.raises(RuntimeError, match="auth failed"):
        with _rec(tmp_path) as rec:
            client = wrap_openai(raw_client, rec)
            client.chat.completions.create(model="gpt-4o", messages=[{"role": "user", "content": f"key={secret}"}])

    raw_text = (tmp_path / "wrapped.jsonl").read_text(encoding="utf-8")
    assert secret not in raw_text
    assert "REDACTED" in raw_text
    run = rec.to_run()
    assert run.status == "failure"
    assert len(run.of_type("error")) == 1  # recorded once, not duplicated on context exit
    rep = validate_file(tmp_path / "wrapped.jsonl")
    assert rep.ok and rep.errors == [] and rep.warnings == [], rep.render()


# --------------------------------------------------------------------------- Anthropic


def test_wrap_anthropic_messages_tool_use_thinking_and_error(tmp_path: Path) -> None:
    resp = types.SimpleNamespace(
        id="msg_1",
        model="claude-3-5-sonnet-20241022",
        content=[
            types.SimpleNamespace(type="thinking", thinking="Check inventory first."),
            types.SimpleNamespace(type="text", text="Checking inventory."),
            types.SimpleNamespace(type="tool_use", id="tu_1", name="check_stock", input={"sku": "ABC"}),
        ],
        usage=types.SimpleNamespace(input_tokens=44, output_tokens=19),
    )
    raw = types.SimpleNamespace(
        messages=types.SimpleNamespace(create=lambda **kw: resp),
        api_version="2023-06-01",
    )

    with _rec(tmp_path) as rec:
        client = wrap_anthropic(raw, rec)
        assert client.api_version == "2023-06-01"
        got = client.messages.create(
            model="claude-3-5-sonnet-20241022",
            system="You are helpful.",
            messages=[{"role": "user", "content": "Is ABC in stock?"}],
        )
        assert got is resp

    rep = validate_file(tmp_path / "wrapped.jsonl")
    assert rep.ok and rep.errors == [] and rep.warnings == [], rep.render()
    run = rec.to_run()
    assert len(run.of_type("decision")) == 1
    llm = run.llm_calls[0]
    assert llm.data["response"] == "Checking inventory."
    assert (llm.data["tokens_in"], llm.data["tokens_out"]) == (44, 19)
    assert llm.data["tool_calls"] == [{"call_id": "tu_1", "tool": "check_stock", "args": {"sku": "ABC"}}]

    # Error preservation
    def boom(**kw: Any) -> Any:
        raise ValueError("overloaded")

    raw_err = types.SimpleNamespace(messages=types.SimpleNamespace(create=boom))
    rec_err = _rec(tmp_path)
    with pytest.raises(ValueError, match="overloaded"):
        with rec_err:
            wrap_anthropic(raw_err, rec_err).messages.create(model="claude", messages=[{"role": "user", "content": "hi"}])
    assert len(rec_err.to_run().of_type("error")) == 1


# --------------------------------------------------------------------------- Gemini


class _GeminiFuncOnlyResponse:
    """Mimics real google-genai response where accessing `.text` raises ValueError on function_call-only replies."""

    def __init__(self) -> None:
        self.model_version = "gemini-2.0-flash"
        self.candidates = [
            types.SimpleNamespace(
                content=types.SimpleNamespace(
                    parts=[
                        types.SimpleNamespace(
                            text=None,
                            function_call=types.SimpleNamespace(name="fx_rate", args={"from": "USD", "to": "EUR"}),
                        )
                    ]
                )
            )
        ]
        self.usage_metadata = types.SimpleNamespace(prompt_token_count=17, candidates_token_count=8)

    @property
    def text(self) -> str:
        raise ValueError("Cannot extract text from function_call-only candidate")


def test_wrap_gemini_both_sdk_styles_and_errors(tmp_path: Path) -> None:
    fn_resp = _GeminiFuncOnlyResponse()
    text_resp = types.SimpleNamespace(
        text="92 EUR",
        candidates=[types.SimpleNamespace(content=types.SimpleNamespace(parts=[types.SimpleNamespace(text="92 EUR")]))],
        usage_metadata=types.SimpleNamespace(prompt_token_count=25, candidates_token_count=4),
    )

    new_sdk_client = types.SimpleNamespace(
        models=types.SimpleNamespace(generate_content=lambda **kw: fn_resp),
    )
    legacy_model = types.SimpleNamespace(
        model_name="gemini-1.5-pro",
        generate_content=lambda contents, **kw: text_resp,
    )

    with _rec(tmp_path) as rec:
        g1 = wrap_gemini(new_sdk_client, rec)
        r1 = g1.models.generate_content(model="gemini-2.0-flash", contents="100 USD to EUR?")
        assert r1 is fn_resp

        g2 = wrap_gemini(legacy_model, rec)
        r2 = g2.generate_content("Format 92 EUR")
        assert r2 is text_resp

    rep = validate_file(tmp_path / "wrapped.jsonl")
    assert rep.ok and rep.errors == [] and rep.warnings == [], rep.render()
    llms = rec.to_run().llm_calls
    assert len(llms) == 2
    assert llms[0].data["tool_calls"] == [{"tool": "fx_rate", "args": {"from": "USD", "to": "EUR"}}]
    assert (llms[0].data["tokens_in"], llms[0].data["tokens_out"]) == (17, 8)
    assert llms[1].data["model"] == "gemini-1.5-pro" and llms[1].data["response"] == "92 EUR"

    # Exception preservation
    bad_client = types.SimpleNamespace(
        models=types.SimpleNamespace(generate_content=lambda **kw: (_ for _ in ()).throw(TimeoutError("deadline")))
    )
    rec2 = _rec(tmp_path)
    with pytest.raises(TimeoutError, match="deadline"):
        with rec2:
            wrap_gemini(bad_client, rec2).models.generate_content(model="gemini-2.0-flash", contents="hi")
    assert len(rec2.to_run().of_type("error")) == 1


# --------------------------------------------------------------------------- trace_tool


def test_trace_tool_success_custom_name_and_exception(tmp_path: Path) -> None:
    with _rec(tmp_path) as rec:
        @trace_tool(rec)
        def multiply(a: int, b: int) -> int:
            return a * b

        @trace_tool(rec, name="safe_div")
        def divide(a: float, b: float) -> float:
            return a / b

        assert multiply(6, 7) == 42
        with pytest.raises(ZeroDivisionError):
            divide(1, 0)

    rep = validate_file(tmp_path / "wrapped.jsonl")
    assert rep.ok and rep.errors == [] and rep.warnings == [], rep.render()
    run = rec.to_run()
    pairs = run.tool_pairs()
    assert len(pairs) == 2
    assert pairs[0][0].data["tool"] == "multiply" and pairs[0][1].data["ok"] is True and pairs[0][1].data["output"] == 42
    assert pairs[1][0].data["tool"] == "safe_div"
    assert pairs[1][1].data["ok"] is False and pairs[1][1].data["output"] is None
    assert "ZeroDivisionError" in pairs[1][1].data["error"]
    assert pairs[1][1].data["latency_ms"] >= 0.0


def test_client_proxy_supports_context_manager(tmp_path: Path) -> None:
    events_seen: list[str] = []

    class _CMClient(_FakeOpenAIClient):
        def __enter__(self) -> "_CMClient":
            events_seen.append("enter")
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            events_seen.append("exit")
            return False

    raw = _CMClient()
    raw.next_chat_resp = types.SimpleNamespace(
        model="gpt-4o-mini",
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(role="assistant", content="cm-ok", tool_calls=[]))],
        usage=types.SimpleNamespace(prompt_tokens=4, completion_tokens=2),
    )

    with _rec(tmp_path) as rec:
        with wrap_openai(raw, rec) as client:
            r = client.chat.completions.create(model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}])
            assert r is raw.next_chat_resp

    assert events_seen == ["enter", "exit"]
    assert len(rec.to_run().llm_calls) == 1
    assert rec.to_run().llm_calls[0].data["response"] == "cm-ok"
    rep = validate_file(tmp_path / "wrapped.jsonl")
    assert rep.ok and rep.errors == [] and rep.warnings == [], rep.render()
