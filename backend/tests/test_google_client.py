"""The People API client (app/google_client.py) against a mocked transport:
what it sends, and how Google's answers become errors the sync can act on."""

import base64
import json
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from app.google_client import (
    GMAIL_SCOPE,
    GMAIL_SEND_SCOPE,
    EtagMismatch,
    GoogleApiError,
    GoogleAuthError,
    GoogleError,
    HttpPeopleClient,
    SyncTokenExpired,
)
from app.google_mapping import UPDATE_PERSON_FIELDS

Handler = Callable[[httpx2.Request], httpx2.Response]


def _client(handler: Handler) -> HttpPeopleClient:
    return HttpPeopleClient(
        "client-id",
        "client-secret",
        "https://crm.example.com/api/google/callback",
        transport=httpx2.MockTransport(handler),
        backoff_seconds=0,
    )


def _error(status: int, reason: str) -> httpx2.Response:
    return httpx2.Response(
        status,
        json={
            "error": {
                "code": status,
                "message": "Contact data that must not be echoed: Ada Lovelace",
                "status": "FAILED_PRECONDITION",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}
                ],
            }
        },
    )


def test_the_consent_url_asks_for_offline_contacts_access() -> None:
    url = _client(lambda r: httpx2.Response(500)).authorization_url("the-state", mail=False)

    query = parse_qs(urlsplit(url).query)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert "https://www.googleapis.com/auth/contacts" in query["scope"][0].split()
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert query["state"] == ["the-state"]
    assert query["redirect_uri"] == ["https://crm.example.com/api/google/callback"]
    assert GMAIL_SCOPE not in query["scope"][0].split()


def test_the_consent_url_adds_gmail_only_when_asked() -> None:
    url = _client(lambda r: httpx2.Response(500)).authorization_url("the-state", mail=True)

    query = parse_qs(urlsplit(url).query)
    assert set(query["scope"][0].split()) >= {
        "https://www.googleapis.com/auth/contacts",
        GMAIL_SCOPE,
    }
    assert query["include_granted_scopes"] == ["true"]
    assert "login_hint" not in query


def test_the_consent_url_adds_sending_only_when_asked() -> None:
    client = _client(lambda r: httpx2.Response(500))

    def scopes(url: str) -> set[str]:
        return set(parse_qs(urlsplit(url).query)["scope"][0].split())

    assert GMAIL_SEND_SCOPE not in scopes(client.authorization_url("s", mail=False))
    assert GMAIL_SEND_SCOPE not in scopes(client.authorization_url("s", mail=True))
    sending = scopes(client.authorization_url("s", mail=False, send=True))
    assert GMAIL_SEND_SCOPE in sending
    assert GMAIL_SCOPE not in sending


def test_the_consent_url_can_name_the_account() -> None:
    client = _client(lambda r: httpx2.Response(500))
    url = client.authorization_url("the-state", mail=True, login_hint="me@example.com")

    assert parse_qs(urlsplit(url).query)["login_hint"] == ["me@example.com"]


async def test_the_code_exchange_reads_the_address_from_the_id_token() -> None:
    claims = base64.urlsafe_b64encode(json.dumps({"email": "ada@gmail.example"}).encode())
    id_token = f"header.{claims.decode().rstrip('=')}.signature"

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert parse_qs(request.content.decode())["grant_type"] == ["authorization_code"]
        return httpx2.Response(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "id_token": id_token,
                "scope": "openid https://www.googleapis.com/auth/contacts",
            },
        )

    granted = await _client(handler).exchange_code("code")

    assert (granted.access_token, granted.refresh_token, granted.email) == (
        "a",
        "r",
        "ada@gmail.example",
    )
    assert granted.scopes == {"openid", "https://www.googleapis.com/auth/contacts"}


async def test_an_invalid_grant_is_an_auth_error() -> None:
    client = _client(
        lambda r: httpx2.Response(400, json={"error": "invalid_grant", "error_description": "x"})
    )

    with pytest.raises(GoogleAuthError, match="reconnect Google"):
        await client.refresh("revoked")


