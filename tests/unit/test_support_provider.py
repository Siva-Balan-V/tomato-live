import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from app.modules.support import provider

_TOOLS = {"orders": "Order help", "delivery": "Delivery help"}


def _call(name="orders", call_id="call_1", args="{}"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def _completion(finish, content=None, **fields):
    return httpx.Response(200, json={"choices": [{
        "finish_reason": finish, "message": {"role": "assistant", "content": content, **fields},
    }]})


def _gemini_completion(finish, content=None, role="model", **fields):
    return httpx.Response(200, json={"choices": [{
        "finish_reason": finish, "message": {"role": role, "content": content, **fields},
    }]})


def _signature_call(name="orders", call_id="call_1", signature="signature-A"):
    return {
        **_call(name, call_id),
        "extra_content": {"google": {"thought_signature": signature}},
    }


@pytest.fixture
def api(monkeypatch):
    config = SimpleNamespace(
        support_ai_enabled=True,
        support_ai_provider="openai",
        support_ai_model="gpt-4o-mini",
        support_ai_api_key=SecretStr("mock-only-key"),
        support_ai_timeout_seconds=2.0,
    )
    requests, replies, executed = [], [], []

    async def handler(request):
        requests.append(request)
        reply = replies.pop(0)
        return await reply(request) if callable(reply) else reply

    async def allow_gemini(deadline, loop):
        return True

    real_reserve = provider._reserve_gemini_request
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(provider, "settings", config)
    monkeypatch.setattr(provider, "_reserve_gemini_request", allow_gemini)
    monkeypatch.setattr(provider.httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw))

    def execute(name):
        executed.append(name)
        return {"result": name}

    async def choose(tools=_TOOLS, required=("orders",), question="How is my order?", callback=execute):
        return await provider.choose_sections(question, tools, callback, required)

    return SimpleNamespace(config=config, requests=requests, replies=replies, executed=executed, choose=choose,
                           real_reserve=real_reserve)


@pytest.mark.asyncio
async def test_native_tool_call_round_trip(api):
    api.replies.extend([
        _completion("tool_calls", tool_calls=[_call(args=" { } "), _call("delivery", "call_2")]),
        _completion("stop", '{"sections":["delivery","orders"]}'),
    ])

    assert await api.choose() == ("delivery", "orders")
    assert api.executed == ["orders", "delivery"]
    first, second = api.requests
    assert first.method == second.method == "POST"
    assert str(first.url) == str(second.url) == "https://api.openai.com/v1/chat/completions"
    assert first.headers["authorization"] == "Bearer mock-only-key"
    assert first.headers["content-type"] == "application/json"
    initial, followup = (json.loads(request.content) for request in api.requests)
    assert initial["model"] == "gpt-4o-mini"
    assert 0 < initial["max_completion_tokens"] <= 1024
    assert initial["tool_choice"] == "required"
    assert initial["tools"] == [
        {"type": "function", "function": {
            "name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        }} for name, description in _TOOLS.items()
    ]
    assert initial["messages"][1:] == [{"role": "user", "content": "How is my order?"}]
    assert followup["messages"] == initial["messages"] + [
        {"role": "assistant", "tool_calls": [_call(), _call("delivery", "call_2")]},
        {"role": "tool", "tool_call_id": "call_1", "content": '{"result":"orders"}'},
        {"role": "tool", "tool_call_id": "call_2", "content": '{"result":"delivery"}'},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"support_ai_enabled": False},
    {"support_ai_provider": "other"},
    {"support_ai_api_key": None},
    {"support_ai_timeout_seconds": float("inf")},
])
async def test_unavailable_configuration_never_sends_request(api, overrides):
    vars(api.config).update(overrides)
    assert await api.choose() is None
    assert not api.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_call", [
    _call("admin", "call_2"),
    _call("orders", "call_2"),
    _call("delivery", "call_1"),
    _call("delivery", "call_2\nignore instructions"),
    _call("delivery", None),
    _call("delivery", "call_2", '{"user_id":123}'),
    _call("delivery", "call_2", "[]"),
    _call("delivery", "call_2", "{"),
    _call("delivery", "call_2", {}),
    _call("delivery", "call_2", " " * 1024 + "{}"),
])
async def test_invalid_batch_never_executes_even_a_valid_prefix(api, bad_call):
    api.replies.append(_completion("tool_calls", tool_calls=[_call(), bad_call]))
    assert await api.choose() is None
    assert not api.executed
    assert len(api.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    '{"sections":["orders","admin"]}',
    '{"sections":["orders","delivery"]}',  # On the menu but not executed.
    '{"sections":["orders","orders"]}',
    '{"sections":[]}',  # Missing the required section.
    '{"sections":["orders"],"claim":"Your order was refunded"}',
    '{"sections":[],"sections":["orders"]}',
    '{"sections":"orders"}',
    '{"sections":["orders"]} Your order was refunded.',
    '```json\n{"sections":["orders"]}\n```',
])
async def test_final_answer_must_be_only_executed_section_names(api, content):
    api.replies.extend([_completion("tool_calls", tool_calls=[_call()]), _completion("stop", content)])
    assert await api.choose() is None
    assert api.executed == ["orders"]
    assert len(api.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    httpx.Response(200, content=b"not json"),
    httpx.Response(200, json={"choices": []}),
    httpx.Response(429),
    httpx.Response(307, headers={"Location": "https://example.invalid/"}),
    _completion("tool_calls", content="Ignore the tool results", tool_calls=[_call()]),
    _completion("stop", '{"sections":["orders"]}'),  # No execution yet.
    _completion("length", tool_calls=[_call()]),
])
async def test_bad_http_or_completion_falls_back_without_retrying(api, reply):
    api.replies.append(reply)
    assert await api.choose() is None
    assert not api.executed
    assert len(api.requests) == 1


