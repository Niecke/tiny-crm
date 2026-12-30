"""Projects: CRUD plus the link lists that fan out to other tables."""

from datetime import date

import pytest
from httpx2 import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Project
from tests.conftest import Account, create_resource, erase
from tests.test_metrics import _seed, pinned_clock  # noqa: F401


async def test_a_project_survives_a_full_round_trip(client: AsyncClient, alice: Account) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    task = await create_resource(client, alice, "/tasks/", {"title": "Draft the proposal"})

    created = await create_resource(
        client,
        alice,
        "/projects/",
        {
            "name": "Engine overhaul",
            "start_date": "2026-08-01",
            "contact_ids": [contact["id"]],
            "task_ids": [task["id"]],
        },
    )

    assert created["contact_ids"] == [contact["id"]]
    assert created["task_ids"] == [task["id"]]

    patched = await client.patch(
        f"/projects/{created['id']}",
        json={"end_date": "2026-12-31", "task_ids": []},
        headers=alice.headers,
    )
    assert patched.status_code == 200
    assert patched.json()["end_date"] == "2026-12-31"
    assert patched.json()["task_ids"] == []
    # Unlinking a task must not delete it.
    assert (await client.get(f"/tasks/{task['id']}", headers=alice.headers)).status_code == 200

    assert (await erase(client, alice, f"/projects/{created['id']}")).status_code == 204
    assert (
        await client.get(f"/contacts/{contact['id']}", headers=alice.headers)
    ).status_code == 200


async def test_a_project_needs_a_name_and_a_start_date(client: AsyncClient, alice: Account) -> None:
    assert (
        await client.post("/projects/", json={"name": "No date"}, headers=alice.headers)
    ).status_code == 422
    assert (
        await client.post("/projects/", json={"start_date": "2026-08-01"}, headers=alice.headers)
    ).status_code == 422


@pytest.mark.parametrize("field", ["name", "start_date"])
async def test_a_patch_cannot_null_a_required_field(
    client: AsyncClient, alice: Account, field: str
) -> None:
    project = await create_resource(
        client, alice, "/projects/", {"name": "Engine", "start_date": "2026-08-01"}
    )
    response = await client.patch(
        f"/projects/{project['id']}", json={field: None}, headers=alice.headers
    )
    assert response.status_code == 422


