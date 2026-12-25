"""2-line zero-dependency duck-typed SDK wrappers for recording live agent calls.

No third-party SDK packages are imported or required: every wrapper uses pure Python
duck-typing over the client's methods and response shapes, returning original SDK
objects untouched and re-raising original exceptions transparently.

Example::

    with Recorder(goal="Answer question", agent="assistant", path="run.jsonl") as rec:
        client = wrap_openai(OpenAI(), rec)

        @trace_tool(rec)
        def lookup_price(sku: str) -> float:
            return 19.99

        resp = client.chat.completions.create(model="gpt-4o-mini", messages=[...])
"""
from __future__ import annotations

import functools
import json
from typing import Any, Callable, TypeVar

from .recorder import ABORT_EXCEPTIONS, Recorder
from .trace import estimate_tokens, to_jsonable

F = TypeVar("F", bound=Callable[..., Any])


# --------------------------------------------------------------------------- helpers


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first matching attribute or dict key from *obj*."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        for n in names:
            if n in obj and obj[n] is not None:
                return obj[n]
        return default
    for n in names:
        val = getattr(obj, n, None)
        if val is not None:
            return val
    return default


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _extract_int(obj: Any, *names: str) -> int | None:
    val = _get(obj, *names)
    return int(val) if (_is_int(val) and val >= 0) else None


def _parse_args(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}
        try:
            parsed = json.loads(s)
            if isinstance(parsed, dict):
                return parsed
            return {"value": parsed}
        except json.JSONDecodeError:
            return {"raw": raw}
    # Handle protobuf MapComposite / mapping-like objects
    if hasattr(raw, "items") and callable(raw.items):
        try:
            return {str(k): v for k, v in raw.items()}
        except Exception:  # pragma: no cover - defensive
            pass
    return {"value": to_jsonable(raw)}


