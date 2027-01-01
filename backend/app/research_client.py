"""The two outside services AI research uses (#322): the user's LLM and Tavily.

A thin async wrapper over httpx2, like app/google_client.py. The LLM is spoken
to through the OpenAI-compatible `POST {base_url}/chat/completions`, which
OpenAI, Gemini, Anthropic, Ollama and vLLM all offer; no vendor SDK.

* The base URL is the user's, so the server calls an address it was given.
  `check_url` refuses anything that does not resolve to a public address,
  unless RESEARCH_ALLOW_PRIVATE_HOSTS says otherwise, and redirects are not
  followed. The request goes to an address that was checked, so a name that
  changes its answer afterwards gets nowhere; the name is kept for `Host` and
  TLS.
* Web pages (`fetch_page`) come from records, search results and redirects, so
  they are only ever fetched from public addresses, over https on port 443,
  whatever RESEARCH_ALLOW_PRIVATE_HOSTS says. Every redirect is checked and
  pinned like the first request, and no key or cookie is sent.
* `ResearchError` carries text that is safe to show the user. Logs get status
  codes only: never a key, a prompt, an answer or a response body.
"""

from __future__ import annotations

import asyncio
import codecs
import ipaddress
import json
import logging
import re
import socket
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2

from app.ai_usage import AiCall
from app.config import settings
from app.html_text import read_page

logger = logging.getLogger(__name__)

TAVILY_URL = "https://api.tavily.com/search"

LLM_TIMEOUT_SECONDS = 120
TEST_LLM_TIMEOUT_SECONDS = 20
SEARCH_TIMEOUT_SECONDS = 20
SEARCH_MAX_RESULTS = 5
# For each address but the last, so that a dead one leaves time for the next.
CONNECT_TIMEOUT_SECONDS = 5
# The address is the user's: an answer of any size must not fill the memory.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_LLM = "The LLM provider"
_SEARCH = "The search provider"
_PAGE = "The web page"

PAGE_MAX_BYTES = 2 * 1024 * 1024
# For one page, its redirects included.
PAGE_TIMEOUT_SECONDS = 10
PAGE_MAX_REDIRECTS = 3
_PAGE_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
# Generic: nothing about the operator or a user.
_USER_AGENT = "Mozilla/5.0 (compatible; tinyCRM)"
# An IPv4 address behind a NAT64 gateway, which Python calls global whatever
# the address inside is.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
# Others that carry an IPv4 address inside, local-use NAT64 and 6to4: refused
# whatever is inside. Python calls them private today; this does not rest on that.
_EMBEDDING = (ipaddress.ip_network("64:ff9b:1::/48"), ipaddress.ip_network("2002::/16"))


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


@dataclass(frozen=True)
class Page:
    """A web page as it was read."""

    # The final one, after redirects.
    url: str
    title: str
    text: str
    # (absolute URL, link text)
    links: tuple[tuple[str, str], ...] = ()


class ResearchClient(Protocol):
    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], call: AiCall
    ) -> dict[str, Any]:
        """The model's answer as the JSON object `schema` describes. What the
        request used is put on `call`."""
        ...

    async def search(self, query: str) -> list[SearchResult]: ...

    async def fetch_page(self, url: str) -> Page:
        """The page at `url`, or a ResearchError if it cannot be read safely."""
        ...


def _tokens(value: object) -> int | None:
    # The endpoint is the user's: anything else is "not reported".
    return value if type(value) is int and 0 <= value < 10_000_000 else None


def _report_usage(call: AiCall, payload: object) -> None:
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return

    def detail(of: str, name: str) -> int | None:
        details = usage.get(of)
        return _tokens(details.get(name)) if isinstance(details, dict) else None

    call.report(
        _tokens(usage.get("prompt_tokens")),
        _tokens(usage.get("completion_tokens")),
        detail("prompt_tokens_details", "cached_tokens"),
        detail("completion_tokens_details", "reasoning_tokens"),
    )


async def check_url(url: str) -> list[str] | None:
    """Raise ResearchError unless the server may call `url`.

    Returns the addresses that were checked, which are the only ones to connect
    to, or None if private hosts are allowed and the call is not pinned.
    """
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
        return None
    if parsed.scheme != "https":
        raise ResearchError("The base URL must use https")
    return await _public_addresses("The base URL", host, port or 443)


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if any(ip in network for network in _EMBEDDING):
        return False
    if ip in _NAT64:
        ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