async def test_linking_another_users_rows_is_refused(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    bobs_task = await create_resource(client, bob, "/tasks/", {"title": "Bob's task"})

    response = await client.post(
        "/projects/",
        json={
            "name": "Borrowed work",
            "start_date": "2026-08-01",
            "task_ids": [bobs_task["id"]],
        },
        headers=alice.headers,
    )

    assert response.status_code == 404


# --- The deal that paid for it (#119) ------------------------------------------


async def test_a_project_records_the_deal_that_paid_for_it(
    client: AsyncClient, alice: Account
) -> None:
    relaunch = await create_resource(client, alice, "/deals/", {"title": "Relaunch"})
    retainer = await create_resource(client, alice, "/deals/", {"title": "Retainer"})

    created = await create_resource(
        client,
        alice,
        "/projects/",
        {"name": "Relaunch build", "start_date": "2026-08-01", "deal_id": relaunch["id"]},
    )
    assert created["deal_id"] == relaunch["id"]

    read = await client.get(f"/projects/{created['id']}", headers=alice.headers)
    assert read.json()["deal_id"] == relaunch["id"]

    moved = await client.patch(
        f"/projects/{created['id']}", json={"deal_id": retainer["id"]}, headers=alice.headers
    )
    assert moved.status_code == 200
    assert moved.json()["deal_id"] == retainer["id"]

    # null unlinks; leaving the field out leaves the link alone.
    unlinked = await client.patch(
        f"/projects/{created['id']}", json={"deal_id": None}, headers=alice.headers
    )
    assert unlinked.status_code == 200
    assert unlinked.json()["deal_id"] is None


async def test_a_project_without_a_deal_has_none(client: AsyncClient, alice: Account) -> None:
    created = await create_resource(
        client, alice, "/projects/", {"name": "Internal tooling", "start_date": "2026-08-01"}
    )
    assert created["deal_id"] is None


async def test_a_missing_or_another_users_deal_is_refused(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    bobs_deal = await create_resource(client, bob, "/deals/", {"title": "Bob's deal"})
    missing = "00000000-0000-0000-0000-000000000001"

    for deal_id in (bobs_deal["id"], missing):
        response = await client.post(
            "/projects/",
            json={"name": "Borrowed money", "start_date": "2026-08-01", "deal_id": deal_id},
            headers=alice.headers,
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "Deal not found"

    project = await create_resource(
        client, alice, "/projects/", {"name": "Mine", "start_date": "2026-08-01"}
    )
    for deal_id in (bobs_deal["id"], missing):
        response = await client.patch(
            f"/projects/{project['id']}", json={"deal_id": deal_id}, headers=alice.headers
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "Deal not found"

    unchanged = await client.get(f"/projects/{project['id']}", headers=alice.headers)
    assert unchanged.json()["deal_id"] is None


async def test_projects_can_be_listed_by_deal(client: AsyncClient, alice: Account) -> None:
    deal = await create_resource(client, alice, "/deals/", {"title": "Relaunch"})
    other = await create_resource(client, alice, "/deals/", {"title": "Other"})
    build = await create_resource(
        client,
        alice,
        "/projects/",
        {"name": "Build", "start_date": "2026-08-01", "deal_id": deal["id"]},
    )
    support = await create_resource(
        client,
        alice,
        "/projects/",
        {"name": "Support", "start_date": "2026-09-01", "deal_id": deal["id"]},
    )
    await create_resource(
        client,
        alice,
        "/projects/",
        {"name": "Elsewhere", "start_date": "2026-08-01", "deal_id": other["id"]},
    )
    await create_resource(
        client, alice, "/projects/", {"name": "Unpaid", "start_date": "2026-08-01"}
    )

    listed = await client.get("/projects/", params={"deal_id": deal["id"]}, headers=alice.headers)
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert {p["id"] for p in listed.json()["items"]} == {build["id"], support["id"]}

    searched = await client.get(
        "/projects/", params={"deal_id": deal["id"], "search": "supp"}, headers=alice.headers
    )
    assert [p["id"] for p in searched.json()["items"]] == [support["id"]]

    archived = await client.post(f"/projects/{build['id']}/archive", headers=alice.headers)
    assert archived.status_code == 200
    live = await client.get("/projects/", params={"deal_id": deal["id"]}, headers=alice.headers)
    assert [p["id"] for p in live.json()["items"]] == [support["id"]]
    put_away = await client.get(
        "/projects/", params={"deal_id": deal["id"], "archived": True}, headers=alice.headers
    )
    assert [p["id"] for p in put_away.json()["items"]] == [build["id"]]


async def test_deleting_the_deal_keeps_the_project(client: AsyncClient, alice: Account) -> None:
    deal = await create_resource(client, alice, "/deals/", {"title": "Relaunch"})
    project = await create_resource(
        client,
        alice,
        "/projects/",
        {"name": "Build", "start_date": "2026-08-01", "deal_id": deal["id"]},
    )

    assert (await erase(client, alice, f"/deals/{deal['id']}")).status_code == 204

    # Losing the deal must never delete the record of the work delivered.
    survivor = await client.get(f"/projects/{project['id']}", headers=alice.headers)
    assert survivor.status_code == 200
    assert survivor.json()["deal_id"] is None


@pytest.mark.usefixtures("pinned_clock")
async def test_the_quiet_filter_pages_and_combines(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    bob: Account,
) -> None:
    def project(account: Account, name: str, start: date) -> Project:
        return Project(user_id=account.id, name=name, start_date=start)

    await _seed(
        session_factory,
        project(alice, "Alpha", date(2026, 7, 3)),
        project(alice, "Beta", date(2026, 7, 2)),
        project(alice, "Gamma", date(2026, 7, 1)),
        project(alice, "Fresh", date(2026, 9, 1)),
        project(bob, "Bob's", date(2026, 7, 1)),
    )

    async def listed(**params: str) -> tuple[list[str], int]:
        response = await client.get(
            "/projects/", params={"quiet": "true", **params}, headers=alice.headers
        )
        assert response.status_code == 200, response.text
        page = response.json()
        return [p["name"] for p in page["items"]], page["total"]

    assert await listed() == (["Alpha", "Beta", "Gamma"], 3)
    assert await listed(limit="1", skip="1") == (["Beta"], 3)
    assert await listed(search="gam") == (["Gamma"], 1)
