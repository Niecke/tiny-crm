"""Profiles & listings (#110): where the operator is listed, and when it was
last reviewed.

Plain CRUD, apart from one thing: every profile carries a recurring review
task. Creating the profile starts the series, ticking the task done stamps
`last_reviewed_on`, and renaming the profile or changing its cadence keeps the
open task in step.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient

from tests.conftest import Account, create_resource, erase

TODAY = datetime.now(UTC).date()


async def _profile(client: AsyncClient, account: Account, **fields: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": "GULP", "type": "job_board"}
    payload.update(fields)
    return await create_resource(client, account, "/profiles/", payload)


async def _list(client: AsyncClient, account: Account, **params: str) -> list[dict[str, Any]]:
    response = await client.get("/profiles/", params=params, headers=account.headers)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def _patch(
    client: AsyncClient, account: Account, path: str, body: dict[str, Any]
) -> dict[str, Any]:
    response = await client.patch(path, json=body, headers=account.headers)
    assert response.status_code == 200, response.text
    patched: dict[str, Any] = response.json()
    return patched


async def _review_tasks(
    client: AsyncClient, account: Account, profile_id: str, *, include_done: bool = False
) -> list[dict[str, Any]]:
    response = await client.get(
        "/tasks/",
        params={"include_done": str(include_done).lower(), "limit": "200"},
        headers=account.headers,
    )
    assert response.status_code == 200, response.text
    return [t for t in response.json()["items"] if t["profile_id"] == profile_id]


# --- The profile itself -----------------------------------------------------


async def test_a_profile_survives_a_full_round_trip(client: AsyncClient, alice: Account) -> None:
    created = await _profile(
        client,
        alice,
        name="Randstad",
        type="agency",
        status="framework_contract",
        profile_url="https://randstad.at/me",
        login="me@example.com",
        day_rate="850.00",
        currency="eur",
        availability="from 01/2027, part-time, remote/Vienna",
        notes="CV v3 sent",
        last_reviewed_on="2026-11-01",
        last_contact_on="2026-11-15",
        recurrence_rule="weekly",
        recurrence_interval=2,
    )

    fetched = await client.get(f"/profiles/{created['id']}", headers=alice.headers)
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["name"] == "Randstad"
    assert body["type"] == "agency"
    assert body["status"] == "framework_contract"
    assert body["profile_url"] == "https://randstad.at/me"
    assert body["login"] == "me@example.com"
    assert body["day_rate"] == "850.00"
    assert body["currency"] == "EUR"
    assert body["availability"] == "from 01/2027, part-time, remote/Vienna"
    assert body["notes"] == "CV v3 sent"
    assert body["last_reviewed_on"] == "2026-11-01"
    assert body["last_contact_on"] == "2026-11-15"
    assert body["recurrence_rule"] == "weekly"
    assert body["recurrence_interval"] == 2
    assert body["review_due_on"] == "2026-11-15"
    assert body["version"] == 1

    patched = await _patch(
        client,
        alice,
        f"/profiles/{created['id']}",
        {"status": "paused", "day_rate": None, "version": 1},
    )
    assert patched["status"] == "paused"
    assert patched["day_rate"] is None
    assert patched["version"] == 2


async def test_the_defaults_review_every_three_months(client: AsyncClient, alice: Account) -> None:
    created = await create_resource(client, alice, "/profiles/", {"name": "freelancermap"})

    assert created["type"] == "agency"
    assert created["status"] == "registered"
    assert created["currency"] == "EUR"
    assert created["recurrence_rule"] == "monthly"
    assert created["recurrence_interval"] == 3


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "X", "type": "recruiter"},
        {"name": "X", "status": "active"},
        {"name": "X", "recurrence_rule": "hourly"},
        {"name": "X", "recurrence_interval": 0},
        {"name": "X", "day_rate": "-1"},
        {"name": "X", "currency": "EURO"},
        {"type": "agency"},
        {"name": "X", "last_reviewed_on": "3000-01-01"},
        {"name": "X", "last_reviewed_on": "1899-12-31"},
    ],
)
async def test_invalid_values_are_refused(
    client: AsyncClient, alice: Account, payload: dict[str, Any]
) -> None:
    response = await client.post("/profiles/", json=payload, headers=alice.headers)

    assert response.status_code == 422, f"{payload} should be refused"


async def test_an_invalid_status_is_refused_on_patch(client: AsyncClient, alice: Account) -> None:
    created = await _profile(client, alice)

    response = await client.patch(
        f"/profiles/{created['id']}", json={"status": "gone"}, headers=alice.headers
    )

    assert response.status_code == 422


@pytest.mark.parametrize("day", ["3000-01-01", "1899-12-31"])
async def test_an_out_of_range_review_date_is_refused_on_patch(
    client: AsyncClient, alice: Account, day: str
) -> None:
    created = await _profile(client, alice)

    response = await client.patch(
        f"/profiles/{created['id']}", json={"last_reviewed_on": day}, headers=alice.headers
    )

    assert response.status_code == 422, response.text


async def test_the_latest_review_date_still_reads_with_the_longest_cadence(
    client: AsyncClient, alice: Account
) -> None:
    created = await _profile(
        client,
        alice,
        last_reviewed_on="2999-12-31",
        recurrence_rule="yearly",
        recurrence_interval=366,
    )

    assert created["review_due_on"] == "3365-12-31"
    assert [p["id"] for p in await _list(client, alice)] == [created["id"]]


# --- Links ------------------------------------------------------------------


@pytest.mark.parametrize(
    "field",
    ["name", "type", "status", "currency", "recurrence_rule", "recurrence_interval"],
)
async def test_a_required_field_cannot_be_patched_to_null(
    client: AsyncClient, alice: Account, field: str
) -> None:
    profile = await _profile(client, alice)
    response = await client.patch(
        f"/profiles/{profile['id']}", json={field: None}, headers=alice.headers
    )
    assert response.status_code == 422, response.text


async def test_a_listing_links_to_its_agency_and_recruiter(
    client: AsyncClient, alice: Account
) -> None:
    organization = await create_resource(client, alice, "/organizations/", {"name": "SOLCOM"})
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria Recruiter"})

    created = await _profile(
        client, alice, name="SOLCOM", organization_id=organization["id"], contact_id=contact["id"]
    )

    assert created["organization_name"] == "SOLCOM"
    assert created["contact_name"] == "Maria Recruiter"
    by_org = await _list(client, alice, organization_id=organization["id"])
    by_contact = await _list(client, alice, contact_id=contact["id"])
    assert [p["id"] for p in by_org] == [created["id"]]
    assert [p["id"] for p in by_contact] == [created["id"]]


async def test_losing_the_agency_keeps_the_listing(client: AsyncClient, alice: Account) -> None:
    organization = await create_resource(client, alice, "/organizations/", {"name": "SOLCOM"})
    created = await _profile(client, alice, organization_id=organization["id"])

    assert (await erase(client, alice, f"/organizations/{organization['id']}")).status_code == 204

    survivor = await client.get(f"/profiles/{created['id']}", headers=alice.headers)
    assert survivor.status_code == 200
    assert survivor.json()["organization_id"] is None


@pytest.mark.parametrize(
    "field,path", [("organization_id", "/organizations/"), ("contact_id", "/contacts/")]
)
async def test_a_profile_cannot_point_at_another_users_records(
    client: AsyncClient, alice: Account, bob: Account, field: str, path: str
) -> None:
    alices = await create_resource(client, alice, path, {"name": "Alice's"})

    created = await client.post(
        "/profiles/", json={"name": "X", field: alices["id"]}, headers=bob.headers
    )
    assert created.status_code == 404

    bobs = await _profile(client, bob)
    patched = await client.patch(
        f"/profiles/{bobs['id']}", json={field: alices["id"]}, headers=bob.headers
    )
    assert patched.status_code == 404


# --- The list ---------------------------------------------------------------


async def test_profiles_can_be_filtered_by_type_status_and_search(
    client: AsyncClient, alice: Account
) -> None:
    gulp = await _profile(client, alice, name="GULP", type="job_board", status="registered")
    linkedin = await _profile(client, alice, name="LinkedIn", type="social", status="outdated")

    assert [p["id"] for p in await _list(client, alice, type="social")] == [linkedin["id"]]
    assert [p["id"] for p in await _list(client, alice, status="registered")] == [gulp["id"]]
    assert [p["id"] for p in await _list(client, alice, search="link")] == [linkedin["id"]]
    bad = await client.get("/profiles/", params={"type": "nope"}, headers=alice.headers)
    assert bad.status_code == 422


async def test_the_list_sorts_by_last_reviewed(client: AsyncClient, alice: Account) -> None:
    recent = await _profile(client, alice, name="A", last_reviewed_on="2026-11-01")
    never = await _profile(client, alice, name="B")
    old = await _profile(client, alice, name="C", last_reviewed_on="2026-01-01")

    ascending = await _list(client, alice, sort="last_reviewed")
    descending = await _list(client, alice, sort="-last_reviewed")

    # Never reviewed counts as the oldest of all.
    assert [p["id"] for p in ascending] == [never["id"], old["id"], recent["id"]]
    assert [p["id"] for p in descending] == [recent["id"], old["id"], never["id"]]


async def test_an_overdue_profile_says_so(client: AsyncClient, alice: Account) -> None:
    long_ago = (TODAY - timedelta(days=200)).isoformat()
    yesterday = (TODAY - timedelta(days=1)).isoformat()

    stale = await _profile(client, alice, last_reviewed_on=long_ago)
    fresh = await _profile(client, alice, last_reviewed_on=yesterday)
    unreviewed = await _profile(client, alice)

    assert stale["overdue"] is True
    assert fresh["overdue"] is False
    assert fresh["review_due_on"] == _months_after(TODAY - timedelta(days=1), 3).isoformat()
    # A fresh listing counts from the day it was filed, not from never.
    assert unreviewed["overdue"] is False
    assert unreviewed["review_due_on"] == _months_after(TODAY, 3).isoformat()


def _months_after(day: date, months: int) -> date:
    from app.recurrence import advance

    moment = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return advance(moment, "monthly", months).date()


# --- Archive, restore, delete ----------------------------------------------


async def test_a_live_profile_cannot_be_deleted(client: AsyncClient, alice: Account) -> None:
    created = await _profile(client, alice)

    refused = await client.delete(f"/profiles/{created['id']}", headers=alice.headers)
    assert refused.status_code == 409

    assert (await erase(client, alice, f"/profiles/{created['id']}")).status_code == 204
    gone = await client.get(f"/profiles/{created['id']}", headers=alice.headers)
    assert gone.status_code == 404


async def test_an_archived_profile_is_read_only_until_restored(
    client: AsyncClient, alice: Account
) -> None:
    created = await _profile(client, alice)
    archived = await client.post(f"/profiles/{created['id']}/archive", headers=alice.headers)
    assert archived.status_code == 200
    assert archived.json()["archived_at"] is not None
    assert await _list(client, alice) == []
    assert [p["id"] for p in await _list(client, alice, archived="true")] == [created["id"]]

    refused = await client.patch(
        f"/profiles/{created['id']}", json={"name": "New"}, headers=alice.headers
    )
    assert refused.status_code == 409

    restored = await client.post(f"/profiles/{created['id']}/restore", headers=alice.headers)
    assert restored.status_code == 200
    assert restored.json()["archived_at"] is None


async def test_a_save_from_an_outdated_copy_is_refused(client: AsyncClient, alice: Account) -> None:
    created = await _profile(client, alice)
    await _patch(client, alice, f"/profiles/{created['id']}", {"notes": "a", "version": 1})

    stale = await client.patch(
        f"/profiles/{created['id']}", json={"notes": "b", "version": 1}, headers=alice.headers
    )

    assert stale.status_code == 409


async def test_erasing_a_profile_keeps_its_review_task(client: AsyncClient, alice: Account) -> None:
    created = await _profile(client, alice, name="GULP")
    [task] = await _review_tasks(client, alice, created["id"])

    assert (await erase(client, alice, f"/profiles/{created['id']}")).status_code == 204

    survivor = await client.get(f"/tasks/{task['id']}", headers=alice.headers)
    assert survivor.status_code == 200
    assert survivor.json()["profile_id"] is None


# --- The review task --------------------------------------------------------


async def test_creating_a_profile_starts_its_review_series(
    client: AsyncClient, alice: Account
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    created = await _profile(
        client,
        alice,
        name="Computer Futures",
        contact_id=contact["id"],
        recurrence_rule="weekly",
        recurrence_interval=6,
        last_reviewed_on="2026-11-02",
    )

    [task] = await _review_tasks(client, alice, created["id"])

    assert task["title"] == "Review profile: Computer Futures"
    assert task["profile_name"] == "Computer Futures"
    assert task["recurrence_rule"] == "weekly"
    assert task["recurrence_interval"] == 6
    assert task["contact_id"] == contact["id"]
    assert task["tags"] == ["profile-review"]
    assert task["done"] is False
    assert task["due_date"].startswith(created["review_due_on"])


async def test_completing_the_review_stamps_last_reviewed(
    client: AsyncClient, alice: Account
) -> None:
    created = await _profile(client, alice, last_reviewed_on="2026-01-01")
    [task] = await _review_tasks(client, alice, created["id"])

    completed = await _patch(client, alice, f"/tasks/{task['id']}", {"done": True})

    profile = (await client.get(f"/profiles/{created['id']}", headers=alice.headers)).json()
    assert profile["last_reviewed_on"] == TODAY.isoformat()
    assert profile["overdue"] is False
    # The series goes on, still about the same profile.
    successor = completed["next_occurrence"]
    assert successor is not None
    assert successor["profile_id"] == created["id"]
    assert [t["id"] for t in await _review_tasks(client, alice, created["id"])] == [successor["id"]]


async def test_editing_the_task_without_completing_it_does_not_re_review(
    client: AsyncClient, alice: Account
) -> None:
    created = await _profile(client, alice, last_reviewed_on="2026-01-01")
    [task] = await _review_tasks(client, alice, created["id"])

    await _patch(client, alice, f"/tasks/{task['id']}", {"title": "Renamed"})

    profile = (await client.get(f"/profiles/{created['id']}", headers=alice.headers)).json()
    assert profile["last_reviewed_on"] == "2026-01-01"


async def test_completing_the_review_of_an_archived_profile_leaves_it_alone(
    client: AsyncClient, alice: Account
) -> None:
    created = await _profile(client, alice, last_reviewed_on="2026-01-01")
    [task] = await _review_tasks(client, alice, created["id"])
    await client.post(f"/profiles/{created['id']}/archive", headers=alice.headers)

    await _patch(client, alice, f"/tasks/{task['id']}", {"done": True})

    profile = (await client.get(f"/profiles/{created['id']}", headers=alice.headers)).json()
    assert profile["last_reviewed_on"] == "2026-01-01"
    assert profile["version"] == created["version"] + 1  # the archive, nothing else


async def test_renaming_or_recadencing_the_profile_updates_its_open_task(
    client: AsyncClient, alice: Account
) -> None:
    created = await _profile(client, alice, name="GULP")

    await _patch(
        client,
        alice,
        f"/profiles/{created['id']}",
        {"name": "GULP Talentfinder", "recurrence_rule": "weekly", "recurrence_interval": 2},
    )

    [task] = await _review_tasks(client, alice, created["id"])
    assert task["title"] == "Review profile: GULP Talentfinder"
    assert task["recurrence_rule"] == "weekly"
    assert task["recurrence_interval"] == 2


async def test_other_edits_leave_the_task_alone(client: AsyncClient, alice: Account) -> None:
    created = await _profile(client, alice, name="GULP")
    [before] = await _review_tasks(client, alice, created["id"])

    await _patch(client, alice, f"/profiles/{created['id']}", {"status": "paused"})

    [after] = await _review_tasks(client, alice, created["id"])
    assert after["version"] == before["version"]


async def test_the_profile_link_is_not_editable_through_the_task_api(
    client: AsyncClient, alice: Account
) -> None:
    created = await _profile(client, alice)

    task = await create_resource(
        client, alice, "/tasks/", {"title": "Sneaky", "profile_id": created["id"]}
    )

    assert task["profile_id"] is None


async def test_the_task_list_filters_by_profile(client: AsyncClient, alice: Account) -> None:
    gulp = await _profile(client, alice, name="GULP")
    await _profile(client, alice, name="LinkedIn")
    await create_resource(client, alice, "/tasks/", {"title": "Unrelated"})

    response = await client.get("/tasks/", params={"profile_id": gulp["id"]}, headers=alice.headers)

    assert response.status_code == 200
    assert [t["title"] for t in response.json()["items"]] == ["Review profile: GULP"]