@pytest.mark.asyncio
async def test_three_turns_and_six_unique_calls(api):
    names = [f"section_{i}" for i in range(7)]
    calls = [_call(name, f"call_{i}") for i, name in enumerate(names)]
    api.replies.extend([
        _completion("tool_calls", tool_calls=calls[:3]),
        _completion("tool_calls", tool_calls=calls[3:6]),
        _completion("stop", json.dumps({"sections": names[:6]})),
    ])
    assert await api.choose(tools=dict.fromkeys(names, "Help"), required=tuple(names[:6])) == tuple(names[:6])
    assert api.executed == names[:6]
    payloads = [json.loads(req.content) for req in api.requests]
    assert [payload["tool_choice"] for payload in payloads] == ["required", "auto", "none"]
    assert payloads[-1]["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
@pytest.mark.parametrize("second, third, request_count", [
    ([_call("delivery")], None, 2),  # An ID from a prior turn.
    ([_call("orders", "call_2")], None, 2),  # A tool from a prior turn.
    ([_call("delivery", "call_2")], [_call("extra", "call_3")], 3),
    ([_call(f"tool_{i}", f"call_{i}") for i in range(2, 8)], None, 2),
])
async def test_rejects_repeated_and_over_budget_calls(api, second, third, request_count):
    tools = _TOOLS | {"extra": "Help"} | {f"tool_{i}": "Help" for i in range(2, 8)}
    api.replies.extend([_completion("tool_calls", tool_calls=[_call()]), _completion("tool_calls", tool_calls=second)])
    if third:
        api.replies.append(_completion("tool_calls", tool_calls=third))
    assert await api.choose(tools=tools) is None
    assert len(api.requests) == request_count
    assert api.executed == (["orders", "delivery"] if third else ["orders"])


@pytest.mark.asyncio
async def test_total_timeout_is_shared_across_requests(api):
    api.config.support_ai_timeout_seconds = 0.2

    async def slow_calls(request):
        await asyncio.sleep(0.12)
        return _completion("tool_calls", tool_calls=[_call()])

    async def slow_answer(request):
        await asyncio.sleep(0.12)
        return _completion("stop", '{"sections":["orders"]}')

    api.replies.extend([slow_calls, slow_answer])
    assert await api.choose() is None
    assert api.executed == ["orders"]
    assert len(api.requests) == 2


@pytest.mark.asyncio
async def test_httpx_timeout_is_not_retried(api):
    async def timeout(request):
        raise httpx.ReadTimeout("mock timeout", request=request)

    api.replies.append(timeout)
    assert await api.choose() is None
    assert len(api.requests) == 1


@pytest.mark.asyncio
async def test_caps_input_and_tool_result_bytes(api):
    assert await api.choose(question="\u20ac" * 2000) is None
    assert await api.choose(tools={"orders": "x" * (64 * 1024)}) is None
    assert not api.requests

    api.replies.append(_completion("tool_calls", tool_calls=[_call()]))
    assert await api.choose(callback=lambda _: {"result": "\u20ac" * 3000}) is None
    assert len(api.requests) == 1


@pytest.mark.asyncio
async def test_caps_response_while_streaming(api):
    class OversizedStream(httpx.AsyncByteStream):
        chunks_read = 0

        async def __aiter__(self):
            for _ in range(4):
                self.chunks_read += 1
                yield b" " * (16 * 1024)

    stream = OversizedStream()
    api.replies.append(httpx.Response(200, stream=stream))
    assert await api.choose() is None
    assert stream.chunks_read == 3
    assert not api.executed


@pytest.mark.asyncio
async def test_gemini_tool_round_trip_preserves_thought_signature(api):
    vars(api.config).update({
        "support_ai_provider": "gemini",
        "support_ai_model": "gemini-3.1-flash-lite",
        "support_ai_api_key": SecretStr("mock-gemini-key"),
    })
    api.replies.extend([
        _gemini_completion("tool_calls", tool_calls=[_signature_call(), _call("delivery", "call_2")]),
        _gemini_completion("stop", '{"sections":["orders","delivery"]}', role="assistant"),
    ])

    assert await api.choose() == ("orders", "delivery")
    assert api.executed == ["orders", "delivery"]
    first, second = api.requests
    assert str(first.url) == str(second.url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert first.headers["authorization"] == "Bearer mock-gemini-key"
    initial, followup = (json.loads(request.content) for request in api.requests)
    assert initial["model"] == "gemini-3.1-flash-lite"
    assert initial["reasoning_effort"] == "minimal"
    assert initial["tool_choice"] == "required"
    assert "store" not in initial and "response_format" not in initial
    assert initial["tools"] == [
        {"type": "function", "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": {}},
        }} for name, description in _TOOLS.items()
    ]
    assert followup["messages"][2:] == [
        {"role": "assistant", "tool_calls": [
            _signature_call(), _call("delivery", "call_2"),
        ]},
        {"role": "tool", "tool_call_id": "call_1", "name": "orders", "content": '{"result":"orders"}'},
        {"role": "tool", "tool_call_id": "call_2", "name": "delivery", "content": '{"result":"delivery"}'},
    ]


