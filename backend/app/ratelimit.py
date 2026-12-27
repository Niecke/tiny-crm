"""Request limits: failed logins, expensive endpoints, and a ceiling over all.

The counters live in app/ratelimit_store.py: in Redis, shared by every pod and
kept across a redeploy, or in this process's memory when Redis is not
configured or not reachable.

**Failed logins** are what count, not attempts. A successful login consumes no
budget, so someone who mistypes twice and then gets it right is unaffected,
while a password guesser is stopped after `login_max_failures` within a sliding
window. This only throttles per source address. An attacker rotating IPs walks
straight through it; the per-account backoff in app/auth/throttle.py (#134) is
what stops that.

**Expensive endpoints** carry `limit_per_user`, a fixed window per user.

**Everything else** falls under RequestCeilingMiddleware, a generous fixed
window per user or, without a valid access token, per address. The agent API is
charged in app/auth/agent.py, where its tokens are verified.

**Unfinished requests** are capped per user or, without a valid access token,
per address by InFlightCeilingMiddleware: uvicorn counts connections for all
clients together.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from ipaddress import IPv6Address, ip_address, ip_network

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth import current_active_user
from app.auth.sessions import bearer_claims
from app.auth.users import User
from app.config import settings
from app.ratelimit_store import get_store

logger = logging.getLogger(__name__)

LOGIN_PATH = "/auth/jwt/login"
# The second sign-in step, the MFA account endpoints (app/auth/mfa.py) and the
# password change: a wrong code or password there costs what a wrong password at
# login does.
MFA_PATH = "/auth/jwt/mfa"
_GUESS_PATHS = frozenset(
    {
        LOGIN_PATH,
        MFA_PATH,
        "/users/me/password",
        "/users/me/mfa/confirm",
        "/users/me/mfa/recovery-codes",
        "/users/me/mfa/disable",
    }
)

# fastapi-users answers bad credentials with 400; its 422 is a malformed body,
# which is a client bug rather than a guess. A 429 after the address's place was
# claimed is the per-account lock: hammering a locked account spends the same
# budget as guessing at an open one.
_BAD_CREDENTIALS_STATUS = 400
_CHARGED_STATUSES = frozenset({_BAD_CREDENTIALS_STATUS, status.HTTP_429_TOO_MANY_REQUESTS})


def _client_ip(request: Request) -> str:
    """The connecting client's address.

    uvicorn's ProxyHeadersMiddleware has already replaced the peer address with
    the real client when the request arrived from a trusted proxy, so reading
    request.client here is correct — provided FORWARDED_ALLOW_IPS names the
    network Caddy connects from. If it does not, every request reports Caddy's
    address and they all share one bucket.
    """
    return request.client.host if request.client else "unknown"


def _failures_key(ip: str) -> str:
    return f"fail:{ip}"


async def claim_login_slot(ip: str) -> tuple[float, int | None]:
    """Count a possible failure against `ip` before anything is checked."""
    return await get_store().claim_failure(
        _failures_key(ip), settings.login_max_failures, settings.login_failure_window_seconds
    )


async def release_login_slot(ip: str, stamp: float) -> None:
    await get_store().release_failure(_failures_key(ip), stamp)


def locked_out(request: Request, retry_after: int) -> HTTPException:
    """The 429 for an attempt the per-account lock (app/auth/throttle.py) refused."""
    logger.warning("Login refused for a locked account, retry in %ds", retry_after)
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many failed login attempts. Try again later.",
        headers={"Retry-After": str(retry_after)},
    )


async def retry_after_seconds(ip: str) -> int | None:
    """Seconds until `ip` may try again, or None if it is currently allowed."""
    _, wait = await get_store().failure_state(
        _failures_key(ip), settings.login_max_failures, settings.login_failure_window_seconds
    )
    return wait


async def enforce_login_rate_limit(request: Request) -> None:
    """Dependency for the auth router. Rejects addresses over their budget.

    On the paths where something can be guessed it also claims the attempt's
    place in the budget, in the same atomic step: counted only after the
    password check, requests arriving together would all get one. The middleware
    below gives the place back unless the attempt failed.
    """
    ip = _client_ip(request)
    if request.url.path in _GUESS_PATHS:
        stamp, retry_after = await claim_login_slot(ip)
        if retry_after is None:
            request.state.login_slot = stamp
            return
    else:
        retry_after = await retry_after_seconds(ip)
        if retry_after is None:
            return

    logger.warning(
        "Rate-limited login from %s: %d failures within %ds, retry in %ds",
        ip,
        settings.login_max_failures,
        settings.login_failure_window_seconds,
        retry_after,
    )
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many failed login attempts. Try again later.",
        headers={"Retry-After": str(retry_after)},
    )


async def count_failed_logins(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Middleware: keep the claimed place of a rejected login, and log it.

    A dependency cannot do this — it runs before the handler and so never sees
    whether the credentials were accepted.
    """
    status_code: int | None = None
    try:
        response: Response = await call_next(request)
        status_code = response.status_code
    finally:
        stamp = getattr(request.state, "login_slot", None)
        if stamp is not None and status_code not in _CHARGED_STATUSES:
            await release_login_slot(_client_ip(request), stamp)

    if stamp is not None and status_code == _BAD_CREDENTIALS_STATUS:
        ip = _client_ip(request)
        count, _ = await get_store().failure_state(
            _failures_key(ip), settings.login_max_failures, settings.login_failure_window_seconds
        )
        logger.warning(
            "Failed login from %s (%d/%d within %ds)",
            ip,
            count,
            settings.login_max_failures,
            settings.login_failure_window_seconds,
        )

    return response


def _too_many_detail(wait: int) -> str:
    return f"Too many requests. Try again in {wait} seconds."


