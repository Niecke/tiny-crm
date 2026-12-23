"""The HTTP client of AI research (#322), against a mock transport."""

import gzip
import json
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx2
import pytest

from app.config import settings
from app.research_client import (
    MAX_RESPONSE_BYTES,
    TAVILY_URL,
    HttpResearchClient,
    ResearchError,
)

SCHEMA = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
MESSAGES = [{"role": "user", "content": "a prompt about Ada"}]


@pytest.fixture(autouse=True)
def no_name_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "research_allow_private_hosts", True)


Handler = Callable[[httpx2.Request], httpx2.Response]


def client(handler: Handler, api_key: str | None = "sk-secret") -> HttpResearchClient:
    return HttpResearchClient(
        "https://llm.example.com/v1/",
        "test-model",
        api_key,
        "tvly-secret",
        transport=httpx2.MockTransport(handler),
    )


def answering(message: dict[str, Any]) -> Handler:
    return lambda request: httpx2.Response(200, json={"choices": [{"message": message}]})


async def test_the_request_asks_for_a_strict_schema() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"choices": [{"message": {"content": '{"a": 1}'}}]})

    assert await client(handler).complete_json(MESSAGES, SCHEMA) == {"a": 1}

    (request,) = seen
    assert str(request.url) == "https://llm.example.com/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-secret"
    # No temperature and no token limit: providers disagree on both.
    assert json.loads(request.content) == {
        "model": "test-model",
        "messages": MESSAGES,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": SCHEMA},
        },
    }


async def test_no_key_means_no_authorization_header() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert "Authorization" not in request.headers
        return httpx2.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    assert await client(handler, api_key=None).complete_json(MESSAGES, SCHEMA) == {}


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (401, "refused the API key"),
        (403, "refused the API key"),
        (404, "no such model or URL"),
        (429, "rate limit"),
        (500, "HTTP 500"),
        (302, "HTTP 302"),
    ],
)
async def test_an_error_status_is_named_without_the_body(
    status: int, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status,
            text="sk-secret a prompt about Ada",
            headers={"Location": "https://elsewhere.example.com/"},
        )

    with caplog.at_level(logging.DEBUG), pytest.raises(ResearchError, match=text) as error:
        await client(handler).complete_json(MESSAGES, SCHEMA)

    for leaked in ("sk-secret", "Ada"):
        assert leaked not in str(error.value)
        assert leaked not in caplog.text


@pytest.mark.parametrize(
    ("raised", "text"),
    [
        (httpx2.ConnectError("sk-secret"), "could not be reached"),
        (httpx2.ReadTimeout("sk-secret"), "did not answer in time"),
    ],
)
async def test_a_network_failure_is_named(
    raised: httpx2.HTTPError, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise raised

    with pytest.raises(ResearchError, match=text):
        await client(handler).complete_json(MESSAGES, SCHEMA)
    assert "sk-secret" not in caplog.text


async def test_a_refusal_is_named() -> None:
    handler = answering({"refusal": "I will not", "content": None})

    with pytest.raises(ResearchError, match="refused to answer"):
        await client(handler).complete_json(MESSAGES, SCHEMA)


@pytest.mark.parametrize(
    "body",
    [
        "<html>",
        "[]",
        "{}",
        '{"choices": []}',
        '{"choices": [{"message": "text"}]}',
        '{"choices": [{"message": {"content": null}}]}',
        '{"choices": [{"message": {"content": "not json"}}]}',
        '{"choices": [{"message": {"content": "[1]"}}]}',
    ],
)
async def test_an_unusable_answer_is_named(body: str) -> None:
    with pytest.raises(ResearchError, match="unusable answer"):
        await client(lambda r: httpx2.Response(200, text=body)).complete_json(MESSAGES, SCHEMA)


async def test_an_answer_over_the_limit_is_cut_off() -> None:
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        while True:
            sent += 1
            yield b" " * (1024 * 1024)

    with pytest.raises(ResearchError, match="too large"):
        await client(lambda r: httpx2.Response(200, content=endless())).complete_json(
            MESSAGES, SCHEMA
        )
    assert sent == MAX_RESPONSE_BYTES // (1024 * 1024) + 1


async def test_a_compressed_answer_is_not_unpacked() -> None:
    async def body() -> AsyncIterator[bytes]:
        yield gzip.compress(b"{}")

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx2.Response(200, content=body(), headers={"Content-Encoding": "gzip"})

    with pytest.raises(ResearchError, match="unusable answer"):
        await client(handler).complete_json(MESSAGES, SCHEMA)


async def test_search_asks_tavily() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == TAVILY_URL
        assert request.headers["Authorization"] == "Bearer tvly-secret"
        assert json.loads(request.content) == {
            "query": "ACME imprint",
            "search_depth": "basic",
            "max_results": 5,
        }
        results = [{"url": "https://a.example", "title": "A", "content": "c"}, {"title": "no url"}]
        return httpx2.Response(200, json={"results": results})

    (result,) = await client(handler).search("ACME imprint")

    assert (result.url, result.title, result.content) == ("https://a.example", "A", "c")


async def test_a_search_without_results_list_is_unusable() -> None:
    with pytest.raises(ResearchError, match="unusable"):
        await client(lambda r: httpx2.Response(200, json={})).search("x")