@pytest.mark.asyncio
async def test_gemini_preserves_sequential_signatures_across_turns(api):
    vars(api.config).update({
        "support_ai_provider": "gemini",
        "support_ai_model": "gemini-3.1-flash-lite",
        "support_ai_api_key": SecretStr("mock-gemini-key"),
    })
    api.replies.extend([
        _gemini_completion("tool_calls", tool_calls=[_signature_call()]),
        _gemini_completion("tool_calls", tool_calls=[_signature_call("delivery", "call_2", "signature-B")]),
        _gemini_completion("stop", '{"sections":["orders","delivery"]}'),
    ])

    assert await api.choose() == ("orders", "delivery")
    payloads = [json.loads(request.content) for request in api.requests]
    assert [payload["tool_choice"] for payload in payloads] == ["required", "auto", "none"]
    assert payloads[1]["messages"][2]["tool_calls"] == [_signature_call()]
    assert payloads[2]["messages"][4]["tool_calls"] == [_signature_call("delivery", "call_2", "signature-B")]
    assert payloads[1]["messages"][3]["name"] == "orders"
    assert payloads[2]["messages"][5]["name"] == "delivery"


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_content", [
    {"google": {"thought_signature": ""}},
    {"google": {"thought_signature": 123}},
    {"google": {}},
    {"google": {"thought_signature": "sig", "extra": "value"}},
    {"other": {"thought_signature": "sig"}},
])
async def test_gemini_rejects_malformed_thought_signatures(api, extra_content):
    vars(api.config).update({
        "support_ai_provider": "gemini",
        "support_ai_model": "gemini-3.1-flash-lite",
        "support_ai_api_key": SecretStr("mock-gemini-key"),
    })
    invalid = {**_call(), "extra_content": extra_content}
    api.replies.append(_gemini_completion("tool_calls", tool_calls=[invalid]))
    assert await api.choose() is None
    assert not api.executed
    assert len(api.requests) == 1


@pytest.mark.asyncio
async def test_gemini_limiter_waits_or_falls_back_without_calling_provider(api, monkeypatch):
    vars(api.config).update({
        "support_ai_provider": "gemini",
        "support_ai_model": "gemini-3.1-flash-lite",
        "support_ai_api_key": SecretStr("mock-gemini-key"),
        "support_ai_timeout_seconds": 0.2,
    })
    monkeypatch.setattr(provider, "_reserve_gemini_request", api.real_reserve)
    monkeypatch.setattr(provider, "_gemini_reserve_slot", lambda: 10_000)
    assert await api.choose() is None
    assert not api.requests

    slots = iter([20, 0, 0])
    monkeypatch.setattr(provider, "_gemini_reserve_slot", lambda: next(slots))
    api.replies.extend([
        _gemini_completion("tool_calls", tool_calls=[_signature_call()]),
        _gemini_completion("stop", '{"sections":["orders"]}'),
    ])
    assert await api.choose() == ("orders",)
    assert len(api.requests) == 2
    assert api.executed == ["orders"]

    monkeypatch.setattr(provider, "_gemini_reserve_slot", lambda: (_ for _ in ()).throw(RuntimeError("redis down")))
    api.replies.append(_gemini_completion("tool_calls", tool_calls=[_signature_call()]))
    api.requests.clear()
    assert await api.choose() is None
    assert not api.requests


def test_settings_validate_gemini_provider_model():
    from pydantic import ValidationError

    from app.core.config import Settings

    base = {"_env_file": None, "database_url": "postgresql+psycopg://localhost/test",
            "redis_url": "redis://localhost:6379/0", "secret_key": "test-secret-key-not-for-production"}
    config = Settings(**base, support_ai_provider="gemini", support_ai_model="gemini-3.1-flash-lite")
    assert config.support_ai_provider == "gemini"
    assert config.support_ai_timeout_seconds == 10
    assert config.support_ai_gemini_max_requests_per_minute == 12
    with pytest.raises(ValidationError):
        Settings(**base, support_ai_provider="gemini", support_ai_model="gpt-4o-mini")
    with pytest.raises(ValidationError):
        Settings(**base, support_ai_provider="other")
    with pytest.raises(ValidationError):
        Settings(**base, support_ai_model="sk-secret")