async def _public_addresses(what: str, host: str, port: int) -> list[str]:
    """The addresses of `host`, all of them public, or a ResearchError."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise ResearchError(f"{what}'s host name could not be resolved") from None
    addresses: list[str] = []
    for *_, address in found:
        ip = ipaddress.ip_address(str(address[0]).split("%")[0])
        if not _is_public(ip):
            raise ResearchError(
                f"{what} points at a private or local address, which this server does not call"
            )
        addresses.append(str(ip))
    if not addresses:
        raise ResearchError(f"{what}'s host name could not be resolved")
    return list(dict.fromkeys(addresses))


def _status_error(service: str, status: int) -> ResearchError:
    if status in (401, 403):
        return ResearchError(f"{service} refused the API key (HTTP {status})")
    if status == 404:
        return ResearchError(f"{service} knows no such model or URL (HTTP 404)")
    if status == 429:
        return ResearchError(f"{service} says the rate limit is reached (HTTP 429)")
    return ResearchError(f"{service} answered HTTP {status}")


async def _read(
    client: httpx2.AsyncClient,
    service: str,
    url: httpx2.URL | str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float | httpx2.Timeout,
    extensions: dict[str, str] | None = None,
) -> bytes:
    """POST `body` once and return the answer, within the size limit."""
    content = bytearray()
    async with client.stream(
        "POST", url, json=body, headers=headers, timeout=timeout, extensions=extensions
    ) as response:
        if response.status_code != 200:
            logger.warning("%s answered HTTP %s", service, response.status_code)
            raise _status_error(service, response.status_code)
        if response.headers.get("Content-Encoding", "identity") != "identity":
            raise ResearchError(f"{service} sent an unusable answer")
        async for chunk in response.aiter_bytes():
            content += chunk
            if len(content) > MAX_RESPONSE_BYTES:
                raise ResearchError(f"{service} sent too large an answer", about_one_run=True)
    return bytes(content)


async def _read_pinned(
    client: httpx2.AsyncClient,
    service: str,
    url: str,
    addresses: list[str],
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> bytes:
    """`_read` from the first of `addresses` that takes a connection.

    The URL names the address; `Host` and the TLS server name, which the
    certificate is checked against, stay the host name's.
    """
    target = httpx2.URL(url)
    headers = {**headers, "Host": target.netloc.decode("ascii")}
    # `raw_host` for the reason given in check_url.
    extensions = {"sni_hostname": target.raw_host.decode("ascii")}
    *others, last = addresses
    for address in others:
        try:
            return await _read(
                client,
                service,
                target.copy_with(host=address),
                body,
                headers,
                httpx2.Timeout(timeout, connect=CONNECT_TIMEOUT_SECONDS),
                extensions,
            )
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            # Nothing was sent yet, so the prompt cannot go out twice.
            continue
    return await _read(
        client, service, target.copy_with(host=last), body, headers, timeout, extensions
    )


def _page_url(url: str) -> httpx2.URL:
    """`url` as a page may be fetched: https, port 443 and no user name."""
    try:
        parsed = httpx2.URL(url)
        host, port = parsed.raw_host, parsed.port
    except (httpx2.InvalidURL, ValueError):
        raise ResearchError(f"{_PAGE} has no valid URL", about_one_run=True) from None
    # httpx2 gives None for the scheme's own port.
    if parsed.scheme != "https" or not host or port not in (None, 443) or parsed.userinfo:
        raise ResearchError(f"{_PAGE} is not a plain https URL", about_one_run=True)
    return parsed.copy_with(fragment=None)


# A page's own word on its charset, as <meta charset> or in an http-equiv tag.
_META_CHARSET = re.compile(
    rb"""<meta\s[^<>]*?charset\s*=\s*["']?\s*([A-Za-z0-9._:-]+)""", re.IGNORECASE
)
# How far into a page the tag is looked for.
_META_BYTES = 4096


def _own_charset(raw: bytes) -> str:
    """The charset of a page whose header names none."""
    if raw.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    declared = _META_CHARSET.search(raw[:_META_BYTES])
    charset = declared[1].decode("ascii") if declared else "utf-8"
    # A tag that could be read as ASCII is not in UTF-16, whatever it says.
    return "utf-8" if charset.lower().startswith(("utf-16", "utf-32")) else charset


def _decode_page(raw: bytes, charset: str) -> str:
    text = _decode_bytes(raw, charset)
    # Codecs such as unicode_escape yield lone surrogates, which cannot be sent on.
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _decode_bytes(raw: bytes, charset: str) -> str:
    try:
        # punycode takes quadratic time on a long input.
        if codecs.lookup(charset).name != "punycode":
            return raw.decode(charset, errors="replace")
    # ValueError: codecs such as idna refuse errors="replace".
    except (LookupError, ValueError):
        pass
    return raw.decode("utf-8", errors="replace")


def _parse_page(url: str, raw: bytes, content_type: str) -> Page:
    media_type, _, parameters = content_type.partition(";")
    charset = ""
    for parameter in parameters.split(";"):
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "charset":
            charset = value.strip().strip("\"'") or charset
    plain = media_type.strip().lower() == "text/plain"
    if not charset:
        charset = "utf-8" if plain else _own_charset(raw)
    text = _decode_page(raw, charset)
    if plain:
        return Page(url, "", text)
    page = read_page(text, url)
    return Page(url, page.title, page.text, page.links)


