"""Contacts: full CRUD round-trip, list paging and input validation."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.main import app
from app.models import Contact
from app.routers.briefing import current_time
from tests.conftest import Account, create_resource, erase
from tests.test_metrics import _seed, pinned_clock  # noqa: F401


async def test_a_contact_survives_a_full_round_trip(client: AsyncClient, alice: Account) -> None:
    created = await create_resource(
        client,
        alice,
        "/contacts/",
        {"name": "Ada Lovelace", "email": "ada@example.com", "tags": ["vip"]},
    )

    fetched = await client.get(f"/contacts/{created['id']}", headers=alice.headers)
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Ada Lovelace"
    assert fetched.json()["tags"] == ["vip"]

    patched = await client.patch(
        f"/contacts/{created['id']}",
        json={"email": "ada@somerset.example"},
        headers=alice.headers,
    )
    assert patched.status_code == 200
    assert patched.json()["email"] == "ada@somerset.example"
    assert patched.json()["name"] == "Ada Lovelace"

    deleted = await erase(client, alice, f"/contacts/{created['id']}")
    assert deleted.status_code == 204

    gone = await client.get(f"/contacts/{created['id']}", headers=alice.headers)
    assert gone.status_code == 404


async def test_the_list_reports_the_total_beyond_the_page(
    client: AsyncClient, alice: Account
) -> None:
    for index in range(5):
        await create_resource(client, alice, "/contacts/", {"name": f"Contact {index}"})

    response = await client.get("/contacts/?limit=2", headers=alice.headers)

    assert response.status_code == 200
    page = response.json()
    assert len(page["items"]) == 2
    assert page["total"] == 5
    assert page["limit"] == 2


async def test_search_filters_by_name(client: AsyncClient, alice: Account) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Grace Hopper"})
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})

    response = await client.get("/contacts/?search=hopper", headers=alice.headers)

    assert response.json()["total"] == 1
    assert response.json()["items"][0]["name"] == "Grace Hopper"


async def test_search_filters_by_job_title(client: AsyncClient, alice: Account) -> None:
    await create_resource(
        client, alice, "/contacts/", {"name": "Grace Hopper", "job_title": "Rear Admiral"}
    )
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})

    response = await client.get("/contacts/?search=admiral", headers=alice.headers)

    assert response.json()["total"] == 1
    assert response.json()["items"][0]["name"] == "Grace Hopper"


async def test_search_filters_by_organization_name(client: AsyncClient, alice: Account) -> None:
    acme = await create_resource(client, alice, "/organizations/", {"name": "ACME"})
    await create_resource(
        client, alice, "/contacts/", {"name": "Maria Huber", "organization_id": acme["id"]}
    )
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})

    response = await client.get("/contacts/?search=acme", headers=alice.headers)

    assert response.json()["total"] == 1
    assert response.json()["items"][0]["name"] == "Maria Huber"


async def test_a_contact_without_a_name_is_rejected(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/contacts/", json={"email": "nameless@example.com"}, headers=alice.headers
    )

    assert response.status_code == 422


async def test_a_bad_page_size_is_rejected(client: AsyncClient, alice: Account) -> None:
    assert (await client.get("/contacts/?limit=0", headers=alice.headers)).status_code == 422
    assert (await client.get("/contacts/?limit=500", headers=alice.headers)).status_code == 422
    assert (await client.get("/contacts/?skip=-1", headers=alice.headers)).status_code == 422


async def test_the_tag_filter_keeps_contacts_carrying_every_given_tag(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada", "tags": ["vip", "berlin"]})
    await create_resource(client, alice, "/contacts/", {"name": "Grace", "tags": ["vip"]})
    await create_resource(client, alice, "/contacts/", {"name": "Linus", "tags": []})

    one = await client.get("/contacts/?tag=vip", headers=alice.headers)
    both = await client.get("/contacts/?tag=vip&tag=berlin", headers=alice.headers)

    assert one.status_code == 200
    assert [c["name"] for c in one.json()["items"]] == ["Ada", "Grace"]
    assert one.json()["total"] == 2
    assert [c["name"] for c in both.json()["items"]] == ["Ada"]
    assert both.json()["total"] == 1


async def test_an_unknown_tag_is_an_empty_page_not_an_error(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada", "tags": ["vip"]})

    response = await client.get("/contacts/?tag=nobody-uses-this", headers=alice.headers)

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["total"] == 0


async def test_the_tag_filter_matches_exactly(client: AsyncClient, alice: Account) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada", "tags": ["Client"]})

    response = await client.get("/contacts/?tag=client", headers=alice.headers)

    assert response.json()["total"] == 0


async def test_the_tag_filter_narrows_the_other_filters(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(
        client, alice, "/contacts/", {"name": "Ada", "tags": ["vip"], "lifecycle_status": "lead"}
    )
    await create_resource(
        client,
        alice,
        "/contacts/",
        {"name": "Grace", "tags": ["vip"], "lifecycle_status": "customer"},
    )
    await create_resource(
        client, alice, "/contacts/", {"name": "Linus", "lifecycle_status": "lead"}
    )

    response = await client.get("/contacts/?tag=vip&lifecycle_status=lead", headers=alice.headers)

    assert [c["name"] for c in response.json()["items"]] == ["Ada"]
    assert response.json()["total"] == 1


async def test_sorting_by_last_contact_puts_the_most_recently_spoken_to_first(
    client: AsyncClient, alice: Account
) -> None:
    now = datetime(2026, 6, 1, 12, tzinfo=UTC)
    app.dependency_overrides[current_time] = lambda: now
    names = ["Anna", "Bert", "Carl", "Dora", "Emil"]
    ids = {
        name: (await create_resource(client, alice, "/contacts/", {"name": name}))["id"]
        for name in names
    }

    async def interaction(when: datetime, *who: str, done: bool = True) -> dict[str, Any]:
        return await create_resource(
            client,
            alice,
            "/interactions/",
            {
                "subject": "Call",
                "occurred_at": when.isoformat(),
                "done": done,
                "contact_ids": [ids[w] for w in who],
            },
        )

    # Bert: spoken to yesterday, logged without `done` the way the agent and
    # API clients log it, which still counts. Dora: last week, and again with
    # Anna long ago.
    await interaction(now - timedelta(days=1), "Bert", done=False)
    await interaction(now - timedelta(days=7), "Dora")
    await interaction(now - timedelta(days=60), "Anna", "Dora")
    # Carl: only a planned call — that is not contact yet.
    await interaction(now + timedelta(days=1), "Carl", done=False)
    # Emil: the most recent one was archived, so it does not count either.
    archived = await interaction(now - timedelta(hours=1), "Emil")
    response = await client.post(f"/interactions/{archived['id']}/archive", headers=alice.headers)
    assert response.status_code == 200, response.text

    by_contact = await client.get("/contacts/?sort=last_contact", headers=alice.headers)
    by_name = await client.get("/contacts/", headers=alice.headers)

    assert by_contact.status_code == 200
    # Never contacted (Carl, Emil) last, by name among themselves.
    assert [c["name"] for c in by_contact.json()["items"]] == [
        "Bert",
        "Dora",
        "Anna",
        "Carl",
        "Emil",
    ]
    assert [c["name"] for c in by_name.json()["items"]] == names


async def test_an_unknown_contact_sort_is_refused(client: AsyncClient, alice: Account) -> None:
    response = await client.get("/contacts/?sort=priority", headers=alice.headers)

    assert response.status_code == 422


@pytest.mark.usefixtures("pinned_clock")
async def test_the_attention_filter_pages_and_combines(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    bob: Account,
) -> None:
    def customer(account: Account, name: str, **fields: Any) -> Contact:
        fields.setdefault("lifecycle_status", "customer")
        return Contact(user_id=account.id, name=name, created_at=datetime(2025, 1, 1), **fields)

    await _seed(
        session_factory,
        customer(alice, "Ada"),
        customer(alice, "Ben", country="AT"),
        customer(alice, "Cleo", lifecycle_status="prospect"),
        customer(bob, "Bob's"),
    )

    async def listed(**params: str) -> tuple[list[str], int]:
        response = await client.get(
            "/contacts/", params={"attention": "untouched", **params}, headers=alice.headers
        )
        assert response.status_code == 200, response.text
        page = response.json()
        return [c["name"] for c in page["items"]], page["total"]

    assert await listed() == (["Ada", "Ben", "Cleo"], 3)
    assert await listed(limit="1", skip="1") == (["Ben"], 3)
    assert await listed(country="AT") == (["Ben"], 1)
    assert await listed(lifecycle_status="prospect", search="cl") == (["Cleo"], 1)


async def test_an_unknown_attention_value_is_refused(client: AsyncClient, alice: Account) -> None:
    response = await client.get("/contacts/", params={"attention": "bored"}, headers=alice.headers)
    assert response.status_code == 422
