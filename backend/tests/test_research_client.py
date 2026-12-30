"""The HTTP client of AI research (#322), against a mock transport."""

import asyncio
import datetime
import gzip
import json
import logging
import socket
import ssl
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.ai_usage import AiCall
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

    assert await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m")) == {"a": 1}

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

    assert await client(handler, api_key=None).complete_json(MESSAGES, SCHEMA, AiCall("m")) == {}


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
        await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m"))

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
        await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m"))
    assert "sk-secret" not in caplog.text


async def test_a_refusal_is_named() -> None:
    handler = answering({"refusal": "I will not", "content": None})

    with pytest.raises(ResearchError, match="refused to answer"):
        await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m"))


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
        await client(lambda r: httpx2.Response(200, text=body)).complete_json(
            MESSAGES, SCHEMA, AiCall("m")
        )


async def test_an_answer_over_the_limit_is_cut_off() -> None:
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        while True:
            sent += 1
            yield b" " * (1024 * 1024)

    with pytest.raises(ResearchError, match="too large"):
        await client(lambda r: httpx2.Response(200, content=endless())).complete_json(
            MESSAGES, SCHEMA, AiCall("m")
        )
    assert sent == MAX_RESPONSE_BYTES // (1024 * 1024) + 1


async def test_a_compressed_answer_is_not_unpacked() -> None:
    async def body() -> AsyncIterator[bytes]:
        yield gzip.compress(b"{}")

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx2.Response(200, content=body(), headers={"Content-Encoding": "gzip"})

    with pytest.raises(ResearchError, match="unusable answer"):
        await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m"))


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


# --- The request goes to the address that was checked (#633) ---

PUBLIC = "93.184.216.34"
OTHER_PUBLIC = "93.184.216.35"


def resolving(monkeypatch: pytest.MonkeyPatch, *answers: list[str]) -> list[str]:
    """Refuse private hosts, and answer the lookups in turn; returns the names asked."""
    monkeypatch.setattr(settings, "research_allow_private_hosts", False)
    asked: list[str] = []

    async def resolve(host: str, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        asked.append(host)
        found = answers[min(len(asked), len(answers)) - 1]
        return [
            (socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 443))
            for a in found
        ]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    return asked


def recording(seen: list[httpx2.Request]) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    return handler


async def test_the_request_goes_to_the_checked_address(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = resolving(monkeypatch, [PUBLIC], ["127.0.0.1"])
    seen: list[httpx2.Request] = []

    await client(recording(seen)).complete_json(MESSAGES, SCHEMA, AiCall("m"))

    (request,) = seen
    assert asked == ["llm.example.com"]
    assert str(request.url) == f"https://{PUBLIC}/v1/chat/completions"
    assert request.headers["Host"] == "llm.example.com"
    assert request.extensions["sni_hostname"] == "llm.example.com"


async def test_a_port_and_an_idn_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    resolving(monkeypatch, [PUBLIC])
    seen: list[httpx2.Request] = []
    research = HttpResearchClient(
        "https://faß.example.com:8443/v1",
        "test-model",
        None,
        transport=httpx2.MockTransport(recording(seen)),
    )

    await research.complete_json(MESSAGES, SCHEMA, AiCall("m"))

    (request,) = seen
    assert str(request.url) == f"https://{PUBLIC}:8443/v1/chat/completions"
    assert request.headers["Host"] == "xn--fa-hia.example.com:8443"
    assert request.extensions["sni_hostname"] == "xn--fa-hia.example.com"


async def test_an_ipv6_address_makes_a_valid_url(monkeypatch: pytest.MonkeyPatch) -> None:
    resolving(monkeypatch, ["2606:2800:220:1:248:1893:25c8:1946"])
    seen: list[httpx2.Request] = []

    await client(recording(seen)).complete_json(MESSAGES, SCHEMA, AiCall("m"))

    (request,) = seen
    assert str(request.url) == ("https://[2606:2800:220:1:248:1893:25c8:1946]/v1/chat/completions")
    assert request.headers["Host"] == "llm.example.com"


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ConnectTimeout])
async def test_the_next_address_is_tried_when_one_cannot_be_reached(
    error: type[httpx2.TransportError], monkeypatch: pytest.MonkeyPatch
) -> None:
    resolving(monkeypatch, [PUBLIC, OTHER_PUBLIC])
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.host == PUBLIC:
            raise error("no connection")
        return httpx2.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    assert await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m")) == {}

    assert [r.url.host for r in seen] == [PUBLIC, OTHER_PUBLIC]
    assert [r.extensions["timeout"]["connect"] for r in seen] == [5, 120]


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (httpx2.ConnectError, "could not be reached"),
        (httpx2.ConnectTimeout, "did not answer in time"),
    ],
)
async def test_no_address_can_be_reached(
    error: type[httpx2.TransportError], text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolving(monkeypatch, [PUBLIC, OTHER_PUBLIC])
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.host)
        raise error("no connection")

    with pytest.raises(ResearchError, match=text):
        await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m"))
    assert seen == [PUBLIC, OTHER_PUBLIC]


