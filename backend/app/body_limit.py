"""The most a request body may be, on every route that reads one (#603).

The size checks on an `UploadFile` or a field come too late on their own: by the
time they run, the whole body has been received and parsed, and the caller may
not even have been authenticated. So the count is kept where the body arrives,
on `receive`, and it stops at the first message over the limit.

A route that needs more than the default says so with `@max_body`. The limit is
looked up when the body is first read, not when the request arrives: only then
has the router put the endpoint into the scope. So the larger limit sits on the
endpoint itself, and there is no second list of paths to keep in step.

The larger limit is for a caller who is signed in (#628): without a valid access
token such a route reads no more than the default, and answers 401 above it.
FastAPI reads and parses a body before it runs `current_active_user`, so the
dependency alone would let anyone make it do that with the whole raised limit.
The answer is 401, not 413, because the web client renews its token and retries
only on a 401. Only signature and expiry are checked here, no database; the
session is still `current_active_user`'s question. A route whose callers do not
send an access token says `needs_token=False` and checks them itself, before
it reads the body.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.sessions import bearer_claims

DEFAULT_MAX_BODY_BYTES = 2 * 1024 * 1024

_ATTRIBUTE = "max_body"


class _Limit(NamedTuple):
    max_bytes: int
    detail: str
    needs_token: bool


def _limit(max_bytes: int, detail: str | None = None, needs_token: bool = True) -> _Limit:
    return _Limit(
        max_bytes,
        detail or f"Request body exceeds {max_bytes // (1024 * 1024)} MB limit",
        needs_token,
    )


_DEFAULT = _limit(DEFAULT_MAX_BODY_BYTES)


def max_body[F: Callable[..., Any]](
    max_bytes: int, detail: str | None = None, *, needs_token: bool = True
) -> Callable[[F], F]:
    """Give an endpoint its own body limit. Goes below `@router.post`, so that
    the marked function is the one that gets registered."""

    def mark(endpoint: F) -> F:
        setattr(endpoint, _ATTRIBUTE, _limit(max_bytes, detail, needs_token))
        return endpoint

    return mark


def _effective_limit(scope: Scope) -> tuple[int, HTTPException]:
    """The most this request may send, and the refusal for more."""
    limit: _Limit = getattr(scope.get("endpoint"), _ATTRIBUTE, _DEFAULT)
    if (
        limit.max_bytes > DEFAULT_MAX_BODY_BYTES
        and limit.needs_token
        and bearer_claims(Headers(scope=scope).get("authorization", "")) is None
    ):
        return DEFAULT_MAX_BODY_BYTES, HTTPException(status_code=401, detail="Unauthorized")
    return limit.max_bytes, HTTPException(status_code=413, detail=limit.detail)


def _declared_length(scope: Scope) -> int | None:
    value = Headers(scope=scope).get("content-length", "")
    return int(value) if value.isascii() and value.isdigit() else None


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        received = 0
        effective: tuple[int, HTTPException] | None = None

        async def bounded_receive() -> Message:
            nonlocal received, effective
            # Decided once: a token must not expire half way through an upload.
            if effective is None:
                effective = _effective_limit(scope)
            max_bytes, refusal = effective
            # An HTTPException, which FastAPI and Starlette let through from
            # every way of reading a body, and answer as they would their own.
            declared = _declared_length(scope)
            if declared is not None and declared > max_bytes:
                raise refusal
            message = await receive()
            received += len(message.get("body", b""))
            if received > max_bytes:
                raise refusal
            return message

        await self.app(scope, bounded_receive, send)
