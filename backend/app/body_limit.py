"""The most a request body may be, on every route that reads one (#603).

The size checks on an `UploadFile` or a field come too late on their own: by the
time they run, the whole body has been received and parsed, and the caller may
not even have been authenticated. So the count is kept where the body arrives,
on `receive`, and it stops at the first message over the limit.

A route that needs more than the default says so with `@max_body`. The limit is
looked up when the body is first read, not when the request arrives: only then
has the router put the endpoint into the scope. So the larger limit sits on the
endpoint itself, and there is no second list of paths to keep in step.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

DEFAULT_MAX_BODY_BYTES = 2 * 1024 * 1024

_ATTRIBUTE = "max_body"


class _Limit(NamedTuple):
    max_bytes: int
    detail: str


def _limit(max_bytes: int, detail: str | None = None) -> _Limit:
    return _Limit(
        max_bytes, detail or f"Request body exceeds {max_bytes // (1024 * 1024)} MB limit"
    )


_DEFAULT = _limit(DEFAULT_MAX_BODY_BYTES)


def max_body[F: Callable[..., Any]](max_bytes: int, detail: str | None = None) -> Callable[[F], F]:
    """Give an endpoint its own body limit. Goes below `@router.post`, so that
    the marked function is the one that gets registered."""

    def mark(endpoint: F) -> F:
        setattr(endpoint, _ATTRIBUTE, _limit(max_bytes, detail))
        return endpoint

    return mark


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

        async def bounded_receive() -> Message:
            nonlocal received
            limit: _Limit = getattr(scope.get("endpoint"), _ATTRIBUTE, _DEFAULT)
            # An HTTPException, which FastAPI and Starlette let through from
            # every way of reading a body, and answer as they would their own.
            declared = _declared_length(scope)
            if declared is not None and declared > limit.max_bytes:
                raise HTTPException(status_code=413, detail=limit.detail)
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit.max_bytes:
                raise HTTPException(status_code=413, detail=limit.detail)
            return message

        await self.app(scope, bounded_receive, send)