def _flatten_content(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            else:
                txt = _get(item, "text", "content", "output_text")
                if isinstance(txt, str):
                    parts.append(txt)
        return "\n".join(p for p in parts if p)
    return str(value)


def _normalize_messages(messages: Any, *, system: Any = None) -> str | list[dict[str, Any]]:
    """Normalize prompt inputs into a valid IronTrace ``llm_call.data.prompt``."""
    out: list[dict[str, Any]] = []
    if system is not None:
        stext = _flatten_content(system)
        if stext:
            out.append({"role": "system", "content": stext})
    if messages is None:
        return out if out else ""
    if isinstance(messages, str):
        if out:
            out.append({"role": "user", "content": messages})
            return out
        return messages
    if isinstance(messages, list):
        for item in messages:
            if isinstance(item, str):
                out.append({"role": "user", "content": item})
            elif isinstance(item, dict):
                msg = dict(item)
                msg.setdefault("role", "user")
                if "content" not in msg or msg["content"] is None:
                    msg["content"] = _flatten_content(msg.get("parts") or msg.get("text") or "")
                elif not isinstance(msg["content"], str):
                    msg["content"] = _flatten_content(msg["content"])
                out.append(msg)
            else:
                role = _get(item, "role", default="user")
                parts = _get(item, "parts")
                content = _get(item, "content", "text")
                text = _flatten_content(parts if parts is not None else content)
                out.append({"role": str(role), "content": text})
        return out if out else ""
    if isinstance(messages, dict):
        role = str(messages.get("role") or "user")
        content = _flatten_content(messages.get("parts") if "parts" in messages else messages.get("content", messages))
        out.append({"role": role, "content": content})
        return out
    text = _flatten_content(messages)
    if out:
        out.append({"role": "user", "content": text})
        return out
    return text


class _ClientProxy:
    """Transparent attribute proxy that overrides only selected attributes."""

    def __init__(self, target: Any, overrides: dict[str, Any]) -> None:
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_overrides", overrides)

    def __getattr__(self, name: str) -> Any:
        overrides = object.__getattribute__(self, "_overrides")
        if name in overrides:
            return overrides[name]
        return getattr(object.__getattribute__(self, "_target"), name)

    def __enter__(self) -> Any:
        target = object.__getattribute__(self, "_target")
        enter = getattr(target, "__enter__", None)
        if callable(enter):
            entered = enter()
            return self if entered is target else entered
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        target = object.__getattribute__(self, "_target")
        exit_fn = getattr(target, "__exit__", None)
        if callable(exit_fn):
            return exit_fn(exc_type, exc, tb)
        return False

    def __repr__(self) -> str:
        return f"<FlightRecorderProxy wrapping {object.__getattribute__(self, '_target')!r}>"


def _record_error(recorder: Recorder, exc: BaseException, *, context: dict[str, Any], span_id: str, parent_id: str | None) -> None:
    if not isinstance(exc, ABORT_EXCEPTIONS) and id(exc) not in recorder._seen_exc:
        recorder._record_exception(exc, context=context, span_id=span_id, parent_id=parent_id)


# --------------------------------------------------------------------------- OpenAI


def _extract_openai_chat(resp: Any) -> tuple[str, int | None, int | None, list[dict[str, Any]], str | None]:
    model = _get(resp, "model")
    usage = _get(resp, "usage")
    tin = _extract_int(usage, "prompt_tokens", "input_tokens")
    tout = _extract_int(usage, "completion_tokens", "output_tokens")
    choices = _get(resp, "choices") or []
    text = ""
    tool_calls: list[dict[str, Any]] = []
    if choices:
        first = choices[0]
        msg = _get(first, "message")
        if msg is not None:
            text = _flatten_content(_get(msg, "content"))
            raw_tcs = _get(msg, "tool_calls") or []
            for tc in raw_tcs:
                fn = _get(tc, "function") or tc
                tname = str(_get(fn, "name", default="tool"))
                targs = _parse_args(_get(fn, "arguments", "args"))
                tc_entry: dict[str, Any] = {"tool": tname, "args": targs}
                cid = _get(tc, "id", "call_id")
                if cid is not None:
                    tc_entry["call_id"] = str(cid)
                tool_calls.append(tc_entry)
            legacy_fc = _get(msg, "function_call")
            if legacy_fc is not None:
                tool_calls.append({
                    "tool": str(_get(legacy_fc, "name", default="tool")),
                    "args": _parse_args(_get(legacy_fc, "arguments")),
                })
        else:
            text = _flatten_content(_get(first, "text"))
    return text, tin, tout, tool_calls, str(model) if model else None


def _extract_openai_responses(resp: Any) -> tuple[str, int | None, int | None, list[dict[str, Any]], str | None]:
    model = _get(resp, "model")
    usage = _get(resp, "usage")
    tin = _extract_int(usage, "input_tokens", "prompt_tokens")
    tout = _extract_int(usage, "output_tokens", "completion_tokens")
    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    output = _get(resp, "output") or []
    for item in output:
        itype = _get(item, "type")
        if itype == "message":
            t = _flatten_content(_get(item, "content"))
            if t:
                texts.append(t)
        elif itype == "function_call":
            tc_entry: dict[str, Any] = {
                "tool": str(_get(item, "name", default="tool")),
                "args": _parse_args(_get(item, "arguments")),
            }
            cid = _get(item, "call_id", "id")
            if cid is not None:
                tc_entry["call_id"] = str(cid)
            tool_calls.append(tc_entry)
    text = "\n".join(texts) if texts else str(_get(resp, "output_text", default="") or "")
    return text, tin, tout, tool_calls, str(model) if model else None


def wrap_openai(client: Any, recorder: Recorder) -> Any:
    """Wrap a duck-typed OpenAI client to record ``chat.completions.create`` and ``responses.create``.

    Returns a transparent proxy preserving all other attributes, original return objects,
    and raised exceptions.
    """
    overrides: dict[str, Any] = {}

    chat = getattr(client, "chat", None)
    completions = getattr(chat, "completions", None) if chat is not None else None
    if completions is not None and callable(getattr(completions, "create", None)):
        orig_chat_create = completions.create

        @functools.wraps(orig_chat_create)
        def wrapped_chat_create(*args: Any, **kwargs: Any) -> Any:
            req_model = str(kwargs.get("model") or "openai")
            prompt = _normalize_messages(kwargs.get("messages") if "messages" in kwargs else kwargs.get("prompt"))
            sid = recorder.ids("span")
            parent = recorder.current_span
            recorder._stack().append(sid)
            t0 = recorder._timer()
            try:
                resp = orig_chat_create(*args, **kwargs)
            except BaseException as exc:
                recorder._stack().pop()
                _record_error(
                    recorder,
                    exc,
                    context={"provider": "openai", "api": "chat.completions", "model": req_model},
                    span_id=sid,
                    parent_id=parent,
                )
                raise
            latency = max(0.0, round((recorder._timer() - t0) * 1000.0, 3))
            recorder._stack().pop()
            text, tin, tout, tool_calls, resp_model = _extract_openai_chat(resp)
            data: dict[str, Any] = {
                "model": resp_model or req_model,
                "prompt": prompt,
                "response": text,
                "tokens_in": tin if tin is not None else estimate_tokens(prompt),
                "tokens_out": tout if tout is not None else estimate_tokens(text),
                "latency_ms": latency,
                "call_site": "openai.chat.completions",
            }
            if "temperature" in kwargs and kwargs["temperature"] is not None:
                data["temperature"] = kwargs["temperature"]
            if tool_calls:
                data["tool_calls"] = tool_calls
            recorder.emit("llm_call", data, span_id=sid, parent_id=parent)
            return resp

        comp_proxy = _ClientProxy(completions, {"create": wrapped_chat_create})
        overrides["chat"] = _ClientProxy(chat, {"completions": comp_proxy})

    responses = getattr(client, "responses", None)
    if responses is not None and callable(getattr(responses, "create", None)):
        orig_resp_create = responses.create

        @functools.wraps(orig_resp_create)
        def wrapped_responses_create(*args: Any, **kwargs: Any) -> Any:
            req_model = str(kwargs.get("model") or "openai")
            prompt = _normalize_messages(kwargs.get("input"), system=kwargs.get("instructions"))
            sid = recorder.ids("span")
            parent = recorder.current_span
            recorder._stack().append(sid)
            t0 = recorder._timer()
            try:
                resp = orig_resp_create(*args, **kwargs)
            except BaseException as exc:
                recorder._stack().pop()
                _record_error(
                    recorder,
                    exc,
                    context={"provider": "openai", "api": "responses", "model": req_model},
                    span_id=sid,
                    parent_id=parent,
                )
                raise
            latency = max(0.0, round((recorder._timer() - t0) * 1000.0, 3))
            recorder._stack().pop()
            text, tin, tout, tool_calls, resp_model = _extract_openai_responses(resp)
            data: dict[str, Any] = {
                "model": resp_model or req_model,
                "prompt": prompt,
                "response": text,
                "tokens_in": tin if tin is not None else estimate_tokens(prompt),
                "tokens_out": tout if tout is not None else estimate_tokens(text),
                "latency_ms": latency,
                "call_site": "openai.responses",
            }
            if "temperature" in kwargs and kwargs["temperature"] is not None:
                data["temperature"] = kwargs["temperature"]
            if tool_calls:
                data["tool_calls"] = tool_calls
            recorder.emit("llm_call", data, span_id=sid, parent_id=parent)
            return resp

        overrides["responses"] = _ClientProxy(responses, {"create": wrapped_responses_create})

    return _ClientProxy(client, overrides)


# --------------------------------------------------------------------------- Anthropic


def _extract_anthropic(resp: Any) -> tuple[str, list[str], int | None, int | None, list[dict[str, Any]], str | None]:
    model = _get(resp, "model")
    usage = _get(resp, "usage")
    tin = _extract_int(usage, "input_tokens")
    tout = _extract_int(usage, "output_tokens")
    content = _get(resp, "content") or []
    texts: list[str] = []
    thoughts: list[str] = []
    tool_uses: list[dict[str, Any]] = []
    if isinstance(content, str):
        texts.append(content)
    else:
        for blk in content:
            btype = _get(blk, "type")
            if btype == "text":
                t = _get(blk, "text")
                if isinstance(t, str):
                    texts.append(t)
            elif btype == "thinking":
                th = _get(blk, "thinking", "text")
                if isinstance(th, str) and th:
                    thoughts.append(th)
            elif btype == "tool_use":
                entry: dict[str, Any] = {
                    "tool": str(_get(blk, "name", default="tool")),
                    "args": _parse_args(_get(blk, "input")),
                }
                cid = _get(blk, "id")
                if cid is not None:
                    entry["call_id"] = str(cid)
                tool_uses.append(entry)
    return "\n".join(texts), thoughts, tin, tout, tool_uses, str(model) if model else None


def wrap_anthropic(client: Any, recorder: Recorder) -> Any:
    """Wrap a duck-typed Anthropic client to record ``messages.create`` calls."""
    overrides: dict[str, Any] = {}
    messages_api = getattr(client, "messages", None)
    if messages_api is not None and callable(getattr(messages_api, "create", None)):
        orig_create = messages_api.create

        @functools.wraps(orig_create)
        def wrapped_create(*args: Any, **kwargs: Any) -> Any:
            req_model = str(kwargs.get("model") or "anthropic")
            prompt = _normalize_messages(kwargs.get("messages"), system=kwargs.get("system"))
            sid = recorder.ids("span")
            parent = recorder.current_span
            recorder._stack().append(sid)
            t0 = recorder._timer()
            try:
                resp = orig_create(*args, **kwargs)
            except BaseException as exc:
                recorder._stack().pop()
                _record_error(
                    recorder,
                    exc,
                    context={"provider": "anthropic", "api": "messages", "model": req_model},
                    span_id=sid,
                    parent_id=parent,
                )
                raise
            latency = max(0.0, round((recorder._timer() - t0) * 1000.0, 3))
            recorder._stack().pop()
            text, thoughts, tin, tout, tool_uses, resp_model = _extract_anthropic(resp)
            for th in thoughts:
                recorder.emit("decision", {"thought": th}, parent_id=parent)
            data: dict[str, Any] = {
                "model": resp_model or req_model,
                "prompt": prompt,
                "response": text,
                "tokens_in": tin if tin is not None else estimate_tokens(prompt),
                "tokens_out": tout if tout is not None else estimate_tokens(text),
                "latency_ms": latency,
                "call_site": "anthropic.messages",
            }
            if "temperature" in kwargs and kwargs["temperature"] is not None:
                data["temperature"] = kwargs["temperature"]
            if tool_uses:
                data["tool_calls"] = tool_uses
            recorder.emit("llm_call", data, span_id=sid, parent_id=parent)
            return resp

        overrides["messages"] = _ClientProxy(messages_api, {"create": wrapped_create})

    return _ClientProxy(client, overrides)


# --------------------------------------------------------------------------- Gemini


def _extract_gemini(resp: Any) -> tuple[str, int | None, int | None, list[dict[str, Any]], str | None]:
    model = _get(resp, "model_version", "modelVersion", "model")
    usage = _get(resp, "usage_metadata", "usageMetadata")
    tin = _extract_int(usage, "prompt_token_count", "promptTokenCount", "input_tokens")
    tout = _extract_int(usage, "candidates_token_count", "candidatesTokenCount", "output_tokens")

    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    candidates = _get(resp, "candidates") or []
    if candidates:
        content = _get(candidates[0], "content")
        parts = _get(content, "parts") or []
        for p in parts:
            t = _get(p, "text")
            if isinstance(t, str):
                texts.append(t)
            fc = _get(p, "function_call", "functionCall")
            if fc is not None:
                entry: dict[str, Any] = {
                    "tool": str(_get(fc, "name", default="tool")),
                    "args": _parse_args(_get(fc, "args")),
                }
                cid = _get(fc, "id")
                if cid is not None:
                    entry["call_id"] = str(cid)
                tool_calls.append(entry)
    if not tool_calls:
        fcs = _get(resp, "function_calls") or []
        for fc in fcs:
            entry = {
                "tool": str(_get(fc, "name", default="tool")),
                "args": _parse_args(_get(fc, "args")),
            }
            cid = _get(fc, "id")
            if cid is not None:
                entry["call_id"] = str(cid)
            tool_calls.append(entry)

    text = "\n".join(texts)
    if not text:
        try:
            direct = getattr(resp, "text", None)
            if isinstance(direct, str):
                text = direct
        except Exception:
            # google-genai raises ValueError on .text when only function calls are returned
            pass
    return text, tin, tout, tool_calls, str(model) if model else None


def wrap_gemini(client: Any, recorder: Recorder) -> Any:
    """Wrap a duck-typed Gemini client (``client.models.generate_content`` or ``client.generate_content``)."""
    overrides: dict[str, Any] = {}

    def make_gen_wrapper(orig_fn: Callable[..., Any], *, default_model: str, has_model_kw: bool) -> Callable[..., Any]:
        @functools.wraps(orig_fn)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            req_model = str(kwargs.get("model") or default_model)
            contents = kwargs.get("contents")
            if contents is None and args:
                contents = args[1] if (has_model_kw and len(args) > 1 and "model" not in kwargs) else args[0]
            if has_model_kw and "model" not in kwargs and args and len(args) > 1 and isinstance(args[0], str):
                req_model = args[0]
            config = kwargs.get("config") or kwargs.get("generation_config")
            system = _get(config, "system_instruction", "systemInstruction")
            prompt = _normalize_messages(contents, system=system)
            sid = recorder.ids("span")
            parent = recorder.current_span
            recorder._stack().append(sid)
            t0 = recorder._timer()
            try:
                resp = orig_fn(*args, **kwargs)
            except BaseException as exc:
                recorder._stack().pop()
                _record_error(
                    recorder,
                    exc,
                    context={"provider": "gemini", "api": "generate_content", "model": req_model},
                    span_id=sid,
                    parent_id=parent,
                )
                raise
            latency = max(0.0, round((recorder._timer() - t0) * 1000.0, 3))
            recorder._stack().pop()
            text, tin, tout, tool_calls, resp_model = _extract_gemini(resp)
            data: dict[str, Any] = {
                "model": resp_model or req_model,
                "prompt": prompt,
                "response": text,
                "tokens_in": tin if tin is not None else estimate_tokens(prompt),
                "tokens_out": tout if tout is not None else estimate_tokens(text),
                "latency_ms": latency,
                "call_site": "gemini.generate_content",
            }
            temp = _get(config, "temperature")
            if temp is not None:
                data["temperature"] = temp
            if tool_calls:
                data["tool_calls"] = tool_calls
            recorder.emit("llm_call", data, span_id=sid, parent_id=parent)
            return resp

        return wrapped

    models_api = getattr(client, "models", None)
    if models_api is not None and callable(getattr(models_api, "generate_content", None)):
        overrides["models"] = _ClientProxy(
            models_api,
            {"generate_content": make_gen_wrapper(models_api.generate_content, default_model="gemini", has_model_kw=True)},
        )

    if callable(getattr(client, "generate_content", None)):
        model_name = str(getattr(client, "model_name", None) or "gemini")
        overrides["generate_content"] = make_gen_wrapper(
            client.generate_content, default_model=model_name, has_model_kw=False
        )

    return _ClientProxy(client, overrides)


# --------------------------------------------------------------------------- Tool decorator


def trace_tool(recorder: Recorder, name: str | None = None) -> Callable[[F], F]:
    """Decorator wrapping a sync Python tool function to record ``tool_call`` + ``tool_result``.

    Transparently returns the tool's return value or re-raises its exception.

    Example::

        @trace_tool(rec)
        def fetch(url: str) -> str: ...

        @trace_tool(rec, name="search_docs")
        def search(query: str) -> list[str]: ...
    """
    return recorder.tool(name=name)
