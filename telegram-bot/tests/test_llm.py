from __future__ import annotations

import json

import httpx
import pytest

from llm import LLMAuthError, LLMClient, LLMError

KEY = "test-api-key-not-real"


def make_llm(handler, **overrides):
    sleeps: list[float] = []
    params = dict(
        api_key=KEY,
        base_url="https://llm.example.test/v1",
        model="test-model",
        client=httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0),
        sleep=sleeps.append,
        max_attempts=3,
    )
    params.update(overrides)
    return LLMClient(**params), sleeps


def test_chat_success_payload_and_content():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "test-model",
                "choices": [{"message": {"content": "  resposta  "}}],
                "usage": {"total_tokens": 3},
            },
        )

    llm, sleeps = make_llm(handler)
    result = llm.chat([{"role": "user", "content": "oi"}])
    assert result.text == "resposta"
    assert result.model == "test-model"
    assert seen["url"] == "https://llm.example.test/v1/chat/completions"
    assert seen["payload"]["model"] == "test-model"
    assert seen["payload"]["stream"] is False
    assert seen["payload"]["messages"] == [{"role": "user", "content": "oi"}]
    assert seen["headers"]["authorization"] == f"Bearer {KEY}"
    assert sleeps == []


def test_full_endpoint_is_not_duplicated():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    llm, _ = make_llm(handler, base_url="https://llm.example.test/v1/chat/completions")
    llm.chat([{"role": "user", "content": "oi"}])
    assert seen["url"] == "https://llm.example.test/v1/chat/completions"


def test_401_is_permanent_and_safe():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"error": {"message": KEY}})

    llm, sleeps = make_llm(handler)
    with pytest.raises(LLMAuthError) as info:
        llm.chat([{"role": "user", "content": "oi"}])
    assert info.value.kind == "auth"
    assert len(calls) == 1
    assert sleeps == []
    assert KEY not in str(info.value)
    assert KEY not in repr(llm)


def test_429_retries_with_retry_after():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "2"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    llm, sleeps = make_llm(handler)
    assert llm.chat([{"role": "user", "content": "oi"}]).text == "ok"
    assert len(calls) == 2
    assert sleeps == [2.0]


def test_5xx_exhausts_attempts():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503, json={"error": "unavailable"})

    llm, sleeps = make_llm(handler, max_attempts=3)
    with pytest.raises(LLMError) as info:
        llm.chat([{"role": "user", "content": "oi"}])
    assert info.value.kind == "server"
    assert len(calls) == 3
    assert len(sleeps) == 2


def test_timeout_is_safe():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("raw-secret-url", request=request)

    llm, sleeps = make_llm(handler, max_attempts=2)
    with pytest.raises(LLMError) as info:
        llm.chat([{"role": "user", "content": "oi"}])
    assert info.value.kind == "timeout"
    assert "raw-secret-url" not in str(info.value)
    assert len(sleeps) == 1


def test_400_is_client_error_without_retry():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(400, json={"error": "bad model"})

    llm, _ = make_llm(handler)
    with pytest.raises(LLMError) as info:
        llm.chat([{"role": "user", "content": "oi"}])
    assert info.value.kind == "client"
    assert info.value.status_code == 400
    assert len(calls) == 1


def test_empty_or_malformed_response():
    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})

    llm, _ = make_llm(empty)
    with pytest.raises(LLMError) as info:
        llm.chat([{"role": "user", "content": "oi"}])
    assert info.value.kind == "empty"

    def malformed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    llm2, _ = make_llm(malformed)
    with pytest.raises(LLMError) as info2:
        llm2.chat([{"role": "user", "content": "oi"}])
    assert info2.value.kind == "invalid_response"


def test_content_parts_are_joined():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": [{"type": "text", "text": "a"}, {"text": "b"}]}}]},
        )

    llm, _ = make_llm(handler)
    assert llm.chat([{"role": "user", "content": "oi"}]).text == "a\nb"


def test_tools_are_sent_and_tool_calls_are_parsed():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "search_jobs",
                                        "arguments": '{"query":"AI"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    llm, _ = make_llm(handler)
    result = llm.chat(
        [{"role": "user", "content": "acha vagas"}],
        tools=[{"type": "function", "function": {"name": "search_jobs"}}],
        tool_choice="auto",
    )

    assert seen["payload"]["tools"][0]["function"]["name"] == "search_jobs"
    assert seen["payload"]["tool_choice"] == "auto"
    assert result.text == ""
    assert result.tool_calls[0]["function"]["name"] == "search_jobs"


def test_missing_key_fails_before_network():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    llm, _ = make_llm(handler, api_key="")
    with pytest.raises(LLMAuthError):
        llm.chat([{"role": "user", "content": "oi"}])
    assert calls == []


def test_empty_messages_rejected():
    llm, _ = make_llm(lambda request: httpx.Response(200, json={}))
    with pytest.raises(LLMError) as info:
        llm.chat([])
    assert info.value.kind == "invalid_request"
