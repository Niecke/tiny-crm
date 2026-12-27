"""Every router re-implements the same `user_id` ownership check by hand, so
one missed comparison leaks another tenant's data. These tests walk every
owned resource through the same script: Alice creates a row, Bob must not be
able to read, change, delete or even see it, and an anonymous caller gets 401.

New router? Add it to RESOURCES and it is covered.
"""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, BinaryIO

import pytest
from httpx2 import AsyncClient

from app.config import settings
from app.routers import documents
from tests.conftest import Account, create_resource
from tests.fake_google import FakeGoogle, connect_and_confirm
from tests.fake_research import FakeResearch, fake_research, research_key, set_up

__all__ = ["fake_research", "research_key"]

OCCURRED_AT = (datetime.now(UTC) - timedelta(days=1)).isoformat()

Creator = Callable[[AsyncClient, Account], Awaitable[dict[str, Any]]]


@pytest.fixture(autouse=True)
def fake_object_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Documents are one of the resources under test; S3 is not."""
    store: dict[str, bytes] = {}

    async def put_object(key: str, data: bytes, content_type: str) -> None:
        store[key] = bytes(data)

    async def put_object_stream(key: str, fileobj: BinaryIO, content_type: str) -> None:
        fileobj.seek(0)
        store[key] = fileobj.read()

    async def get_object_stream(key: str) -> AsyncIterator[bytes]:
        yield store[key]

    async def delete_object_all_versions(key: str) -> None:
        store.pop(key, None)

    monkeypatch.setattr(documents, "put_object", put_object)
    monkeypatch.setattr(documents, "put_object_stream", put_object_stream)
    monkeypatch.setattr(documents, "get_object_stream", get_object_stream)
    monkeypatch.setattr(documents, "delete_object_all_versions", delete_object_all_versions)


async def _create_document(client: AsyncClient, account: Account) -> dict[str, Any]:
    response = await client.post(
        "/documents/",
        data={"title": "Private notes", "tags": "[]"},
        files={"file": ("notes.txt", b"private\n", "text/plain")},
        headers=account.headers,
    )
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def _json_creator(path: str, payload: dict[str, Any]) -> Creator:
    async def create(client: AsyncClient, account: Account) -> dict[str, Any]:
        return await create_resource(client, account, path, payload)

    return create


@dataclass
class Resource:
    name: str
    path: str
    create: Creator
    update: dict[str, Any]


RESOURCES = [
    Resource(
        "contacts",
        "/contacts/",
        _json_creator("/contacts/", {"name": "Ada Lovelace"}),
        {"name": "Renamed by Bob"},
    ),
    Resource(
        "captures",
        "/captures/",
        _json_creator("/captures/", {"raw": "Ada Lovelace"}),
        {"name": "Renamed by Bob"},
    ),
    Resource(
        "organizations",
        "/organizations/",
        _json_creator("/organizations/", {"name": "Alice's company"}),
        {"name": "Renamed by Bob"},
    ),
    Resource(
        "deals",
        "/deals/",
        _json_creator("/deals/", {"title": "Alice's deal", "fixed_value": "5000.00"}),
        {"title": "Renamed by Bob"},
    ),
    Resource(
        "tasks",
        "/tasks/",
        _json_creator("/tasks/", {"title": "Alice's task"}),
        {"title": "Renamed by Bob"},
    ),
    Resource(
        "projects",
        "/projects/",
        _json_creator("/projects/", {"name": "Alice's project", "start_date": "2026-08-01"}),
        {"name": "Renamed by Bob"},
    ),
    Resource(
        "interactions",
        "/interactions/",
        _json_creator("/interactions/", {"subject": "Alice's call", "occurred_at": OCCURRED_AT}),
        {"subject": "Renamed by Bob"},
    ),
    Resource(
        "watches",
        "/watches/",
        _json_creator(
            "/watches/",
            {
                "name": "Alice's watch",
                "url": "https://example.com/jobs",
                "recurrence_rule": "weekly",
            },
        ),
        {"name": "Renamed by Bob"},
    ),
    Resource(
        "profiles",
        "/profiles/",
        _json_creator("/profiles/", {"name": "Alice's profile", "type": "agency"}),
        {"name": "Renamed by Bob"},
    ),
    Resource("documents", "/documents/", _create_document, {"title": "Renamed by Bob"}),
]

RESOURCE_IDS = [resource.name for resource in RESOURCES]


@pytest.mark.parametrize("resource", RESOURCES, ids=RESOURCE_IDS)
async def test_another_user_cannot_read_the_row(
    resource: Resource, client: AsyncClient, alice: Account, bob: Account
) -> None:
    row = await resource.create(client, alice)

    response = await client.get(f"{resource.path}{row['id']}", headers=bob.headers)

    assert response.status_code == 404


@pytest.mark.parametrize("resource", RESOURCES, ids=RESOURCE_IDS)
async def test_another_user_cannot_change_the_row(
    resource: Resource, client: AsyncClient, alice: Account, bob: Account
) -> None:
    row = await resource.create(client, alice)

    response = await client.patch(
        f"{resource.path}{row['id']}", json=resource.update, headers=bob.headers
    )

    assert response.status_code == 404
    # And the row is untouched.
    still_there = await client.get(f"{resource.path}{row['id']}", headers=alice.headers)
    assert still_there.status_code == 200
    for field, value in resource.update.items():
        assert still_there.json()[field] != value


@pytest.mark.parametrize("resource", RESOURCES, ids=RESOURCE_IDS)
async def test_another_user_cannot_delete_the_row(
    resource: Resource, client: AsyncClient, alice: Account, bob: Account
) -> None:
    row = await resource.create(client, alice)

    response = await client.delete(f"{resource.path}{row['id']}", headers=bob.headers)

    assert response.status_code == 404
    assert (
        await client.get(f"{resource.path}{row['id']}", headers=alice.headers)
    ).status_code == 200


@pytest.mark.parametrize("resource", RESOURCES, ids=RESOURCE_IDS)
async def test_another_users_rows_are_not_listed(
    resource: Resource, client: AsyncClient, alice: Account, bob: Account
) -> None:
    await resource.create(client, alice)

    response = await client.get(resource.path, headers=bob.headers)

    assert response.status_code == 200
    assert response.json()["total"] == 0
    assert response.json()["items"] == []


async def test_another_users_tag_does_not_list_their_rows(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada", "tags": ["vip"]})

    response = await client.get("/contacts/?tag=vip", headers=bob.headers)

    assert response.status_code == 200
    assert response.json()["total"] == 0
    assert response.json()["items"] == []


@pytest.mark.parametrize("resource", RESOURCES, ids=RESOURCE_IDS)
async def test_every_route_requires_a_token(
    resource: Resource, client: AsyncClient, alice: Account
) -> None:
    row = await resource.create(client, alice)

    assert (await client.get(resource.path)).status_code == 401
    assert (await client.get(f"{resource.path}{row['id']}")).status_code == 401
    assert (
        await client.patch(f"{resource.path}{row['id']}", json=resource.update)
    ).status_code == 401
    assert (await client.delete(f"{resource.path}{row['id']}")).status_code == 401


@pytest.mark.parametrize("resource", RESOURCES, ids=RESOURCE_IDS)
async def test_an_unknown_id_is_a_404_for_its_owner_too(
    resource: Resource, client: AsyncClient, alice: Account
) -> None:
    missing = "00000000-0000-0000-0000-000000000001"

    assert (await client.get(f"{resource.path}{missing}", headers=alice.headers)).status_code == 404


async def test_document_content_and_preview_are_owner_only(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    document = await _create_document(client, alice)

    assert (
        await client.get(f"/documents/{document['id']}/content", headers=bob.headers)
    ).status_code == 404
    assert (
        await client.get(f"/documents/{document['id']}/preview", headers=bob.headers)
    ).status_code == 404
    assert (
        await client.put(
            f"/documents/{document['id']}/content",
            files={"file": ("evil.txt", b"overwritten\n", "text/plain")},
            headers=bob.headers,
        )
    ).status_code == 404
    assert (
        await client.post(f"/documents/{document['id']}/paperless", headers=bob.headers)
    ).status_code == 404


@pytest.mark.parametrize("resource", RESOURCES, ids=RESOURCE_IDS)
async def test_another_users_rows_are_not_found_by_search(
    resource: Resource, client: AsyncClient, alice: Account, bob: Account
) -> None:
    row = await resource.create(client, alice)
    # Whichever field the row is called by; every one of them is searchable.
    title = next(row[f] for f in ("name", "title", "subject", "raw") if row.get(f))
    params = {"q": title, "type": resource.name}

    mine = await client.get("/search/", params=params, headers=alice.headers)
    assert mine.status_code == 200
    assert mine.json()["groups"][0]["total"] == 1

    theirs = await client.get("/search/", params=params, headers=bob.headers)
    assert theirs.status_code == 200
    assert theirs.json()["groups"][0]["total"] == 0
    assert theirs.json()["groups"][0]["items"] == []


async def test_widened_search_does_not_leak_cross_tenant_records(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    organization = await create_resource(client, alice, "/organizations/", {"name": "Initech"})
    contact = await create_resource(
        client,
        alice,
        "/contacts/",
        {"name": "Peter Gibbons", "job_title": "Programmer", "organization_id": organization["id"]},
    )
    await create_resource(
        client,
        alice,
        "/deals/",
        {"title": "TPS", "organization_id": organization["id"], "contact_id": contact["id"]},
    )
    await create_resource(client, alice, "/tasks/", {"title": "File", "contact_id": contact["id"]})

    for path, term in (
        ("/contacts/", "initech"),
        ("/contacts/", "programmer"),
        ("/deals/", "initech"),
        ("/deals/", "gibbons"),
        ("/tasks/", "gibbons"),
    ):
        mine = await client.get(path, params={"search": term}, headers=alice.headers)
        assert mine.json()["total"] == 1, (path, term)
        theirs = await client.get(path, params={"search": term}, headers=bob.headers)
        assert theirs.json()["total"] == 0, (path, term)
        assert theirs.json()["items"] == []


# --- AI research --------------------------------------------------------------------
# Settings are "mine", like the Google connection; runs name a record by id.

RESEARCH_ROUTES = [
    ("GET", "/research/settings"),
    ("PUT", "/research/settings"),
    ("DELETE", "/research/settings"),
    ("POST", "/research/settings/test"),
    ("POST", "/research/runs"),
    (
        "GET",
        "/research/runs/latest?target_type=contact&target_id=00000000-0000-0000-0000-000000000000",
    ),
]


@pytest.mark.parametrize(("method", "path"), RESEARCH_ROUTES)
async def test_every_research_route_requires_a_session(
    client: AsyncClient, alice: Account, method: str, path: str
) -> None:
    token = await client.post(
        "/users/me/api-tokens/",
        json={"name": "t", "scopes": ["read", "propose"]},
        headers=alice.headers,
    )
    assert (await client.request(method, path)).status_code == 401
    refused = await client.request(
        method, path, headers={"Authorization": f"Bearer {token.json()['token']}"}
    )
    assert refused.status_code == 401


async def test_research_settings_are_per_user(
    client: AsyncClient, alice: Account, bob: Account, fake_research: FakeResearch
) -> None:
    await set_up(client, alice)

    bobs = await client.get("/research/settings", headers=bob.headers)
    assert bobs.json()["api_base_url"] is None
    assert bobs.json()["has_api_key"] is False
    assert (await client.post("/research/settings/test", headers=bob.headers)).status_code == 409
    assert (await client.delete("/research/settings", headers=bob.headers)).status_code == 204
    alices = await client.get("/research/settings", headers=alice.headers)
    assert alices.json()["has_api_key"] is True
    assert fake_research.built == []


@pytest.mark.parametrize("target_type", ["contact", "organization"])
async def test_another_users_record_cannot_be_researched(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    fake_research: FakeResearch,
    target_type: str,
) -> None:
    await set_up(client, alice)
    await set_up(client, bob)
    record = await create_resource(client, alice, f"/{target_type}s/", {"name": "Alice's"})
    target = {"target_type": target_type, "target_id": record["id"]}
    started = await client.post("/research/runs", json=target, headers=alice.headers)
    assert started.status_code == 202

    by_bob = await client.post("/research/runs", json=target, headers=bob.headers)
    read = await client.get("/research/runs/latest", params=target, headers=bob.headers)

    assert by_bob.status_code == 404
    assert read.status_code == 404


# --- Google Contacts sync -----------------------------------------------------------
# One connection per user, addressed as "mine" rather than by id: there is no
# id for Bob to guess. What has to hold is that every route acts on the caller's
# own connection and never reaches Alice's.

GOOGLE_ROUTES = [
    ("GET", "/google/status"),
    ("GET", "/google/connect"),
    ("DELETE", "/google/connection"),
    ("POST", "/google/sync?dry_run=true"),
    ("POST", "/google/sync"),
    ("POST", "/google/sync/confirm"),
]


async def test_stage_probabilities_are_per_user(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await create_resource(
        client, bob, "/deals/", {"title": "Bob's lead", "stage": "lead", "fixed_value": "1000.00"}
    )
    bob_before = await client.get("/metrics/dashboard", headers=bob.headers)
    assert bob_before.json()["pipeline"]["weighted"][0]["value"] == "100.00"

    response = await client.put(
        "/deals/stage-probabilities",
        json=[{"stage": "lead", "probability": 90}],
        headers=alice.headers,
    )
    assert response.status_code == 200

    bobs = (await client.get("/deals/stage-probabilities", headers=bob.headers)).json()
    assert bobs[0] == {"stage": "lead", "probability": 10, "is_default": True, "repo_default": 10}
    bob_after = await client.get("/metrics/dashboard", headers=bob.headers)
    assert bob_after.json()["pipeline"]["weighted"] == bob_before.json()["pipeline"]["weighted"]


@pytest.mark.parametrize(("method", "path"), GOOGLE_ROUTES)
async def test_every_google_route_requires_a_token(
    method: str, path: str, client: AsyncClient, google: FakeGoogle
) -> None:
    assert (await client.request(method, path)).status_code == 401


async def test_another_user_cannot_see_or_drive_the_google_sync(
    client: AsyncClient, alice: Account, bob: Account, google: FakeGoogle
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    await connect_and_confirm(client, alice)
    calls_before = list(google.calls)

    status = await client.get("/google/status", headers=bob.headers)
    assert status.status_code == 200
    assert status.json()["connected"] is False
    assert status.json()["email"] is None

    assert (await client.post("/google/sync", headers=bob.headers)).status_code == 404
    assert (
        await client.post("/google/sync", params={"dry_run": "true"}, headers=bob.headers)
    ).status_code == 404
    assert (await client.post("/google/sync/confirm", headers=bob.headers)).status_code == 404
    assert (await client.delete("/google/connection", headers=bob.headers)).status_code == 404

    # Nothing reached Google on Alice's behalf, and her connection stands.
    assert google.calls == calls_before
    assert google.revoked == []
    mine = await client.get("/google/status", headers=alice.headers)
    assert mine.json()["connected"] is True
    assert mine.json()["last_synced_at"] is None


async def test_alices_consent_cannot_be_completed_into_bobs_account(
    client: AsyncClient, alice: Account, bob: Account, google: FakeGoogle
) -> None:
    started = await client.get("/google/connect", headers=alice.headers)
    state = started.json()["authorization_url"].split("state=", 1)[1]

    # Bob, signed in, follows Alice's link: the state names Alice, not the caller.
    callback = await client.get(
        "/google/callback", params={"state": state, "code": "good-code"}, headers=bob.headers
    )

    assert callback.status_code == 303
    bobs = await client.get("/google/status", headers=bob.headers)
    assert bobs.json()["connected"] is False


# --- Duplicates and merge (#141) -----------------------------------------------------


async def test_another_users_contacts_are_never_offered_as_duplicates(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await create_resource(
        client, alice, "/contacts/", {"name": "Ada Lovelace", "email": "ada@example.com"}
    )
    params = {"name": "Ada Lovelace", "email": "ada@example.com"}

    mine = await client.get("/contacts/duplicates", params=params, headers=alice.headers)
    assert len(mine.json()) == 1
    theirs = await client.get("/contacts/duplicates", params=params, headers=bob.headers)
    assert theirs.status_code == 200
    assert theirs.json() == []


async def test_another_users_contact_cannot_be_merged_either_way(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    alices = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    bobs = await create_resource(client, bob, "/contacts/", {"name": "Ada Lovelace"})

    for survivor, duplicate in ((bobs, alices), (alices, bobs)):
        response = await client.post(
            f"/contacts/{survivor['id']}/merge",
            json={"duplicate_id": duplicate["id"]},
            headers=bob.headers,
        )
        assert response.status_code == 404

    still = await client.get(f"/contacts/{alices['id']}", headers=alice.headers)
    assert still.json()["archived_at"] is None


async def test_duplicates_and_merge_require_a_token(client: AsyncClient, alice: Account) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})

    assert (await client.get("/contacts/duplicates", params={"name": "Ada"})).status_code == 401
    assert (
        await client.post(f"/contacts/{contact['id']}/merge", json={"duplicate_id": contact["id"]})
    ).status_code == 401


# --- Business card scans (#287) ------------------------------------------------------
#
# Not in RESOURCES: a draft has no search, archive or history.


async def _card_scan(client: AsyncClient, account: Account, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-test")
    response = await client.post(
        "/business-cards/scan",
        files={"front": ("front.jpg", b"\xff\xd8\xff\xe0", "image/jpeg")},
        headers=account.headers,
    )
    assert response.status_code == 202, response.text
    scan_id: str = response.json()["id"]
    return scan_id


async def test_another_users_card_scan_cannot_be_seen_or_discarded(
    client: AsyncClient, alice: Account, bob: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan_id = await _card_scan(client, alice, monkeypatch)
    path = f"/business-cards/scans/{scan_id}"

    assert (await client.get("/business-cards/scans", headers=bob.headers)).json() == []
    assert (await client.get(path, headers=bob.headers)).status_code == 404
    assert (await client.delete(path, headers=bob.headers)).status_code == 404
    assert (await client.get(path, headers=alice.headers)).status_code == 200


async def test_another_users_card_scan_is_not_closed_by_an_import(
    client: AsyncClient, alice: Account, bob: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan_id = await _card_scan(client, alice, monkeypatch)
    response = await client.post(
        "/business-cards/import",
        files={"card": (None, json.dumps({"contact": {"name": "Ada"}, "scan_id": scan_id}))},
        headers=bob.headers,
    )
    assert response.status_code == 201
    mine = await client.get("/business-cards/scans", headers=alice.headers)
    assert [item["id"] for item in mine.json()] == [scan_id]


async def test_card_scans_require_a_token(
    client: AsyncClient, alice: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = f"/business-cards/scans/{await _card_scan(client, alice, monkeypatch)}"

    assert (await client.get("/business-cards/scans")).status_code == 401
    assert (await client.get(path)).status_code == 401
    assert (await client.delete(path)).status_code == 401
