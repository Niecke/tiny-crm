"""The AI provider's client (#549), against a mock transport."""

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from app.ai_usage import AiCall
from app.inference_client import (
    MAX_RESPONSE_BYTES,
    MAX_TOKENS,
    HttpInferenceClient,
    ProviderError,
    UnusableAnswer,
    Usage,
)

KEY = "sk-secret-mail-ai"
MESSAGES = [{"role": "user", "content": "Secret mail text " * 30}]
ESTIMATE = Usage(len(MESSAGES[0]["content"]) // 3, MAX_TOKENS)
Handler = Callable[[httpx2.Request], httpx2.Response]


def completion(content: Any = '{"actions": []}', finish: str = "stop", **extra: Any) -> Any:
    return {
        "choices": [{"finish_reason": finish, "message": {"content": content}}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
        **extra,
    }


def client(handler: Handler, effort: str | None = "low", **kwargs: Any) -> HttpInferenceClient:
    return HttpInferenceClient(
        "https://ai.example/v1/",
        "the-model",
        KEY,
        effort,
        transport=httpx2.MockTransport(handler),
        **kwargs,
    )


async def test_the_request_and_the_answer() -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json=completion())

    answer = await client(handler).complete_json(MESSAGES, {"type": "object"}, AiCall("m"))

    assert answer.data == {"actions": []}
    assert answer.usage == Usage(120, 30)
    [request] = sent
    assert str(request.url) == "https://ai.example/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body == {
        "model": "the-model",
        "messages": MESSAGES,
        "max_tokens": 4000,
        "reasoning_effort": "low",
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": {"type": "object"}},
        },
    }


async def test_nothing_is_sent_over_plain_http() -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json=completion())

    plain = HttpInferenceClient(
        "http://ai.example/v1", "the-model", KEY, transport=httpx2.MockTransport(handler)
    )

    with pytest.raises(ProviderError, match="https"):
        await plain.complete_json(MESSAGES, {}, AiCall("m"))
    assert not sent


@pytest.mark.parametrize("effort", ["", None])
async def test_an_empty_effort_is_left_out(effort: str | None) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert "reasoning_effort" not in json.loads(request.content)
        return httpx2.Response(200, json=completion())

    await client(handler, effort).complete_json(MESSAGES, {}, AiCall("m"))


@pytest.mark.parametrize("status", [301, 400, 401, 403, 404, 429, 500, 503])
async def test_every_other_status_is_a_provider_error(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        # Hetzner's errors are not always JSON, and may quote the request.
        return httpx2.Response(status, text=f"plain text {KEY} Secret mail text")

    with caplog.at_level(logging.DEBUG), pytest.raises(ProviderError) as raised:
        await client(handler).complete_json(MESSAGES, {}, AiCall("m"))

    assert str(raised.value) == f"The AI provider answered HTTP {status}"
    assert raised.value.retry_after is None
    assert KEY not in caplog.text and "Secret mail" not in caplog.text


@pytest.mark.parametrize(
    ("header", "seconds"),
    [("120", 120.0), ("9999999", 86400.0), ("Wed, 21 Oct 2026 07:28:00 GMT", None), ("-1", None)],
)
async def test_retry_after(header: str, seconds: float | None) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(429, headers={"Retry-After": header})

    with pytest.raises(ProviderError) as raised:
        await client(handler).complete_json(MESSAGES, {}, AiCall("m"))

    assert raised.value.retry_after == seconds


@pytest.mark.parametrize(
    "error", [httpx2.ConnectError(f"no {KEY}"), httpx2.ReadTimeout(f"slow {KEY}")]
)
async def test_a_connection_that_fails(error: Exception) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error

    with pytest.raises(ProviderError) as raised:
        await client(handler).complete_json(MESSAGES, {}, AiCall("m"))

    assert KEY not in str(raised.value)


async def test_the_whole_exchange_is_bounded() -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(5)
        return httpx2.Response(200, json=completion())

    slow = HttpInferenceClient(
        "https://ai.example/v1",
        "m",
        KEY,
        timeout=0.05,
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(ProviderError, match="in time"):
        await slow.complete_json(MESSAGES, {}, AiCall("m"))


@pytest.mark.parametrize(
    "payload",
    [
        completion(finish="length"),
        completion(content=""),
        completion(content=None),
        completion(content="not json Secret"),
        completion(content="[1]"),
    ],
)
async def test_an_unusable_answer_carries_what_it_cost(payload: Any) -> None:
    with pytest.raises(UnusableAnswer) as raised:
        await client(lambda _: httpx2.Response(200, json=payload)).complete_json(
            MESSAGES, {}, AiCall("m")
        )

    assert raised.value.usage == Usage(120, 30)
    assert "Secret" not in str(raised.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, text="<html>"),
        httpx2.Response(200, content=b" " * (MAX_RESPONSE_BYTES + 1)),
    ],
)
async def test_an_answer_that_cannot_be_read_is_counted_in_full(
    response: httpx2.Response,
) -> None:
    with pytest.raises(UnusableAnswer) as raised:
        await client(lambda _: response).complete_json(MESSAGES, {}, AiCall("m"))

    assert raised.value.usage == ESTIMATE


async def test_the_cached_and_reasoning_tokens_are_read() -> None:
    usage = {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "prompt_tokens_details": {"cached_tokens": 100},
        "completion_tokens_details": {"reasoning_tokens": 20},
    }

    answer = await client(
        lambda _: httpx2.Response(200, json=completion(usage=usage))
    ).complete_json(MESSAGES, {}, AiCall("m"))

    assert answer.usage == Usage(120, 30, 100, 20)


async def test_missing_usage_is_estimated_on_the_high_side() -> None:
    payload = completion()
    del payload["usage"]

    answer = await client(lambda _: httpx2.Response(200, json=payload)).complete_json(
        MESSAGES, {}, AiCall("m")
    )

    assert answer.usage == ESTIMATE
