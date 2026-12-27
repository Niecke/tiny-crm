"""The request body limit on every route (app/body_limit.py, #603).

The first tests run a small app behind the middleware, so they need no database;
the rest check the real app and its upload routes.
"""

import logging
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import uuid4

import pytest
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.routing import iter_route_contexts
from fastapi_users.jwt import generate_jwt
from httpx2 import ASGITransport, AsyncClient, Response
from starlette.types import Message, Receive, Scope, Send

from app.auth.sessions import ACCESS_TOKEN_AUDIENCE
from app.body_limit import DEFAULT_MAX_BODY_BYTES, BodyLimitMiddleware, max_body
from app.business_cards import MAX_IMAGE_BYTES
from app.config import settings
from app.main import app as main_app
from app.routers.contacts import MAX_IMPORT_BYTES as MAX_VCARD_BYTES
from app.routers.deals import MAX_IMPORT_BYTES as MAX_CSV_BYTES
from tests.conftest import Account
from tests.test_documents import FakeStore, object_store  # noqa: F401

MB = 1024 * 1024
RAISED = 3 * MB
TOO_LARGE = {"detail": "Request body exceeds 2 MB limit"}


def urlencoded(head: bytes, size: int) -> bytes:
    """`head` padded to `size` bytes with further fields. Starlette refuses one
    urlencoded field over 1 MiB by itself, so a large form has to be many."""
    field = b"&pad=" + b"x" * (MB // 2)
    # Cut to size: a last field that ends early is still a field.
    return (head + field * (size // len(field) + 1))[:size]


async def chunks(body: bytes) -> AsyncIterator[bytes]:
    for start in range(0, len(body), MB):
        yield body[start : start + MB]


def _make_app() -> FastAPI:
    app = FastAPI()

    @app.post("/raw")
    async def raw(request: Request) -> int:
        return len(await request.body())

    @app.post("/json")
    async def json_body(body: dict[str, str]) -> int:
        return len(body["a"])

    @app.post("/form")
    async def form(a: Annotated[str, Form()]) -> int:
        return len(a)

    @app.post("/file")
    async def file(file: UploadFile) -> int:
        return file.size or 0

    @app.post("/raised")
    @max_body(RAISED, "Too big for this one")
    async def raised(request: Request) -> int:
        return len(await request.body())

    @app.post("/open")
    @max_body(RAISED, needs_token=False)
    async def no_token_needed(request: Request) -> int:
        return len(await request.body())

    app.add_middleware(BodyLimitMiddleware)
    return app


@pytest.fixture
async def small() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=_make_app()), base_url="http://test"
    ) as client:
        yield client


async def _post(
    client: AsyncClient, path: str, body: bytes, chunked: bool, kind: str, **headers: str
) -> Response:
    return await client.post(
        path,
        content=chunks(body) if chunked else body,
        headers={"Content-Type": kind, **headers},
    )


def _bearer(lifetime_seconds: int = 60) -> str:
    """An `Authorization` value with a genuine access token; a negative lifetime
    makes an expired one."""
    token = generate_jwt(
        {"sub": str(uuid4()), "sid": str(uuid4()), "aud": ACCESS_TOKEN_AUDIENCE},
        settings.jwt_secret,
        lifetime_seconds,
    )
    return f"Bearer {token}"


NO_VALID_TOKEN = {
    "none": {},
    "made-up": {"Authorization": "Bearer made-up"},
    "expired": {"Authorization": _bearer(-60)},
}


def _body_of(kind: str, size: int) -> tuple[str, bytes, str]:
    """A valid body of exactly `size` bytes, its path and its content type."""
    path, content_type, head, tail = {
        "raw": ("/raw", "application/octet-stream", b"", b""),
        "json": ("/json", "application/json", b'{"a": "', b'"}'),
        "urlencoded": ("/form", "application/x-www-form-urlencoded", b"a=", b""),
        "multipart": (
            "/file",
            "multipart/form-data; boundary=b",
            b'--b\r\nContent-Disposition: form-data; name="file"; filename="f"\r\n\r\n',
            b"\r\n--b--\r\n",
        ),
    }[kind]
    if kind == "urlencoded":
        return path, urlencoded(head + b"x", size), content_type
    return path, head + b"x" * (size - len(head) - len(tail)) + tail, content_type


@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
@pytest.mark.parametrize("kind", ["raw", "json", "urlencoded", "multipart"])
async def test_exactly_the_limit_is_accepted_and_one_byte_more_is_not(
    small: AsyncClient, kind: str, chunked: bool
) -> None:
    path, body, content_type = _body_of(kind, DEFAULT_MAX_BODY_BYTES)
    response = await _post(small, path, body, chunked, content_type)
    assert response.status_code == 200, response.text

    path, body, content_type = _body_of(kind, DEFAULT_MAX_BODY_BYTES + 1)
    response = await _post(small, path, body, chunked, content_type)
    assert response.status_code == 413, response.text
    assert response.json() == TOO_LARGE


@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
async def test_a_route_can_raise_its_limit(small: AsyncClient, chunked: bool) -> None:
    auth = {"Authorization": _bearer()}
    response = await _post(small, "/raised", b"x" * RAISED, chunked, "text/plain", **auth)
    assert response.json() == RAISED

    response = await _post(small, "/raised", b"x" * (RAISED + 1), chunked, "text/plain", **auth)
    assert response.status_code == 413
    assert response.json() == {"detail": "Too big for this one"}


@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
@pytest.mark.parametrize("headers", NO_VALID_TOKEN.values(), ids=NO_VALID_TOKEN.keys())
async def test_a_raised_limit_needs_a_valid_token(
    small: AsyncClient, headers: dict[str, str], chunked: bool
) -> None:
    body = b"x" * DEFAULT_MAX_BODY_BYTES
    response = await _post(small, "/raised", body, chunked, "text/plain", **headers)
    assert response.json() == DEFAULT_MAX_BODY_BYTES

    response = await _post(small, "/raised", b"x" * RAISED, chunked, "text/plain", **headers)
    assert response.status_code == 401, response.text


@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
async def test_a_route_can_raise_its_limit_without_a_token(
    small: AsyncClient, chunked: bool
) -> None:
    response = await _post(small, "/open", b"x" * RAISED, chunked, "text/plain")
    assert response.json() == RAISED


async def _read_counting(
    headers: list[tuple[bytes, bytes]], endpoint: object = None, status: int = 413
) -> int:
    """How many messages of an endless body are read before it is refused."""
    calls = 0

    async def receive() -> Message:
        nonlocal calls
        calls += 1
        return {"type": "http.request", "body": b"x" * MB, "more_body": True}

    async def send(message: Message) -> None:
        pass

    async def read_it_all(scope: Scope, receive: Receive, send: Send) -> None:
        while (await receive())["more_body"]:
            pass

    with pytest.raises(HTTPException) as refused:
        scope = {"type": "http", "headers": headers, "endpoint": endpoint}
        await BodyLimitMiddleware(read_it_all)(scope, receive, send)
    assert refused.value.status_code == status
    return calls


async def test_an_oversized_declared_length_is_refused_before_anything_is_read() -> None:
    length = str(DEFAULT_MAX_BODY_BYTES + 1).encode()
    assert await _read_counting([(b"content-length", length)]) == 0


async def test_reading_stops_at_the_message_that_crosses_the_limit() -> None:
    # Two messages of 1 MiB are the limit; the third crosses it.
    assert await _read_counting([]) == 3


@max_body(25 * MB)
def _raised_endpoint() -> None:
    pass


async def test_without_a_token_a_raised_route_reads_no_more_than_the_default() -> None:
    length = str(DEFAULT_MAX_BODY_BYTES + 1).encode()
    declared = [(b"content-length", length)]
    assert await _read_counting(declared, _raised_endpoint, 401) == 0
    assert await _read_counting([], _raised_endpoint, 401) == 3


# --- the real app -------------------------------------------------------------


@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
async def test_an_oversized_body_is_refused_before_it_is_parsed(
    client: AsyncClient, alice: Account, chunked: bool
) -> None:
    # Not JSON: parsing it would answer 422.
    body = b"x" * (DEFAULT_MAX_BODY_BYTES + 1)

    response = await client.post(
        "/contacts/",
        content=chunks(body) if chunked else body,
        headers={**alice.headers, "Content-Type": "application/json"},
    )

    assert response.status_code == 413, response.text
    assert response.json() == TOO_LARGE
    listed = await client.get("/contacts/", headers=alice.headers)
    assert listed.json()["total"] == 0


@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
async def test_an_oversized_login_form_is_refused(client: AsyncClient, chunked: bool) -> None:
    body = urlencoded(b"username=a&password=b", DEFAULT_MAX_BODY_BYTES + 1)
    response = await _post(
        client, "/auth/jwt/login", body, chunked, "application/x-www-form-urlencoded"
    )
    assert response.status_code == 413, response.text


async def test_a_413_has_cors_headers_and_an_access_line(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.access")

    response = await client.post(
        "/auth/jwt/login",
        content=b"x" * (DEFAULT_MAX_BODY_BYTES + 1),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": settings.cors_origins[0],
        },
    )

    assert response.status_code == 413
    assert "access-control-allow-origin" in response.headers
    [line] = [r for r in caplog.records if r.name == "app.access"]
    assert line.getMessage() == "POST /auth/jwt/login 413"


# --- uploads ------------------------------------------------------------------

_MISSING = "00000000-0000-0000-0000-000000000000"

# (method, path in the schema) → the file field, and the route's limit.
UPLOADS = {
    ("post", "/documents/"): ("file", 25 * MB + DEFAULT_MAX_BODY_BYTES),
    ("put", "/documents/{document_id}/content"): ("file", 25 * MB + DEFAULT_MAX_BODY_BYTES),
    ("post", "/contacts/import/vcard"): ("file", MAX_VCARD_BYTES + DEFAULT_MAX_BODY_BYTES),
    ("post", "/deals/import"): ("file", MAX_CSV_BYTES + DEFAULT_MAX_BODY_BYTES),
    ("post", "/business-cards/scan"): ("front", 2 * MAX_IMAGE_BYTES + DEFAULT_MAX_BODY_BYTES),
    ("post", "/business-cards/import"): ("front", 2 * MAX_IMAGE_BYTES + DEFAULT_MAX_BODY_BYTES),
}


def test_every_upload_route_is_covered_here() -> None:
    """A new upload route gets the 2 MiB default unless it is given a limit:
    add `@max_body` to it, and it to UPLOADS."""
    uploads = {
        (method, path)
        for path, operations in main_app.openapi()["paths"].items()
        for method, operation in operations.items()
        if "multipart/form-data" in operation.get("requestBody", {}).get("content", {})
    }
    assert uploads == set(UPLOADS)


async def _upload(
    client: AsyncClient, account: Account, route: tuple[str, str], data: bytes, **headers: str
) -> Response:
    method, path = route
    field, _ = UPLOADS[route]
    return await client.request(
        method,
        path.replace("{document_id}", _MISSING),
        files={field: ("upload.bin", data)},
        data={"title": "Upload"},
        headers={**account.headers, **headers},
    )


@pytest.mark.parametrize("route", UPLOADS, ids=" ".join)
async def test_an_upload_route_takes_more_than_the_default(
    client: AsyncClient,
    alice: Account,
    object_store: FakeStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    route: tuple[str, str],
) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-test")

    response = await _upload(client, alice, route, b"x" * (DEFAULT_MAX_BODY_BYTES + 1))

    # Whatever the route makes of these bytes, it got to see them.
    assert response.status_code != 413, response.text


@pytest.mark.parametrize("route", UPLOADS, ids=" ".join)
async def test_an_upload_route_refuses_more_than_its_limit(
    client: AsyncClient, alice: Account, route: tuple[str, str]
) -> None:
    _, limit = UPLOADS[route]

    response = await _upload(client, alice, route, b"x", **{"Content-Length": str(limit + 1)})

    assert response.status_code == 413, response.text
    assert response.json() != TOO_LARGE


@pytest.mark.parametrize("route", UPLOADS, ids=" ".join)
async def test_an_upload_route_needs_a_token_for_more_than_the_default(
    client: AsyncClient, route: tuple[str, str]
) -> None:
    method, path = route

    response = await client.request(
        method,
        path.replace("{document_id}", _MISSING),
        content=b"x",
        headers={"Content-Length": str(DEFAULT_MAX_BODY_BYTES + 1)},
    )

    assert response.status_code == 401, response.text


def test_no_other_route_has_a_raised_limit() -> None:
    """A raised limit is for files: a JSON body that size would be parsed whole
    in memory. Brevo's webhook is the exception, and the only route that takes
    it without an access token."""
    raised: dict[tuple[str, str], bool] = {}
    for context in iter_route_contexts(main_app.routes):
        limit = getattr(context.endpoint, "max_body", None)
        if limit is not None and limit.max_bytes > DEFAULT_MAX_BODY_BYTES:
            for method in context.methods or ():
                raised[method.lower(), str(context.path)] = limit.needs_token

    webhook = ("post", "/inbound-mail/brevo")
    assert set(raised) == {*UPLOADS, webhook}
    assert [route for route, needs_token in raised.items() if not needs_token] == [webhook]