async def _page_body(response: httpx2.Response) -> tuple[bytes, str]:
    if response.status_code != 200:
        logger.info("%s answered HTTP %s", _PAGE, response.status_code)
        raise ResearchError(f"{_PAGE} answered HTTP {response.status_code}")
    content_type = response.headers.get("Content-Type", "")
    if content_type.partition(";")[0].strip().lower() not in _PAGE_TYPES:
        raise ResearchError(f"{_PAGE} is not a text page")
    if response.headers.get("Content-Encoding", "identity") != "identity":
        raise ResearchError(f"{_PAGE} sent an unusable answer")
    content = bytearray()
    async for chunk in response.aiter_bytes():
        content += chunk
        if len(content) > PAGE_MAX_BYTES:
            raise ResearchError(f"{_PAGE} is too large")
    return bytes(content), content_type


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
        self,
        service: str,
        url: str,
        key: str | None,
        body: dict[str, Any],
        timeout: float,
        *,
        addresses: list[str] | None = None,
        call: AiCall | None = None,
    ) -> Any:
        # Uncompressed, so that the size limit holds for what is kept in memory.
        headers = {"Accept-Encoding": "identity"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            # The outer timeout bounds the whole exchange: httpx2's own applies
            # to each read, which an answer trickling in never exceeds.
            async with asyncio.timeout(timeout):
                async with httpx2.AsyncClient(
                    transport=self._transport, follow_redirects=False
                ) as client:
                    if addresses is None:
                        content = await _read(client, service, url, body, headers, timeout)
                    else:
                        content = await _read_pinned(
                            client, service, url, addresses, body, headers, timeout
                        )
        except (TimeoutError, httpx2.TimeoutException):
            if call is not None:
                call.timed_out()
            raise ResearchError(f"{service} did not answer in time") from None
        except (httpx2.HTTPError, httpx2.InvalidURL, ValueError) as exc:
            # Only the type: a message may quote a header, which holds the key.
            logger.warning("%s could not be reached: %s", service, type(exc).__name__)
            raise ResearchError(f"{service} could not be reached") from None
        try:
            return json.loads(content)
        except (ValueError, RecursionError):
            raise ResearchError(f"{service} sent an unusable answer") from None

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], call: AiCall
    ) -> dict[str, Any]:
        addresses = await check_url(self._base_url)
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
        call.started()
        payload = await self._post(
            _LLM,
            f"{self._base_url.rstrip('/')}/chat/completions",
            self._api_key,
            body,
            self._llm_timeout,
            addresses=addresses,
            call=call,
        )
        _report_usage(call, payload)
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

    async def fetch_page(self, url: str) -> Page:
        try:
            async with asyncio.timeout(PAGE_TIMEOUT_SECONDS):
                final, raw, content_type = await self._get_page(url)
                # In a thread: parsing 2 MB would hold up the worker's loop.
                return await asyncio.to_thread(_parse_page, final, raw, content_type)
        except ResearchError as exc:
            # One page, not the provider.
            raise ResearchError(str(exc), about_one_run=True) from None
        except (TimeoutError, httpx2.TimeoutException):
            logger.info("%s did not answer in time", _PAGE)
            raise ResearchError(f"{_PAGE} did not answer in time", about_one_run=True) from None
        except Exception as exc:
            # Whatever a stranger's server or HTML sets off. Only the type: a
            # message may quote the URL.
            logger.info("%s could not be read: %s", _PAGE, type(exc).__name__)
            raise ResearchError(f"{_PAGE} could not be read", about_one_run=True) from None

    async def _get_page(self, url: str) -> tuple[str, bytes, str]:
        """The final URL, the body and the Content-Type. Redirects are followed
        by hand, so that each one is checked like the first URL."""
        target = _page_url(url)
        for _ in range(PAGE_MAX_REDIRECTS + 1):
            host = target.raw_host.decode("ascii")
            addresses = await _public_addresses(_PAGE, host, 443)
            headers = {
                "Host": target.netloc.decode("ascii"),
                "Accept": ", ".join(_PAGE_TYPES),
                "Accept-Encoding": "identity",
                "User-Agent": _USER_AGENT,
            }
            # A client of its own: no cookie goes from one hop to the next.
            async with httpx2.AsyncClient(
                transport=self._transport, follow_redirects=False, trust_env=False
            ) as client:
                for number, address in enumerate(addresses, start=1):
                    connect = (
                        CONNECT_TIMEOUT_SECONDS if number < len(addresses) else PAGE_TIMEOUT_SECONDS
                    )
                    try:
                        async with client.stream(
                            "GET",
                            target.copy_with(host=address),
                            headers=headers,
                            timeout=httpx2.Timeout(PAGE_TIMEOUT_SECONDS, connect=connect),
                            extensions={"sni_hostname": host},
                        ) as response:
                            if response.status_code in (301, 302, 303, 307, 308):
                                location = response.headers.get("Location", "")
                                break
                            content, content_type = await _page_body(response)
                            return str(target), content, content_type
                    except (httpx2.ConnectError, httpx2.ConnectTimeout):
                        if number == len(addresses):
                            raise
            if not location:
                raise ResearchError(f"{_PAGE} redirects nowhere")
            target = _page_url(str(target.join(location)))
        raise ResearchError(f"{_PAGE} redirects too often")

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