@pytest.mark.parametrize("failure", ["read timeout", "HTTP 500"])
async def test_a_request_that_was_sent_is_not_sent_again(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolving(monkeypatch, [PUBLIC, OTHER_PUBLIC])
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if failure == "read timeout":
            raise httpx2.ReadTimeout("slow")
        return httpx2.Response(500)

    with pytest.raises(ResearchError):
        await client(handler).complete_json(MESSAGES, SCHEMA, AiCall("m"))
    assert len(seen) == 1


async def test_allowed_private_hosts_are_not_pinned() -> None:
    seen: list[httpx2.Request] = []

    await client(recording(seen)).complete_json(MESSAGES, SCHEMA, AiCall("m"))

    (request,) = seen
    assert request.url.host == "llm.example.com"
    assert "sni_hostname" not in request.extensions


@asynccontextmanager
async def tls_server(
    name: str, directory: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[int, list[bytes]]]:
    """A server on 127.0.0.1 with a trusted certificate for `name` only."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    certificate_file = directory / "certificate.pem"
    certificate_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file = directory / "key.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_file, key_file)
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate_file))
    for proxy in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(proxy, raising=False)
    received: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context)
    async with server:
        yield server.sockets[0].getsockname()[1], received


async def post_pinned(port: int) -> Any:
    # `_post` directly: check_url would refuse a loopback address.
    research = HttpResearchClient("https://llm.example.com/v1", "test-model", None)
    return await research._post(
        "The LLM provider",
        f"https://llm.example.com:{port}/v1",
        None,
        {},
        10,
        addresses=["127.0.0.1"],
    )


async def test_the_certificate_is_checked_against_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with tls_server("llm.example.com", tmp_path, monkeypatch) as (port, received):
        assert await post_pinned(port) == {}

    (request,) = received
    assert f"\r\nHost: llm.example.com:{port}\r\n".encode() in request


async def test_a_certificate_for_another_name_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with tls_server("other.example.com", tmp_path, monkeypatch) as (port, received):
        with pytest.raises(ResearchError, match="could not be reached"):
            await post_pinned(port)

    assert received == []


def usage_answer(usage: Any) -> Handler:
    payload = {"choices": [{"message": {"content": "{}"}}], "usage": usage}
    return lambda request: httpx2.Response(200, json=payload)


def tokens(call: AiCall) -> tuple[int | None, ...]:
    return (call.input_tokens, call.output_tokens, call.cached_input_tokens, call.reasoning_tokens)


@pytest.mark.parametrize(
    ("usage", "read"),
    [
        (
            {
                "prompt_tokens": 90,
                "completion_tokens": 12,
                "prompt_tokens_details": {"cached_tokens": 30},
                "completion_tokens_details": {"reasoning_tokens": 4},
            },
            (90, 12, 30, 4),
        ),
        ({"prompt_tokens": 90, "completion_tokens": 0}, (90, 0, None, None)),
        (None, (None, None, None, None)),
        ("plenty", (None, None, None, None)),
        (
            {
                "prompt_tokens": -1,
                "completion_tokens": 10**7,
                "prompt_tokens_details": {"cached_tokens": "3"},
                "completion_tokens_details": [4],
            },
            (None, None, None, None),
        ),
    ],
)
async def test_the_usage_is_read(usage: Any, read: tuple[int | None, ...]) -> None:
    call = AiCall("m")

    await client(usage_answer(usage)).complete_json(MESSAGES, SCHEMA, call)

    assert call.sent and tokens(call) == read


async def test_an_unusable_answer_keeps_its_usage() -> None:
    payload = {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
    call = AiCall("m")

    with pytest.raises(ResearchError):
        await client(lambda _: httpx2.Response(200, json=payload)).complete_json(
            MESSAGES, SCHEMA, call
        )

    assert tokens(call) == (5, 1, None, None)


async def test_a_refused_url_is_not_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "research_allow_private_hosts", False)
    resolving(monkeypatch, ["127.0.0.1"])
    call = AiCall("m")

    with pytest.raises(ResearchError):
        await client(recording([])).complete_json(MESSAGES, SCHEMA, call)

    assert not call.sent


async def test_a_timeout_of_the_llm_is_marked_so() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow")

    call = AiCall("m")
    with pytest.raises(ResearchError, match="in time"):
        await client(handler).complete_json(MESSAGES, SCHEMA, call)

    assert call.sent and call.timeout
