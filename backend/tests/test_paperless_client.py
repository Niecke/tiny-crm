"""The Paperless client (app/paperless_client.py) against a mocked transport:
what it sends, and how Paperless' answers become errors the job can act on."""

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx2
import pytest

from app.paperless_client import (
    HttpPaperlessClient,
    PaperlessError,
    PaperlessTask,
    PermanentPaperlessError,
    TransientPaperlessError,
    UncertainUploadError,
    get_paperless_client,
)

TOKEN = "s3cret-token"
Handler = Callable[[httpx2.Request], httpx2.Response]


def _client(handler: Handler) -> HttpPaperlessClient:
    return HttpPaperlessClient(
        "http://paperless.paperless.svc:8000/",
        TOKEN,
        "https://paperless.example.com",
        transport=httpx2.MockTransport(handler),
    )


async def _upload(client: HttpPaperlessClient, correspondent: int | None = 7) -> str:
    return await client.upload(
        content=b"%PDF-1.7 bytes",
        filename="Contract.pdf",
        content_type="application/pdf",
        title="Contract",
        created=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
        correspondent=correspondent,
        tags=[3],
    )


async def test_every_request_carries_the_token_version_and_public_host() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"results": []})

    assert await _client(handler).find_by_checksum("abc") is None

    [request] = seen
    assert request.headers["Authorization"] == f"Token {TOKEN}"
    assert request.headers["Accept"] == "application/json; version=10"
    assert request.headers.get_list("Host") == ["paperless.example.com"]
    assert str(request.url) == (
        "http://paperless.paperless.svc:8000/api/documents/?checksum__iexact=abc"
    )


async def test_a_known_checksum_names_the_document() -> None:
    client = _client(lambda r: httpx2.Response(200, json={"results": [{"id": 42}]}))

    assert await client.find_by_checksum("abc") == 42


async def test_the_upload_sends_the_file_and_its_metadata() -> None:
    bodies: list[bytes] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/documents/post_document/"
        assert request.headers["content-type"].startswith("multipart/form-data")
        bodies.append(request.read())
        return httpx2.Response(200, json="task-uuid")

    assert await _upload(_client(handler)) == "task-uuid"

    body = bodies[0].decode()
    assert 'name="document"; filename="Contract.pdf"' in body
    assert "%PDF-1.7 bytes" in body
    for name, value in (
        ("title", "Contract"),
        ("created", "2026-12-01T09:30:00+00:00"),
        ("correspondent", "7"),
        ("tags", "3"),
    ):
        assert f'name="{name}"\r\n\r\n{value}\r\n' in body


async def test_without_a_correspondent_the_field_is_left_out() -> None:
    bodies: list[bytes] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(request.read())
        return httpx2.Response(200, json="task-uuid")

    await _upload(_client(handler), correspondent=None)

    assert b'name="correspondent"' not in bodies[0]


@pytest.mark.parametrize("kind", ["tag", "correspondent"])
async def test_an_existing_name_is_found_with_the_exact_spelling_preferred(kind: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        assert request.url.path == f"/api/{kind}s/"
        assert request.url.params["name__iexact"] == "Acme"
        return httpx2.Response(
            200, json={"results": [{"id": 1, "name": "ACME"}, {"id": 2, "name": "Acme"}]}
        )

    client = _client(handler)
    ensure = client.ensure_tag if kind == "tag" else client.ensure_correspondent

    assert await ensure("Acme") == 2


@pytest.mark.parametrize("kind", ["tag", "correspondent"])
async def test_a_missing_name_is_created_without_matching(kind: str) -> None:
    created: list[object] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, json={"results": []})
        created.append(json.loads(request.read()))
        return httpx2.Response(201, json={"id": 9})

    client = _client(handler)
    ensure = client.ensure_tag if kind == "tag" else client.ensure_correspondent

    assert await ensure("Acme") == 9
    assert created == [{"name": "Acme", "matching_algorithm": 0}]


