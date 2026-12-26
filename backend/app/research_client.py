"""The two outside services AI research uses (#322): the user's LLM and Tavily.

A thin async wrapper over httpx2, like app/google_client.py. The LLM is spoken
to through the OpenAI-compatible `POST {base_url}/chat/completions`, which
OpenAI, Gemini, Anthropic, Ollama and vLLM all offer; no vendor SDK.

* The base URL is the user's, so the server calls an address it was given.
  `check_url` refuses anything that does not resolve to a public address,
  unless RESEARCH_ALLOW_PRIVATE_HOSTS says otherwise, and redirects are not
  followed. It resolves on its own, so a name that changes its answer between
  the check and the request is not caught.
* `ResearchError` carries text that is safe to show the user. Logs get status
  codes only: never a key, a prompt, an answer or a response body.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2

from app.config import settings

logger = logging.getLogger(__name__)

TAVILY_URL = "https://api.tavily.com/search"

LLM_TIMEOUT_SECONDS = 120
TEST_LLM_TIMEOUT_SECONDS = 20
SEARCH_TIMEOUT_SECONDS = 20
SEARCH_MAX_RESULTS = 5
# The address is the user's: an answer of any size must not fill the memory.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_LLM = "The LLM provider"
_SEARCH = "The search provider"


class ResearchError(RuntimeError):
    """Research could not be done. The text is safe to log and show."""

    def __init__(self, message: str, *, about_one_run: bool = False) -> None:
        super().__init__(message)
        # True when it is about what was asked, and says nothing about the setup.
        self.about_one_run = about_one_run


@dataclass(frozen=True)
class SearchResult:
    url: str
    title: str
    content: str


class ResearchClient(Protocol):
    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any]
    ) -> dict[str, Any]:
        """The model's answer as the JSON object `schema` describes."""
        ...

    async def search(self, query: str) -> list[SearchResult]: ...


async def check_url(url: str) -> None:
    """Raise ResearchError unless the server may call `url`."""
    try:
        parsed = httpx2.URL(url)
        # The name httpx2 connects to. `parsed.host` is the Unicode form, which
        # getaddrinfo encodes by older rules: "faß" would be checked as "fass".
        host = parsed.raw_host.decode("ascii")
        port = parsed.port
    except (httpx2.InvalidURL, ValueError):
        raise ResearchError("The base URL is not a valid URL") from None
    if parsed.scheme not in ("http", "https") or not host:
        raise ResearchError("The base URL must start with https:// or http://")
    if parsed.userinfo or "?" in url or "#" in url:
        raise ResearchError("The base URL must not hold a user name, a query or a fragment")
    if settings.research_allow_private_hosts:
        return
    if parsed.scheme != "https":
        raise ResearchError("The base URL must use https")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(
            host, port or 443, type=socket.SOCK_STREAM
        )
    except (OSError, UnicodeError):
        raise ResearchError("The base URL's host name could not be resolved") from None
    for *_, address in found:
        ip = ipaddress.ip_address(str(address[0]).split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise ResearchError(
                "The base URL points at a private or local address, which this server does not call"
            )


def _status_error(service: str, status: int) -> ResearchError:
    if status in (401, 403):
        return ResearchError(f"{service} refused the API key (HTTP {status})")
    if status == 404:
        return ResearchError(f"{service} knows no such model or URL (HTTP 404)")
    if status == 429:
        return ResearchError(f"{service} says the rate limit is reached (HTTP 429)")
    return ResearchError(f"{service} answered HTTP {status}")


class HttpResearchClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None,
        search_api_key: str | None = None,
        *,
        llm_timeout: float = LLM_TIMEOUT_SECONDS,
        # Injected by the tests; production talks to the network.
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._model = model
        self._api_key = api_key
        self._search_api_key = search_api_key
        self._llm_timeout = llm_timeout
        self._transport = transport

    async def _post(
        self, service: str, url: str, key: str | None, body: dict[str, Any], timeout: float
    ) -> Any:
        # Uncompressed, so that the size limit holds for what is kept in memory.
        headers = {"Accept-Encoding": "identity"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        unusable = ResearchError(f"{service} sent an unusable answer")
        content = bytearray()
        try:
            # The outer timeout bounds the whole exchange: httpx2's own applies
            # to each read, which an answer trickling in never exceeds.
            async with asyncio.timeout(timeout):
                async with httpx2.AsyncClient(
                    transport=self._transport, timeout=timeout, follow_redirects=False
                ) as client:
                    async with client.stream("POST", url, json=body, headers=headers) as response:
                        if response.status_code != 200:
                            logger.warning("%s answered HTTP %s", service, response.status_code)
                            raise _status_error(service, response.status_code)
                        if response.headers.get("Content-Encoding", "identity") != "identity":
                            raise unusable
                        async for chunk in response.aiter_bytes():
                            content += chunk
                            if len(content) > MAX_RESPONSE_BYTES:
                                raise ResearchError(
                                    f"{service} sent too large an answer", about_one_run=True
                                )
        except (TimeoutError, httpx2.TimeoutException):
            raise ResearchError(f"{service} did not answer in time") from None
        except (httpx2.HTTPError, httpx2.InvalidURL, ValueError) as exc:
            # Only the type: a message may quote a header, which holds the key.
            logger.warning("%s could not be reached: %s", service, type(exc).__name__)
            raise ResearchError(f"{service} could not be reached") from None
        try:
            return json.loads(content)
        except (ValueError, RecursionError):
            raise unusable from None

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any]
    ) -> dict[str, Any]:
        await check_url(self._base_url)
        # No temperature and no token limit: providers disagree on both, and
        # some refuse a value they do not support.
        body = {
            "model": self._model,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            },
        }
        payload = await self._post(
            _LLM,
            f"{self._base_url.rstrip('/')}/chat/completions",
            self._api_key,
            body,
            self._llm_timeout,
        )
        unusable = ResearchError(f"{_LLM} sent an unusable answer")
        try:
            message = payload["choices"][0]["message"]
            refusal = message.get("refusal")
            content = message.get("content")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise unusable from None
        if refusal:
            raise ResearchError("The model refused to answer", about_one_run=True)
        if not isinstance(content, str):
            raise unusable
        try:
            answer = json.loads(content)
        except (ValueError, RecursionError):
            raise unusable from None
        if not isinstance(answer, dict):
            raise unusable
        return answer

    async def search(self, query: str) -> list[SearchResult]:
        payload = await self._post(
            _SEARCH,
            TAVILY_URL,
            self._search_api_key,
            {"query": query, "search_depth": "basic", "max_results": SEARCH_MAX_RESULTS},
            SEARCH_TIMEOUT_SECONDS,
        )
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise ResearchError(f"{_SEARCH} sent an unusable answer")
        return [
            SearchResult(
                url=item["url"],
                title=str(item.get("title") or ""),
                content=str(item.get("content") or ""),
            )
            for item in results
            if isinstance(item, dict) and isinstance(item.get("url"), str)
        ]


def build_client(
    base_url: str,
    model: str,
    api_key: str | None,
    search_api_key: str | None,
    *,
    llm_timeout: float = LLM_TIMEOUT_SECONDS,
) -> ResearchClient:
    """The client for one run or test. The tests put a fake in its place."""
    return HttpResearchClient(base_url, model, api_key, search_api_key, llm_timeout=llm_timeout)
