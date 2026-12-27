"""Limits on expensive endpoints and the ceiling over every request (#245)."""

import asyncio
import json

import pytest
from httpx2 import AsyncClient, Response
from procrastinate.testing import InMemoryConnector
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.ratelimit import InFlightCeilingMiddleware
from app.routers.auth import REFRESH_COOKIE
from tests.conftest import Account
from tests.test_documents import object_store  # noqa: F401


@pytest.fixture
def small_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "rate_limit_user_per_minute", 3)
    monkeypatch.setattr(settings, "rate_limit_ip_per_minute", 2)


def _assert_limited(response: Response, window: int) -> None:
    assert response.status_code == 429, response.text
    wait = int(response.headers["Retry-After"])
    assert 1 <= wait <= window
    assert response.json() == {"detail": f"Too many requests. Try again in {wait} seconds."}


async def _capture(client: AsyncClient, account: Account) -> Response:
    return await client.post("/captures/", json={"raw": "Jo Doe"}, headers=account.headers)


async def _upload(client: AsyncClient, account: Account) -> Response:
    return await client.post(
        "/documents/",
        data={"title": "Notes", "tags": "[]"},
        files={"file": ("notes.txt", b"hello", "text/plain")},
        headers=account.headers,
    )


@pytest.mark.usefixtures("object_store")
async def test_uploads_and_replacements_share_a_budget(
    client: AsyncClient, alice: Account, bob: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_uploads", 2)
    uploaded = await _upload(client, alice)
    assert uploaded.status_code == 201, uploaded.text
    content = f"/documents/{uploaded.json()['id']}/content"
    file = {"file": ("notes.txt", b"again", "text/plain")}
    replaced = await client.put(content, files=file, headers=alice.headers)
    assert replaced.status_code == 200, replaced.text

    window = settings.rate_limit_window_seconds
    _assert_limited(await client.put(content, files=file, headers=alice.headers), window)
    _assert_limited(await _upload(client, alice), window)
    assert (await _upload(client, bob)).status_code == 201


async def test_captures_are_limited_per_user(
    client: AsyncClient, alice: Account, bob: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_captures", 2)
    for _ in range(2):
        assert (await _capture(client, alice)).status_code == 201

    _assert_limited(await _capture(client, alice), settings.rate_limit_window_seconds)

    assert (await _capture(client, bob)).status_code == 201
    # Reading is not creating.
    assert (await client.get("/captures/", headers=alice.headers)).status_code == 200


# --- business cards (#630) -----------------------------------------------------


@pytest.fixture
async def two_cards(client: AsyncClient, root: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    saved = await client.put(
        "/admin/card-limits",
        json={"scans_per_window": 2, "imports_per_window": 2, "max_waiting_scans": 20},
        headers=root.headers,
    )
    assert saved.status_code == 200, saved.text


async def _scan(client: AsyncClient, account: Account) -> Response:
    return await client.post(
        "/business-cards/scan",
        files={"front": ("front.jpg", b"\xff\xd8\xff card", "image/jpeg")},
        headers=account.headers,
    )


async def _import(client: AsyncClient, account: Account, name: str = "Jo Doe") -> Response:
    card = json.dumps({"contact": {"name": name}})
    return await client.post("/business-cards/import", data={"card": card}, headers=account.headers)


@pytest.mark.usefixtures("two_cards")
async def test_card_scans_are_limited_per_user(
    client: AsyncClient, alice: Account, bob: Account, job_queue: InMemoryConnector
) -> None:
    for _ in range(2):
        assert (await _scan(client, alice)).status_code == 202

    _assert_limited(await _scan(client, alice), settings.rate_limit_window_seconds)

    assert len(job_queue.jobs) == 2
    listed = await client.get("/business-cards/scans", headers=alice.headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 2
    assert (await _scan(client, bob)).status_code == 202


@pytest.mark.usefixtures("two_cards")
async def test_card_imports_are_limited_per_user(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    for _ in range(2):
        assert (await _import(client, alice)).status_code == 201

    _assert_limited(await _import(client, alice, "Refused"), settings.rate_limit_window_seconds)

    contacts = (await client.get("/contacts/", headers=alice.headers)).json()
    assert [c["name"] for c in contacts["items"]] == ["Jo Doe", "Jo Doe"]
    assert (await _import(client, bob)).status_code == 201


@pytest.mark.usefixtures("two_cards")
async def test_card_scans_and_imports_have_their_own_budgets(
    client: AsyncClient, alice: Account
) -> None:
    for _ in range(2):
        assert (await _scan(client, alice)).status_code == 202
    assert (await _scan(client, alice)).status_code == 429

    assert (await _import(client, alice)).status_code == 201


@pytest.mark.usefixtures("two_cards")
async def test_used_up_card_imports_do_not_block_scans(client: AsyncClient, alice: Account) -> None:
    for _ in range(2):
        assert (await _import(client, alice)).status_code == 201
    assert (await _import(client, alice)).status_code == 429

    assert (await _scan(client, alice)).status_code == 202


# --- the general ceiling ------------------------------------------------------


@pytest.mark.usefixtures("small_ceiling")
async def test_each_user_has_a_ceiling(client: AsyncClient, alice: Account, bob: Account) -> None:
    for _ in range(3):
        assert (await client.get("/users/me", headers=alice.headers)).status_code == 200

    _assert_limited(await client.get("/users/me", headers=alice.headers), 60)
    assert (await client.get("/users/me", headers=bob.headers)).status_code == 200


@pytest.mark.usefixtures("small_ceiling")
async def test_an_address_has_a_ceiling(client: AsyncClient) -> None:
    for _ in range(2):
        assert (await client.get("/users/me")).status_code == 401

    _assert_limited(await client.get("/users/me"), 60)


@pytest.mark.usefixtures("small_ceiling")
async def test_a_made_up_token_counts_against_the_address(client: AsyncClient) -> None:
    for n in range(2):
        response = await client.get("/users/me", headers={"Authorization": f"Bearer made-up-{n}"})
        assert response.status_code == 401

    _assert_limited(await client.get("/users/me", headers={"Authorization": "Bearer x"}), 60)


@pytest.mark.usefixtures("small_ceiling")
async def test_the_429_carries_cors_headers(client: AsyncClient) -> None:
    origin = {"Origin": "https://app.example.com"}
    for _ in range(2):
        await client.get("/users/me", headers=origin)

    response = await client.get("/users/me", headers=origin)

    _assert_limited(response, 60)
    assert "access-control-allow-origin" in response.headers


@pytest.mark.usefixtures("small_ceiling")
async def test_probes_and_the_refresh_are_never_limited(
    client: AsyncClient, alice: Account
) -> None:
    for _ in range(3):
        await client.get("/users/me")
    assert (await client.get("/users/me")).status_code == 429

    for _ in range(3):
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/version")).status_code == 200
    token = alice.refresh_token
    for _ in range(3):
        client.cookies.clear()
        response = await client.post(
            "/auth/jwt/refresh", headers={"Cookie": f"{REFRESH_COOKIE}={token}"}
        )
        assert response.status_code == 200
        token = response.cookies[REFRESH_COOKIE]


# --- the agent API ------------------------------------------------------------


@pytest.mark.usefixtures("small_ceiling")
async def test_an_agent_token_counts_against_its_user(client: AsyncClient, alice: Account) -> None:
    created = await client.post(
        "/users/me/api-tokens/",
        json={"name": "agent"},
        headers=alice.headers,
    )
    assert created.status_code == 201, created.text
    agent = {"X-API-Key": created.json()["token"]}

    # Creating the token was the first of the user's three.
    for _ in range(2):
        response = await client.get("/v1/agent/tasks/today", headers=agent)
        assert response.status_code == 200, response.text

    _assert_limited(await client.get("/v1/agent/tasks/today", headers=agent), 60)


@pytest.mark.usefixtures("small_ceiling")
async def test_a_bad_agent_token_counts_against_the_address(client: AsyncClient) -> None:
    bad = {"X-API-Key": "tc_live_nope"}
    for _ in range(2):
        assert (await client.get("/v1/agent/tasks/today", headers=bad)).status_code == 401

    _assert_limited(await client.get("/v1/agent/tasks/today", headers=bad), 60)


@pytest.mark.usefixtures("small_ceiling")
@pytest.mark.parametrize(
    ("method", "path", "content", "expected"),
    [
        ("GET", "/v1/agent/nope", None, 404),
        ("POST", "/v1/agent/search", None, 405),
        ("POST", "/v1/agent/proposals", "{", 422),
    ],
)
async def test_agent_requests_that_skip_the_token_check_count_against_the_address(
    client: AsyncClient, method: str, path: str, content: str | None, expected: int
) -> None:
    async def send() -> Response:
        return await client.request(
            method, path, content=content, headers={"Content-Type": "application/json"}
        )

    for _ in range(2):
        assert (await send()).status_code == expected

    _assert_limited(await send(), 60)


class _Held:
    """An app that answers only when told to, without reading the body."""

    def __init__(self) -> None:
        self.entered = 0
        self.release = asyncio.Event()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.entered += 1
        await self.release.wait()
        await PlainTextResponse("ok")(scope, receive, send)


async def _call(
    app: ASGIApp, ip: str, headers: dict[str, str] | None = None
) -> tuple[int, Headers]:
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": True}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/auth/jwt/refresh",
        "query_string": b"",
        "client": (ip, 1234),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    }
    await app(scope, receive, send)
    return sent[0]["status"], Headers(raw=sent[0]["headers"])


@pytest.mark.parametrize(
    ("first", "same", "other"),
    [
        ("192.0.2.1", "192.0.2.1", "192.0.2.2"),
        ("2001:db8::1", "2001:db8::ffff:2", "2001:db8:0:1::1"),
        ("::ffff:192.0.2.1", "192.0.2.1", "::ffff:192.0.2.2"),
    ],
)
async def test_one_address_can_hold_only_so_many_unfinished_requests(
    first: str, same: str, other: str, alice: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_ip_in_flight", 2)
    held = _Held()
    app = InFlightCeilingMiddleware(held)
    waiting = [asyncio.create_task(_call(app, first)) for _ in range(2)]
    await asyncio.sleep(0)

    status, headers = await _call(app, same)
    assert (status, headers["connection"], headers["retry-after"]) == (429, "close", "1")

    # Another address, and a signed-in user behind the same one, are not held up.
    others = [
        asyncio.create_task(_call(app, other)),
        asyncio.create_task(_call(app, first, alice.headers)),
    ]
    await asyncio.sleep(0)
    assert held.entered == 4
    held.release.set()
    assert [status for status, _ in await asyncio.gather(*waiting, *others)] == [200] * 4

    # Finished requests give their places back.
    assert (await _call(app, first))[0] == 200


async def test_one_user_can_hold_only_so_many_unfinished_requests(
    alice: Account, bob: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_user_in_flight", 2)
    held = _Held()
    app = InFlightCeilingMiddleware(held)
    waiting = [asyncio.create_task(_call(app, "192.0.2.1", alice.headers)) for _ in range(2)]
    await asyncio.sleep(0)

    # The same user from another address is still the same user.
    status, headers = await _call(app, "192.0.2.2", alice.headers)
    assert (status, headers["connection"]) == (429, "close")

    others = [
        asyncio.create_task(_call(app, "192.0.2.1", bob.headers)),
        asyncio.create_task(_call(app, "192.0.2.1")),
    ]
    await asyncio.sleep(0)
    assert held.entered == 4
    held.release.set()
    assert [status for status, _ in await asyncio.gather(*waiting, *others)] == [200] * 4
    assert (await _call(app, "192.0.2.1", alice.headers))[0] == 200


async def test_a_cancelled_request_gives_its_place_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "rate_limit_ip_in_flight", 1)
    held = _Held()
    app = InFlightCeilingMiddleware(held)
    task = asyncio.create_task(_call(app, "192.0.2.1"))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    held.release.set()
    assert (await _call(app, "192.0.2.1"))[0] == 200


@pytest.mark.parametrize(
    ("headers", "closed"),
    [
        ({"Content-Length": "1000"}, True),
        ({"Transfer-Encoding": "chunked"}, True),
        ({"Content-Length": "0"}, False),
        ({}, False),
    ],
)
async def test_an_answer_before_the_body_has_arrived_closes_the_connection(
    headers: dict[str, str], closed: bool
) -> None:
    held = _Held()
    held.release.set()

    _, answered = await _call(InFlightCeilingMiddleware(held), "192.0.2.1", headers)

    assert ("connection" in answered) is closed


async def test_the_app_caps_unfinished_requests(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_ip_in_flight", 0)
    assert (await client.get("/health")).status_code == 429
    # A preflight too, which CORS would otherwise answer before it is counted.
    preflight = await client.options(
        "/health",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert preflight.status_code == 429