async def test_a_long_name_is_cut_before_the_lookup_and_the_create() -> None:
    names: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            names.append(request.url.params["name__iexact"])
            return httpx2.Response(200, json={"results": []})
        names.append(json.loads(request.read())["name"])
        return httpx2.Response(201, json={"id": 9})

    await _client(handler).ensure_correspondent("x" * 200)

    assert names == ["x" * 128, "x" * 128]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"results": []}, None),
        ({"results": [{"status": "started"}]}, PaperlessTask("started", None)),
        (
            {"results": [{"status": "success", "related_document_ids": [12]}]},
            PaperlessTask("success", 12),
        ),
    ],
)
async def test_a_task_is_read_from_the_paginated_list(
    body: dict[str, object], expected: PaperlessTask | None
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.params["task_id"] == "task-uuid"
        return httpx2.Response(200, json=body)

    assert await _client(handler).task("task-uuid") == expected


def _raising(error: type[httpx2.HTTPError]) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error(f"trouble with {TOKEN}")

    return handler


def _answering(status: int) -> Handler:
    return lambda r: httpx2.Response(status, text=f"body echoing {TOKEN}")


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (_raising(httpx2.ConnectError), TransientPaperlessError),
        (_raising(httpx2.ReadTimeout), TransientPaperlessError),
        (_answering(429), TransientPaperlessError),
        (_answering(503), TransientPaperlessError),
        (_answering(401), PermanentPaperlessError),
        (_answering(403), PermanentPaperlessError),
        (_answering(302), PermanentPaperlessError),
        (_answering(200), PermanentPaperlessError),
    ],
)
async def test_a_failed_call_says_whether_trying_again_helps(
    handler: Handler, expected: type[PaperlessError]
) -> None:
    with pytest.raises(expected) as raised:
        await _client(handler).find_by_checksum("abc")

    assert TOKEN not in str(raised.value)


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (_raising(httpx2.ConnectError), TransientPaperlessError),
        (_raising(httpx2.ConnectTimeout), TransientPaperlessError),
        (_answering(429), TransientPaperlessError),
        # Connected: the file may be there.
        (_raising(httpx2.ReadTimeout), UncertainUploadError),
        (_raising(httpx2.WriteError), UncertainUploadError),
        (_answering(500), UncertainUploadError),
        (_answering(502), UncertainUploadError),
        (_answering(200), UncertainUploadError),
        (_answering(400), PermanentPaperlessError),
        (_answering(403), PermanentPaperlessError),
    ],
)
async def test_a_failed_upload_says_whether_the_file_may_have_arrived(
    handler: Handler, expected: type[PaperlessError]
) -> None:
    with pytest.raises(expected) as raised:
        await _upload(_client(handler))

    assert type(raised.value) is expected
    assert TOKEN not in str(raised.value)


async def test_a_refused_file_is_named_as_such() -> None:
    with pytest.raises(PermanentPaperlessError, match="does not accept this file"):
        await _upload(_client(_answering(400)))


CALLS: list[tuple[str, Callable[[HttpPaperlessClient], Awaitable[object]]]] = [
    ("the duplicate check", lambda c: c.find_by_checksum("abc")),
    ("the tag lookup", lambda c: c.ensure_tag("Acme")),
    ("the correspondent lookup", lambda c: c.ensure_correspondent("Acme")),
    ("the task lookup", lambda c: c.task("task-uuid")),
    ("the upload", _upload),
]


@pytest.mark.parametrize(("name", "call"), CALLS, ids=[name for name, _ in CALLS])
@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_call_names_the_cause(
    status: int, name: str, call: Callable[[HttpPaperlessClient], Awaitable[object]]
) -> None:
    expected = {
        401: "Paperless refused the token (401)",
        403: f"The Paperless user lacks a permission for {name} (403): "
        "see deploy/README.md, Turning on Paperless",
    }[status]

    with pytest.raises(PermanentPaperlessError) as raised:
        await call(_client(_answering(status)))

    assert str(raised.value) == expected
    assert TOKEN not in str(raised.value)


async def test_a_refused_create_names_the_create() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, json={"results": []})
        return httpx2.Response(403)

    with pytest.raises(PermanentPaperlessError, match=r"for creating the tag \(403\)"):
        await _client(handler).ensure_tag("Acme")


async def test_another_refusal_names_the_call_and_the_status() -> None:
    with pytest.raises(PermanentPaperlessError) as raised:
        await _client(_answering(404)).find_by_checksum("abc")

    assert str(raised.value) == "Paperless answered HTTP 404 to the duplicate check"


def test_there_is_no_client_without_the_settings() -> None:
    assert get_paperless_client() is None


async def test_check_sends_nothing_that_creates_and_passes_with_every_permission() -> None:
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, request.url.path, request.content))
        return httpx2.Response(200 if request.method == "GET" else 415, json={})

    await _client(handler).check()

    assert len(seen) == 7
    assert {body for method, _, body in seen if method == "POST"} == {b"{}"}


@pytest.mark.parametrize(
    ("method", "path", "permission"),
    [
        ("GET", "/api/documents/", "view Document"),
        ("POST", "/api/documents/post_document/", "add Document"),
        ("POST", "/api/correspondents/", "add Correspondent"),
    ],
)
async def test_check_names_the_missing_permission(method: str, path: str, permission: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if (request.method, request.url.path) == (method, path):
            return httpx2.Response(403)
        return httpx2.Response(200 if request.method == "GET" else 400, json={})

    with pytest.raises(PermanentPaperlessError, match=f"no permission to {permission}$"):
        await _client(handler).check()


async def test_a_file_too_large_is_about_that_file() -> None:
    client = _client(lambda request: httpx2.Response(413))

    with pytest.raises(PermanentPaperlessError) as caught:
        await client.upload(
            content=b"x",
            filename="a.pdf",
            content_type="application/pdf",
            title="a",
            created=datetime(2026, 1, 1, tzinfo=UTC),
            correspondent=None,
            tags=[],
        )

    assert caught.value.about_one_file
