"""The slice of the Gmail API that mail reading (#622) and sending (#625) use.

As app/google_client.py, whose sending and error mapping it shares: no Google
SDK, `GmailClient` is what the sync talks to and the tests fake it, and error
messages name the call and the status, never a request or response body.

Google allows 6,000 quota units per user and minute; the client keeps itself
under QUOTA_PER_MINUTE by waiting before a call that would pass it.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2

from app.google_client import (
    GoogleApiError,
    GoogleAuthError,
    GoogleError,
    GoogleHttp,
    GoogleUnreached,
)

logger = logging.getLogger(__name__)

GMAIL_URL = "https://gmail.googleapis.com/gmail/v1/users/me"
PAGE_SIZE = 500
QUOTA_PER_MINUTE = 5000

# Units per call: https://developers.google.com/workspace/gmail/api/reference/quota
PROFILE_COST = 1
SEND_AS_COST = 1
HISTORY_COST = 2
LIST_COST = 5
HEADERS_COST = 20
MESSAGE_COST = 60
ATTACHMENT_COST = 20
SEND_COST = 100

# A message as the API sends it: id, labelIds, internalDate, payload.
Message = dict[str, Any]


class HistoryExpired(GoogleApiError):
    """The history cursor is too old; what happened since has to be searched."""


class SendUncertain(GoogleError):
    """A mail went out to Google, and whether it was sent is not known."""


@dataclass(frozen=True)
class Added:
    message_ids: list[str]
    history_id: str


class GmailClient(Protocol):
    """What the mail sync needs. `access` is a fresh access token."""

    async def profile_history_id(self, access: str) -> str: ...

    async def own_addresses(self, access: str) -> list[str]:
        """The address of the mailbox and its send-as aliases."""
        ...

    async def added_since(self, access: str, history_id: str) -> Added:
        """The messages added since `history_id`, oldest first. Raises
        HistoryExpired when the cursor is too old."""
        ...

    async def search(self, access: str, query: str) -> list[str]:
        """The ids of the messages matching `query`, outside spam and trash."""
        ...

    async def headers(self, access: str, message_id: str) -> Message | None:
        """Labels, date and headers, without the body; None if it is gone."""
        ...

    async def message(self, access: str, message_id: str) -> Message | None:
        """The whole message; None if it is gone, or nested too deeply to be
        read."""
        ...

    async def attachment(self, access: str, message_id: str, attachment_id: str) -> str | None:
        """The base64url data of a part Gmail holds back from the message, as it
        does with a large body; None if it is gone."""
        ...

    async def send(self, access: str, raw: bytes) -> str:
        """Send the RFC 2822 message `raw`; its Gmail message id. Raises
        SendUncertain when it may or may not have gone out, and any other
        GoogleError when it certainly did not."""
        ...


class Pacer:
    """At most `limit` units in any 60 seconds."""

    def __init__(
        self,
        limit: int = QUOTA_PER_MINUTE,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._limit = limit
        self._clock = clock
        self._sleep = sleep
        self._spent: deque[tuple[float, int]] = deque()
        self._total = 0

    async def spend(self, cost: int) -> None:
        while True:
            now = self._clock()
            while self._spent and self._spent[0][0] <= now - 60:
                self._total -= self._spent.popleft()[1]
            if not self._spent or self._total + cost <= self._limit:
                break
            await self._sleep(self._spent[0][0] + 60 - now)
        self._spent.append((now, cost))
        self._total += cost


class HttpGmailClient(GoogleHttp):
    def __init__(
        self,
        transport: httpx2.AsyncBaseTransport | None = None,
        backoff_seconds: float = 1.0,
        pacer: Pacer | None = None,
    ) -> None:
        super().__init__(transport, backoff_seconds)
        self._pacer = pacer or Pacer()

    async def _get(
        self, call: str, cost: int, path: str, access: str, **params: Any
    ) -> dict[str, Any]:
        await self._pacer.spend(cost)
        return await self._json(call, "GET", f"{GMAIL_URL}/{path}", access, params=params)

    async def profile_history_id(self, access: str) -> str:
        body = await self._get("getProfile", PROFILE_COST, "profile", access)
        return str(body["historyId"])

    async def own_addresses(self, access: str) -> list[str]:
        body = await self._get("sendAs.list", SEND_AS_COST, "settings/sendAs", access)
        return [str(a["sendAsEmail"]) for a in body.get("sendAs") or [] if a.get("sendAsEmail")]

    async def added_since(self, access: str, history_id: str) -> Added:
        found: dict[str, None] = {}
        newest = history_id
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "startHistoryId": history_id,
                "historyTypes": "messageAdded",
                "maxResults": PAGE_SIZE,
            }
            if page_token:
                params["pageToken"] = page_token
            try:
                body = await self._get("history.list", HISTORY_COST, "history", access, **params)
            except GoogleApiError as exc:
                if exc.status != 404:
                    raise
                raise HistoryExpired(str(exc), exc.status, exc.reason) from None
            for entry in body.get("history") or []:
                for added in entry.get("messagesAdded") or []:
                    found[str(added["message"]["id"])] = None
            newest = str(body.get("historyId") or newest)
            page_token = body.get("nextPageToken")
            if not page_token:
                return Added(list(found), newest)

    async def search(self, access: str, query: str) -> list[str]:
        found: dict[str, None] = {}
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "q": query,
                "maxResults": PAGE_SIZE,
                "includeSpamTrash": "false",
            }
            if page_token:
                params["pageToken"] = page_token
            body = await self._get("messages.list", LIST_COST, "messages", access, **params)
            found.update(dict.fromkeys(str(m["id"]) for m in body.get("messages") or []))
            page_token = body.get("nextPageToken")
            if not page_token:
                return list(found)

    async def _message(
        self, access: str, message_id: str, cost: int, layout: str
    ) -> Message | None:
        try:
            return await self._get(
                "messages.get", cost, f"messages/{message_id}", access, format=layout
            )
        except GoogleApiError as exc:
            if exc.status == 404:
                return None
            raise

    async def headers(self, access: str, message_id: str) -> Message | None:
        return await self._message(access, message_id, HEADERS_COST, "metadata")

    async def message(self, access: str, message_id: str) -> Message | None:
        try:
            return await self._message(access, message_id, MESSAGE_COST, "full")
        except RecursionError:
            # Anyone can send a mail whose parts nest deeper than the JSON
            # decoder goes. Raising would stop every later run at this mail.
            logger.warning("A mail is nested too deeply to be read; skipped")
            return None

    async def attachment(self, access: str, message_id: str, attachment_id: str) -> str | None:
        try:
            body = await self._get(
                "messages.attachments.get",
                ATTACHMENT_COST,
                f"messages/{message_id}/attachments/{attachment_id}",
                access,
            )
        except GoogleApiError as exc:
            if exc.status == 404:
                return None
            raise
        return str(body.get("data") or "")

    async def send(self, access: str, raw: bytes) -> str:
        await self._pacer.spend(SEND_COST)
        try:
            body = await self._json(
                "messages.send",
                "POST",
                f"{GMAIL_URL}/messages/send",
                access,
                # Never repeated once Google may have it: that could send twice.
                idempotent=False,
                json={"raw": base64.urlsafe_b64encode(raw).decode()},
            )
        except (GoogleAuthError, GoogleUnreached):
            raise
        except GoogleApiError as exc:
            if exc.status < 500:
                raise
            raise SendUncertain(str(exc)) from None
        except GoogleError as exc:
            raise SendUncertain(str(exc)) from None
        except ValueError:
            # A success whose body cannot be read.
            raise SendUncertain("Google's answer to messages.send cannot be read") from None
        message_id = body.get("id")
        if not isinstance(message_id, str) or not message_id:
            raise SendUncertain("Google's answer to messages.send names no message")
        return message_id


async def get_gmail_client() -> AsyncIterator[GmailClient]:
    """The client for one request; tests put a fake in its place."""
    client = HttpGmailClient()
    try:
        yield client
    finally:
        await client.aclose()


def http_gmail_client() -> HttpGmailClient:
    """The client for one run. It needs no settings of its own: the access
    token comes from the OAuth client (app/google_client.py)."""
    return HttpGmailClient()