def _too_many(wait: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=_too_many_detail(wait),
        headers={"Retry-After": str(wait)},
    )


def limit_per_user(name: str, setting: str) -> Callable[..., Awaitable[None]]:
    """Dependency: at most `settings.<setting>` calls per user and window.

    Endpoints given the same `name` share one budget.
    """

    async def enforce(user: User = Depends(current_active_user)) -> None:
        await charge_user(name, user.id, getattr(settings, setting))

    return enforce


async def charge_user(name: str, user_id: object, limit: int) -> None:
    """Count one call against the user's `name` budget of `limit` per window."""
    wait = await get_store().hit(f"{name}:{user_id}", limit, settings.rate_limit_window_seconds)
    if wait is not None:
        logger.warning("User %s is over the %s limit, retry in %ds", user_id, name, wait)
        raise _too_many(wait)


def _too_many_response(wait: int) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": _too_many_detail(wait)},
        headers={"Retry-After": str(wait)},
    )


# The ceiling's window.
_CEILING_SECONDS = 60


async def user_ceiling(user_id: object) -> int | None:
    """Count a request against the user's ceiling; the wait if it is over."""
    return await get_store().hit(
        f"user:{user_id}", settings.rate_limit_user_per_minute, _CEILING_SECONDS
    )


async def address_ceiling(request: Request) -> int | None:
    """The same for a request that proved no identity, counted per address."""
    return await get_store().hit(
        f"ip:{_client_ip(request)}", settings.rate_limit_ip_per_minute, _CEILING_SECONDS
    )


async def charge_token_user(request: Request, user_id: object) -> None:
    """The agent API's share of the ceiling, once its token is verified."""
    request.state.ceiling_charged = True
    wait = await user_ceiling(user_id)
    if wait is not None:
        raise _too_many(wait)


async def charge_bad_token(request: Request) -> None:
    """And for a request there with no valid token."""
    request.state.ceiling_charged = True
    wait = await address_ceiling(request)
    if wait is not None:
        raise _too_many(wait)


# Probes, and the token refresh: the web client drops its tokens when a refresh
# fails, so a 429 there would sign the user out.
_UNLIMITED_PATHS = frozenset({"/health", "/version", "/auth/jwt/refresh"})
# An API token can only be verified in the database (app/auth/agent.py).
_AGENT_PREFIX = "/v1/agent/"


class RequestCeilingMiddleware:
    """A generous limit over every request, as flood protection.

    Pure ASGI, so streamed downloads pass through untouched. A valid access
    token counts against its user (signature and expiry only, no database);
    anything else, a made-up token included, against the address.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in _UNLIMITED_PATHS:
            await self.app(scope, receive, send)
            return
        if scope["path"].startswith(_AGENT_PREFIX):
            await self._agent_request(scope, receive, send)
            return

        request = Request(scope)
        claims = bearer_claims(request.headers.get("authorization", ""))
        if claims is not None:
            wait = await user_ceiling(claims.user_id)
        else:
            wait = await address_ceiling(request)
        if wait is None:
            await self.app(scope, receive, send)
            return

        await _too_many_response(wait)(scope, receive, send)

    async def _agent_request(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Left to `current_token_user`, which alone can verify the token.

        An unknown path, a wrong method or an unreadable body is answered without
        it ever running: those are counted against the address here, as the
        response starts.
        """
        state = scope.setdefault("state", {})
        replaced = False

        async def charge(message: Message) -> None:
            nonlocal replaced
            if message["type"] == "http.response.start" and not state.get("ceiling_charged"):
                wait = await address_ceiling(Request(scope))
                if wait is not None:
                    replaced = True
                    await _too_many_response(wait)(scope, receive, send)
            if not replaced:
                await send(message)

        await self.app(scope, receive, charge)


def _network(ip: str) -> str:
    """What one client holds: an IPv4 address, or an IPv6 /64."""
    try:
        address = ip_address(ip)
    except ValueError:
        return ip
    if not isinstance(address, IPv6Address):
        return ip
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(ip_network((address, 64), strict=False))


def _has_body(headers: Headers) -> bool:
    return "transfer-encoding" in headers or headers.get("content-length", "0") != "0"


class InFlightCeilingMiddleware:
    """At most so many unfinished requests per client (#628).

    uvicorn's --limit-concurrency counts every client's connections together, and
    a body that is never finished holds one, so without this one client could
    fill it and have everyone else, the probes included, answered 503. A valid
    access token counts against its user (signature and expiry only, so a
    signed-out token still counts against the same user), anything else against
    the address. No path is exempt: any route that reads a body can be held open.
    Counted in this process, as the connections are.

    A refusal, and any answer given before the body has arrived, also closes the
    connection, which the unsent rest would otherwise keep open.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._open: Counter[str] = Counter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        claims = bearer_claims(request.headers.get("authorization", ""))
        if claims is not None:
            key = f"user:{claims.user_id}"
            limit = settings.rate_limit_user_in_flight
        else:
            key = f"ip:{_network(_client_ip(request))}"
            limit = settings.rate_limit_ip_in_flight
        if self._open[key] >= limit:
            refusal = _too_many_response(1)
            refusal.headers["Connection"] = "close"
            await refusal(scope, receive, send)
            return

        unread = _has_body(request.headers)

        async def watched_receive() -> Message:
            nonlocal unread
            message = await receive()
            if message["type"] == "http.request" and not message.get("more_body", False):
                unread = False
            return message

        async def closing_send(message: Message) -> None:
            if message["type"] == "http.response.start" and unread:
                MutableHeaders(scope=message)["Connection"] = "close"
            await send(message)

        self._open[key] += 1
        try:
            await self.app(scope, watched_receive, closing_send)
        finally:
            self._open[key] -= 1
            if not self._open[key]:
                del self._open[key]
