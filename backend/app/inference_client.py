"""The AI provider that reads filed mails (#549): Hetzner's Inference API, or any
other OpenAI-compatible `POST {base_url}/chat/completions`.

A thin async wrapper over httpx2, like app/research_client.py; no vendor SDK,
so another provider is a change of settings. The URL is the operator's, not a
user's, so it is not checked against private addresses.

No error and no log line holds the key, the prompt, the answer or a response
body: only a status code or the type of an exception.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2

from app.ai_usage import AiCall
from app.config import settings

logger = logging.getLogger(__name__)

# Below the worker's shutdown grace (WORKER_SHUTDOWN_GRACE_SECONDS).
TIMEOUT_SECONDS = 60
# Reasoning tokens count toward it too.
MAX_TOKENS = 4000
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_RETRY_AFTER_SECONDS = 24 * 60 * 60

_PROVIDER = "The AI provider"


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    # Parts of the two above; None where the provider does not say.
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None


@dataclass(frozen=True)
class Answer:
    data: dict[str, Any]
    usage: Usage


class ProviderError(RuntimeError):
    """No answer: the request may be tried again. The text is safe to show."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class UnusableAnswer(RuntimeError):
    """An answer that cannot be used. It was paid for, so it carries its usage."""

    def __init__(self, message: str, usage: Usage) -> None:
        super().__init__(message)
        self.usage = usage


class InferenceClient(Protocol):
    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], call: AiCall
    ) -> Answer:
        """The model's answer as the JSON object `schema` describes. `call` is
        told when the request goes out."""
        ...


def _retry_after(response: httpx2.Response) -> float | None:
    try:
        seconds = float(response.headers.get("Retry-After", ""))
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


def _tokens(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 10_000_000 else None


def _detail(usage: dict[str, Any], of: str, name: str) -> int | None:
    details = usage.get(of)
    return _tokens(details.get(name)) if isinstance(details, dict) else None


class HttpInferenceClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        reasoning_effort: str | None = None,
        *,
        timeout: float = TIMEOUT_SECONDS,
        # Injected by the tests; production talks to the network.
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._model = model
        self._api_key = api_key
        self._reasoning_effort = reasoning_effort
        self._timeout = timeout
        self._transport = transport

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], call: AiCall
    ) -> Answer:
        # The key and the mail must not cross the network unencrypted.
        if not self._url.lower().startswith("https://"):
            raise ProviderError("MAIL_AI_BASE_URL must be an https URL")
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "max_tokens": MAX_TOKENS,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            },
        }
        if self._reasoning_effort:
            body["reasoning_effort"] = self._reasoning_effort
        # What a request costs when the provider does not say: on the high side.
        estimate = Usage(sum(len(m["content"]) for m in messages) // 3, MAX_TOKENS)
        call.started()
        content = await self._post(body, estimate, call)

        try:
            payload = json.loads(content)
        except (ValueError, RecursionError):
            raise UnusableAnswer(f"{_PROVIDER} sent an unusable answer", estimate) from None
        payload = payload if isinstance(payload, dict) else {}
        reported = payload.get("usage")
        reported = reported if isinstance(reported, dict) else {}
        input_tokens = _tokens(reported.get("prompt_tokens"))
        output_tokens = _tokens(reported.get("completion_tokens"))
        usage = Usage(
            estimate.input_tokens if input_tokens is None else input_tokens,
            estimate.output_tokens if output_tokens is None else output_tokens,
            _detail(reported, "prompt_tokens_details", "cached_tokens"),
            _detail(reported, "completion_tokens_details", "reasoning_tokens"),
        )
        try:
            choice = payload["choices"][0]
            finish_reason = choice.get("finish_reason")
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError, AttributeError):
            raise UnusableAnswer(f"{_PROVIDER} sent an unusable answer", usage) from None
        if finish_reason == "length":
            raise UnusableAnswer(f"{_PROVIDER}'s answer was cut off", usage)
        if not isinstance(text, str) or not text.strip():
            raise UnusableAnswer(f"{_PROVIDER} sent an empty answer", usage)
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            raise UnusableAnswer(f"{_PROVIDER} sent an unusable answer", usage) from None
        if not isinstance(data, dict):
            raise UnusableAnswer(f"{_PROVIDER} sent an unusable answer", usage)
        return Answer(data, usage)

    async def _post(self, body: dict[str, Any], estimate: Usage, call: AiCall) -> bytes:
        # Uncompressed, so that the size limit holds for what is kept in memory.
        headers = {"Accept-Encoding": "identity", "Authorization": f"Bearer {self._api_key}"}
        content = bytearray()
        try:
            # The outer timeout bounds the whole exchange: httpx2's own applies
            # to each read, which an answer trickling in never exceeds.
            async with asyncio.timeout(self._timeout):
                async with (
                    httpx2.AsyncClient(transport=self._transport, follow_redirects=False) as client,
                    client.stream(
                        "POST", self._url, json=body, headers=headers, timeout=self._timeout
                    ) as response,
                ):
                    if response.status_code != 200:
                        # The status only: error bodies are not always JSON.
                        logger.warning("%s answered HTTP %s", _PROVIDER, response.status_code)
                        raise ProviderError(
                            f"{_PROVIDER} answered HTTP {response.status_code}",
                            retry_after=_retry_after(response),
                        )
                    if response.headers.get("Content-Encoding", "identity") != "identity":
                        raise UnusableAnswer(f"{_PROVIDER} sent an unusable answer", estimate)
                    async for chunk in response.aiter_bytes():
                        content += chunk
                        if len(content) > MAX_RESPONSE_BYTES:
                            raise UnusableAnswer(f"{_PROVIDER} sent too large an answer", estimate)
        except (TimeoutError, httpx2.TimeoutException):
            call.timed_out()
            raise ProviderError(f"{_PROVIDER} did not answer in time") from None
        except (httpx2.HTTPError, httpx2.InvalidURL, ValueError) as exc:
            # Only the type: a message may quote a header, which holds the key.
            logger.warning("%s could not be reached: %s", _PROVIDER, type(exc).__name__)
            raise ProviderError(f"{_PROVIDER} could not be reached") from None
        return bytes(content)


def build_client() -> InferenceClient:
    """The client the settings describe. The tests put a fake in its place."""
    assert settings.mail_ai_api_key, "missing_mail_ai_settings() is checked first"
    return HttpInferenceClient(
        settings.mail_ai_base_url,
        settings.mail_ai_model,
        settings.mail_ai_api_key,
        settings.mail_ai_reasoning_effort,
    )