async def test_rate_limits_and_server_errors_are_retried() -> None:
    answers = [httpx2.Response(429), httpx2.Response(503), httpx2.Response(200, json={})]
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.path)
        return answers.pop(0)

    connections = await _client(handler).list_connections("access", None)

    assert len(seen) == 3
    assert connections.people == []


async def test_retrying_gives_up_eventually() -> None:
    with pytest.raises(GoogleApiError) as raised:
        await _client(lambda r: httpx2.Response(503)).list_connections("access", None)

    assert raised.value.status == 503


async def test_an_expired_sync_token_is_recognised_either_way() -> None:
    for answer in (httpx2.Response(410), _error(400, "EXPIRED_SYNC_TOKEN")):

        def handler(request: httpx2.Request, answer: httpx2.Response = answer) -> httpx2.Response:
            return answer

        with pytest.raises(SyncTokenExpired):
            await _client(handler).list_connections("access", "old")


async def test_an_etag_mismatch_is_its_own_error_and_echoes_no_data() -> None:
    client = _client(lambda r: _error(400, "failedPrecondition"))

    with pytest.raises(EtagMismatch) as raised:
        await client.update_contact("access", {"resourceName": "people/c1", "etag": "old"})

    assert "Ada" not in str(raised.value)


async def test_pages_are_followed_and_the_sync_token_kept() -> None:
    pages = {
        None: {"connections": [{"resourceName": "people/c1"}], "nextPageToken": "p2"},
        "p2": {"connections": [{"resourceName": "people/c2"}], "nextSyncToken": "sync-2"},
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        params = parse_qs(request.url.query.decode())
        assert params["requestSyncToken"] == ["true"]
        assert "memberships" in params["personFields"][0]
        return httpx2.Response(200, json=pages[params.get("pageToken", [None])[0]])

    connections = await _client(handler).list_connections("access", None)

    assert [p["resourceName"] for p in connections.people] == ["people/c1", "people/c2"]
    assert connections.next_sync_token == "sync-2"


async def test_updates_go_in_batches_limited_to_the_mapped_fields() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        return httpx2.Response(
            200,
            json={"updateResult": {name: {"person": p} for name, p in body["contacts"].items()}},
        )

    people = [{"resourceName": f"people/c{i}", "etag": "e"} for i in range(450)]
    updated = await _client(handler).update_contacts("access", people)

    assert [len(b["contacts"]) for b in bodies] == [200, 200, 50]  # type: ignore[arg-type]
    assert {b["updateMask"] for b in bodies} == {UPDATE_PERSON_FIELDS}
    assert len(updated) == 450


async def test_a_contact_already_gone_counts_as_deleted() -> None:
    await _client(lambda r: httpx2.Response(404)).delete_contact("access", "people/c1")


async def test_the_label_is_found_before_it_is_created() -> None:
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.method)
        return httpx2.Response(
            200,
            json={
                "contactGroups": [
                    {
                        "resourceName": "contactGroups/myContacts",
                        "name": "myContacts",
                        "groupType": "SYSTEM_CONTACT_GROUP",
                    },
                    {
                        "resourceName": "contactGroups/abc",
                        "name": "tinyCRM",
                        "groupType": "USER_CONTACT_GROUP",
                    },
                ]
            },
        )

    assert await _client(handler).find_or_create_group("access", "tinyCRM") == "contactGroups/abc"
    assert calls == ["GET"]


async def test_a_create_is_not_retried_when_google_may_have_acted_on_it() -> None:
    for answer in (httpx2.Response(503), httpx2.ReadTimeout("lost")):
        seen: list[str] = []

        def handler(
            request: httpx2.Request, answer: httpx2.Response | Exception = answer
        ) -> httpx2.Response:
            seen.append(request.url.path)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with pytest.raises(GoogleError):
            await _client(handler).create_contacts("access", [{"names": []}])
        assert len(seen) == 1


async def test_a_create_is_retried_when_google_certainly_did_not_act() -> None:
    answers: list[httpx2.Response | Exception] = [
        httpx2.ConnectError("refused"),
        httpx2.Response(429),
        httpx2.Response(200, json={"createdPeople": [{"person": {"resourceName": "people/c1"}}]}),
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    created = await _client(handler).create_contacts("access", [{"names": []}])

    assert [p["resourceName"] for p in created] == ["people/c1"]
    assert answers == []
