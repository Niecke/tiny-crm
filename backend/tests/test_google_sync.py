"""Two-way sync with Google Contacts (#232), through the API, against a fake
Google account (tests/fake_google.py)."""

import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import google_sync
from app.auth.mfa import issue_mfa_token
from app.auth.users import User
from app.db import try_one_at_a_time
from app.google_client import GoogleError, get_people_client
from app.google_sync import DELETED_TAG, sync_user, unseal
from app.main import app
from app.models.contact import Contact
from app.models.google import GoogleAccount, GoogleContactLink, GooglePendingDelete
from app.models.google_mail import GoogleMailSync
from app.models.organization import Organization
from app.routers.google import NONCE_COOKIE
from tests.conftest import Account, create_resource, erase
from tests.fake_google import (
    GOOD_CODE,
    FakeGoogle,
    connect,
    connect_and_confirm,
    invalid_grant,
    start_connect,
)

PAST = datetime(2001, 1, 1, tzinfo=UTC)
FUTURE = datetime(2101, 1, 1, tzinfo=UTC)


async def _sync(client: AsyncClient, account: Account, dry_run: bool = False) -> Any:
    response = await client.post(
        "/google/sync", params={"dry_run": str(dry_run).lower()}, headers=account.headers
    )
    return response


async def _synced(client: AsyncClient, account: Account) -> dict[str, Any]:
    response = await _sync(client, account)
    assert response.status_code == 200, response.text
    report: dict[str, Any] = response.json()
    return report


async def _status(client: AsyncClient, account: Account) -> dict[str, Any]:
    response = await client.get("/google/status", headers=account.headers)
    assert response.status_code == 200, response.text
    status: dict[str, Any] = response.json()
    return status


async def _contact(client: AsyncClient, account: Account, contact_id: str) -> dict[str, Any]:
    response = await client.get(f"/contacts/{contact_id}", headers=account.headers)
    assert response.status_code == 200, response.text
    contact: dict[str, Any] = response.json()
    return contact


async def _links(factory: async_sessionmaker[AsyncSession]) -> dict[str, str]:
    """contact id → Google resource name."""
    async with factory() as session:
        rows = await session.execute(
            select(GoogleContactLink.contact_id, GoogleContactLink.resource_name)
        )
        return {str(contact_id): name for contact_id, name in rows}


async def _count(factory: async_sessionmaker[AsyncSession], model: type[Any]) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


# --- Connecting -------------------------------------------------------------------


async def test_status_before_connecting(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    status = await _status(client, alice)

    assert status["connected"] is False
    assert status["configured"] is True
    assert status["label"] == "tinyCRM"


async def test_connecting_stores_the_token_sealed_and_creates_the_label(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    location = await connect(client, alice)

    assert location == "https://crm.example.com/account?google=connected"
    async with session_factory() as session:
        account = await session.scalar(select(GoogleAccount))
    assert account is not None
    assert account.user_id == alice.id
    assert account.email == "alice@gmail.example"
    # Sealed, not stored as is.
    assert "refresh-1" not in account.refresh_token_sealed
    assert unseal(account.refresh_token_sealed) == "refresh-1"
    assert account.label_resource_name == google.label()
    assert ("create_group", "tinyCRM") in google.calls

    status = await _status(client, alice)
    assert status["connected"] is True
    assert status["email"] == "alice@gmail.example"
    assert status["matching_confirmed"] is False
    assert status["last_synced_at"] is None


async def test_the_oauth_code_and_state_never_reach_the_access_log(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    caplog: pytest.LogCaptureFixture,
) -> None:
    state, nonce = await start_connect(client, alice)
    caplog.set_level(logging.INFO, logger="app.access")

    callback = await client.get(
        "/google/callback",
        params={"state": state, "code": GOOD_CODE},
        headers={"Cookie": f"{NONCE_COOKIE}={nonce}"},
    )
    assert callback.headers["location"].endswith("google=connected")

    # Only the access log's records: the test client logs the URL it requested.
    records = [r for r in caplog.records if r.name == "app.access"]
    for secret in (state, GOOD_CODE):
        assert all(secret not in str(r.fields) for r in records)  # type: ignore[attr-defined]
        assert all(secret not in r.getMessage() for r in records)
    [query] = [
        r.fields["http_query"]  # type: ignore[attr-defined]
        for r in records
        if r.fields["http_path"] == "/google/callback"  # type: ignore[attr-defined]
    ]
    assert query == "state&code"


async def test_a_bad_state_stores_nothing(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        user = await session.get(User, alice.id)
        assert user is not None
        # A real token of ours, but issued for something else.
        foreign = issue_mfa_token(user)

    for state in ("", "forged", foreign):
        response = await client.get(
            "/google/callback", params={"state": state, "code": "good-code"}
        )
        assert response.status_code == 303
        assert response.headers["location"].endswith("google=error")

    assert await _count(session_factory, GoogleAccount) == 0
    assert not any(call == "exchange" for call, _ in google.calls)


async def test_the_consent_finishes_only_in_the_browser_that_started_it(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # Bob starts a connect and sends his consent URL to Alice. She approves
    # it in her browser, which holds no nonce or her own.
    bobs_state, _ = await start_connect(client, bob)
    _, alices_nonce = await start_connect(client, alice)
    for cookie in ({}, {"Cookie": f"{NONCE_COOKIE}={alices_nonce}"}):
        response = await client.get(
            "/google/callback", params={"state": bobs_state, "code": "good-code"}, headers=cookie
        )
        assert response.status_code == 303
        assert response.headers["location"].endswith("google=error")

    assert await _count(session_factory, GoogleAccount) == 0
    assert not any(call == "exchange" for call, _ in google.calls)


async def test_a_refused_consent_stores_nothing(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    assert (await connect(client, alice, code="bad-code")).endswith("google=error")
    assert await _count(session_factory, GoogleAccount) == 0


async def test_without_the_settings_the_routes_say_what_is_missing(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    app.dependency_overrides[get_people_client] = lambda: None

    response = await client.get("/google/connect", headers=alice.headers)

    assert response.status_code == 503
    assert (await _sync(client, alice, dry_run=True)).status_code == 503


async def test_disconnect_revokes_and_keeps_the_links(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    await connect_and_confirm(client, alice)
    await _synced(client, alice)
    assert len(google.people) == 1

    response = await client.delete("/google/connection", headers=alice.headers)

    assert response.status_code == 204
    assert google.revoked == ["refresh-1"]
    assert (await _status(client, alice))["connected"] is False
    assert await _count(session_factory, GoogleAccount) == 0
    assert len(await _links(session_factory)) == 1

    # The same account again: nothing is created twice.
    await connect_and_confirm(client, alice)
    await _synced(client, alice)
    assert len(google.people) == 1
    assert (await client.delete("/google/connection", headers=alice.headers)).status_code == 204
    assert (await client.delete("/google/connection", headers=alice.headers)).status_code == 404


async def test_another_google_account_drops_the_links(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    await connect_and_confirm(client, alice)
    await _synced(client, alice)

    google.email = "alice.work@gmail.example"
    await connect(client, alice)

    assert await _links(session_factory) == {}
    assert (await _status(client, alice))["matching_confirmed"] is False


# --- The first sync -------------------------------------------------------------------


async def test_a_real_sync_needs_a_confirmed_dry_run(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    await connect(client, alice)

    response = await _sync(client, alice)

    assert response.status_code == 409
    assert google.mutations() == ["create_group"]
    assert (await _sync(client, alice, dry_run=True)).status_code == 200


async def test_a_sync_without_a_connection_is_a_404(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    assert (await _sync(client, alice, dry_run=True)).status_code == 404
    assert (await client.post("/google/sync/confirm", headers=alice.headers)).status_code == 404


async def _first_sync_scene(
    client: AsyncClient, account: Account, google: FakeGoogle
) -> dict[str, Any]:
    """CRM and Google contacts that exercise every outcome of the matcher."""
    crm = {
        "by_email": await create_resource(
            client, account, "/contacts/", {"name": "Ada Lovelace", "email": "ada@example.com"}
        ),
        "by_phone": await create_resource(
            client, account, "/contacts/", {"name": "Grace Hopper", "phone": "+43 1 234-5678"}
        ),
        "ambiguous": await create_resource(
            client, account, "/contacts/", {"name": "Carol", "email": "carol@example.com"}
        ),
        "new": await create_resource(client, account, "/contacts/", {"name": "Dave New"}),
    }
    people = {
        # Unlabelled phone contacts can be matched, never imported.
        "by_email": google.add({"name": "Ada L.", "email": "ADA@example.com"}, labelled=False),
        "by_phone": google.add({"name": "Grace", "phone": "0043 1 2345678"}, labelled=False),
        "carol_1": google.add({"name": "Carol A", "email": "carol@example.com"}),
        "carol_2": google.add({"name": "Carol B", "email_secondary": "carol@example.com"}),
        "eve": google.add({"name": "Eve Labelled", "email": "eve@example.com"}),
        "mallory": google.add({"name": "Mallory Private"}, labelled=False),
    }
    return {"crm": crm, "people": people}


async def test_a_dry_run_reports_and_writes_nothing(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scene = await _first_sync_scene(client, alice, google)
    crm, people = scene["crm"], scene["people"]
    await connect(client, alice)
    before = google.mutations()

    response = await _sync(client, alice, dry_run=True)

    assert response.status_code == 200, response.text
    report = response.json()
    assert report["dry_run"] is True
    matches = {
        m["contact"]["id"]: (m["google"]["resource_name"], m["matched_on"])
        for m in report["matches"]
    }
    assert matches == {
        crm["by_email"]["id"]: (people["by_email"], "email"),
        crm["by_phone"]["id"]: (people["by_phone"], "phone"),
    }
    [ambiguous] = report["ambiguous"]
    assert ambiguous["contact"]["id"] == crm["ambiguous"]["id"]
    assert {c["resource_name"] for c in ambiguous["candidates"]} == {
        people["carol_1"],
        people["carol_2"],
    }
    assert [c["id"] for c in report["create_in_google"]] == [crm["new"]["id"]]
    # Only the labelled one, and not the ambiguous Carols though they carry it.
    assert [g["resource_name"] for g in report["create_in_crm"]] == [people["eve"]]

    # Nothing written, on either side.
    assert google.mutations() == before
    assert await _links(session_factory) == {}
    assert await _count(session_factory, Contact) == 4
    status = await _status(client, alice)
    assert status["matching_confirmed"] is False
    assert status["last_synced_at"] is None


async def test_the_confirmed_first_sync_links_creates_and_labels(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    scene = await _first_sync_scene(client, alice, google)
    crm, people = scene["crm"], scene["people"]
    await connect_and_confirm(client, alice)

    report = await _synced(client, alice)

    assert report["dry_run"] is False
    links = await _links(session_factory)
    assert links[crm["by_email"]["id"]] == people["by_email"]
    assert links[crm["by_phone"]["id"]] == people["by_phone"]
    assert crm["ambiguous"]["id"] not in links
    # Dave was created in Google, with the label.
    dave = links[crm["new"]["id"]]
    assert google.fields(dave)["name"] == "Dave New"
    label = google.label()
    for name in (dave, people["by_email"], people["by_phone"]):
        memberships = google.people[name]["memberships"]
        assert {"contactGroupMembership": {"contactGroupResourceName": label}} in memberships
    # The matched pair took what was missing from each other; the CRM kept its name.
    assert google.fields(people["by_email"])["name"] == "Ada Lovelace"
    # Eve came into the CRM; Mallory, without the label, did not.
    async with session_factory() as session:
        names = set(await session.scalars(select(Contact.name)))
    assert "Eve Labelled" in names
    assert "Mallory Private" not in names
    assert google.fields(people["mallory"])["name"] == "Mallory Private"

    status = await _status(client, alice)
    assert status["last_synced_at"] is not None
    assert status["last_error"] is None
    # The matched pairs were read again after joining the label, so the
    # batch update went through with their new etags.
    assert "update_one" not in [call for call, _ in google.calls]

    # A second run finds nothing to do.
    again = await _synced(client, alice)
    assert again["updated_in_google"] == again["updated_in_crm"] == 0
    assert again["create_in_google"] == again["create_in_crm"] == []


# --- Ongoing sync ---------------------------------------------------------------------


async def _linked(
    client: AsyncClient,
    account: Account,
    google: FakeGoogle,
    factory: async_sessionmaker[AsyncSession],
    **fields: Any,
) -> tuple[dict[str, Any], str]:
    """A CRM contact pushed to Google and linked: the contact and its resource name."""
    contact = await create_resource(
        client, account, "/contacts/", {"name": "Ada Lovelace", **fields}
    )
    await connect_and_confirm(client, account)
    await _synced(client, account)
    return contact, (await _links(factory))[contact["id"]]


async def test_a_crm_change_reaches_google_and_keeps_what_google_has_extra(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(
        client, alice, google, session_factory, email="ada@example.com", city="London"
    )
    # Phone-only data the CRM has no column for.
    google.people[name]["photos"] = [{"url": "https://photo.example/ada.jpg"}]
    google.people[name]["emailAddresses"] += [
        {"value": "ada@home.example"},
        {"value": "ada@third.example"},
    ]
    google.edit(name)

    response = await client.patch(
        f"/contacts/{contact['id']}", json={"city": "Paris"}, headers=alice.headers
    )
    assert response.status_code == 200
    report = await _synced(client, alice)

    assert report["updated_in_google"] == 1
    assert google.fields(name)["city"] == "Paris"
    assert google.people[name]["photos"] == [{"url": "https://photo.example/ada.jpg"}]
    assert [e["value"] for e in google.people[name]["emailAddresses"]] == [
        "ada@example.com",
        "ada@home.example",
        "ada@third.example",
    ]
    # The second address came into the CRM's second slot; the third stays in Google.
    assert (await _contact(client, alice, contact["id"]))["email_secondary"] == "ada@home.example"


async def test_a_google_change_reaches_the_crm_with_history(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory, city="London")
    google.edit(name, phone="+43 660 1234567", city="Wien")

    report = await _synced(client, alice)

    assert report["updated_in_crm"] == 1
    assert report["updated_in_google"] == 0
    updated = await _contact(client, alice, contact["id"])
    assert updated["phone"] == "+43 660 1234567"
    assert updated["city"] == "Wien"
    history = await client.get(f"/history/contact/{contact['id']}", headers=alice.headers)
    assert history.status_code == 200, history.text
    [entry] = history.json()["items"]
    assert set(entry["changes"]) == {"phone", "city"}


async def test_a_change_on_both_sides_goes_to_the_newer_and_counts_as_a_conflict(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory, city="London")
    await client.patch(f"/contacts/{contact['id']}", json={"city": "Paris"}, headers=alice.headers)
    # Edited on the phone after the CRM edit.
    google.edit(name, at=FUTURE, city="Berlin")

    report = await _synced(client, alice)

    assert report["conflicts"] == 1
    assert (await _contact(client, alice, contact["id"]))["city"] == "Berlin"
    assert google.fields(name)["city"] == "Berlin"

    # And the other way round: the CRM's edit is the newer one.
    await client.patch(f"/contacts/{contact['id']}", json={"city": "Rome"}, headers=alice.headers)
    google.edit(name, at=PAST, city="Madrid")

    report = await _synced(client, alice)

    assert report["conflicts"] == 1
    assert google.fields(name)["city"] == "Rome"
    assert (await _contact(client, alice, contact["id"]))["city"] == "Rome"
    assert (await _status(client, alice))["conflict_count"] == 2


async def test_a_contact_deleted_in_google_is_unlinked_and_tagged_not_deleted(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory)
    google.remove(name)

    report = await _synced(client, alice)

    assert report["unlinked"] == 1
    kept = await _contact(client, alice, contact["id"])
    assert DELETED_TAG in kept["tags"]
    assert await _links(session_factory) == {}

    # Not pushed again while it carries the tag.
    report = await _synced(client, alice)
    assert report["create_in_google"] == []
    assert google.people == {}

    # Clearing the tag brings it back.
    await client.patch(f"/contacts/{contact['id']}", json={"tags": []}, headers=alice.headers)
    report = await _synced(client, alice)
    assert [c["id"] for c in report["create_in_google"]] == [contact["id"]]
    recreated = (await _links(session_factory))[contact["id"]]
    assert recreated != name
    assert google.fields(recreated)["name"] == "Ada Lovelace"


async def test_a_contact_that_loses_the_label_is_unlinked_and_tagged(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory)
    google.unlabel(name)

    report = await _synced(client, alice)

    assert report["unlinked"] == 1
    assert DELETED_TAG in (await _contact(client, alice, contact["id"]))["tags"]
    # Still on the phone: unlabelling is not deleting.
    assert name in google.people


async def test_erasing_a_crm_contact_deletes_it_in_google(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory)

    response = await erase(client, alice, f"/contacts/{contact['id']}")
    assert response.status_code == 204
    assert await _count(session_factory, GooglePendingDelete) == 1
    assert name in google.people

    report = await _synced(client, alice)

    assert report["deleted_in_google"] == 1
    assert name not in google.people
    assert await _count(session_factory, GooglePendingDelete) == 0


async def test_an_etag_mismatch_is_read_again_and_retried_once(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory)
    await client.patch(f"/contacts/{contact['id']}", json={"city": "Paris"}, headers=alice.headers)
    google.etag_race = name

    report = await _synced(client, alice)

    assert report["updated_in_google"] == 1
    assert google.fields(name)["city"] == "Paris"
    calls = [call for call, _ in google.calls]
    tail = calls[calls.index("update") :]
    assert tail == ["update", "update_one", "get", "update_one"]


async def test_an_expired_sync_token_falls_back_to_a_full_pull(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory)
    google.edit(name, city="Graz")
    google.expire_next_sync_token = True
    google.calls.clear()

    await _synced(client, alice)

    assert [arg for call, arg in google.calls if call == "list"] == ["expired", "full"]
    assert (await _contact(client, alice, contact["id"]))["city"] == "Graz"

    # Afterwards it is incremental again.
    google.calls.clear()
    await _synced(client, alice)
    assert [arg for call, arg in google.calls if call == "list"] == ["incremental"]


async def _last_failed_at(factory: async_sessionmaker[AsyncSession]) -> datetime | None:
    async with factory() as session:
        return await session.scalar(select(GoogleAccount.last_failed_at))


async def test_a_revoked_grant_shows_on_the_status(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await connect_and_confirm(client, alice)
    google.refresh_error = invalid_grant()

    response = await _sync(client, alice)

    assert response.status_code == 502
    assert "reconnect Google" in response.json()["detail"]
    status = await _status(client, alice)
    assert "reconnect Google" in status["last_error"]
    assert status["last_synced_at"] is None
    assert await _last_failed_at(session_factory) is not None

    # A good run clears it.
    google.refresh_error = None
    await _synced(client, alice)
    assert (await _status(client, alice))["last_error"] is None
    assert await _last_failed_at(session_factory) is None


@pytest.mark.parametrize("confirmed", [False, True])
async def test_a_good_dry_run_clears_a_failure_only_before_confirmation(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
    confirmed: bool,
) -> None:
    await connect_and_confirm(client, alice)
    if not confirmed:
        async with session_factory() as session:
            await session.execute(update(GoogleAccount).values(matching_confirmed_at=None))
            await session.commit()
    google.refresh_error = invalid_grant()
    assert (await _sync(client, alice, dry_run=True)).status_code == 502
    google.refresh_error = None

    async with session_factory() as session:
        await sync_user(session, alice.id, google, dry_run=True)

    assert (await _last_failed_at(session_factory) is not None) == confirmed
    assert ((await _status(client, alice))["last_error"] is not None) == confirmed


async def test_a_good_dry_run_clears_an_error_that_has_no_time(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await connect_and_confirm(client, alice)
    # As a sync that failed before `last_failed_at` existed left it.
    async with session_factory() as session:
        await session.execute(
            update(GoogleAccount).values(matching_confirmed_at=None, last_error="Google failed")
        )
        await session.commit()

    async with session_factory() as session:
        await sync_user(session, alice.id, google, dry_run=True)

    assert (await _status(client, alice))["last_error"] is None


async def test_an_organization_from_google_links_only_to_one_on_file(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    initech = await create_resource(client, alice, "/organizations/", {"name": "Initech"})
    contact, name = await _linked(client, alice, google, session_factory)

    google.edit(name, organization="INITECH")
    await _synced(client, alice)
    assert (await _contact(client, alice, contact["id"]))["organization_id"] == initech["id"]

    google.edit(name, organization="Unknown Corp")
    await _synced(client, alice)
    assert (await _contact(client, alice, contact["id"]))["organization_id"] == initech["id"]
    assert await _count(session_factory, Organization) == 1
    # Nor is the phone's version overwritten with the CRM's.
    assert google.fields(name)["organization"] == "Unknown Corp"
    report = await _synced(client, alice)
    assert report["updated_in_google"] == report["updated_in_crm"] == 0


async def test_a_running_sync_turns_the_next_one_away(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await connect_and_confirm(client, alice)

    async with session_factory() as session:
        assert await try_one_at_a_time(session, f"google-sync:{alice.id}")
        response = await _sync(client, alice)
        await session.rollback()

    assert response.status_code == 409
    assert "already running" in response.json()["detail"]
    assert (await _sync(client, alice)).status_code == 200


async def test_an_erased_contact_stays_gone_after_a_full_pull(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory)
    # Two CRM contacts on one Google address: ambiguous, so they stay
    # unlinked and every run reads Google in full.
    google.add({"name": "Twin", "email": "twin@example.com"}, labelled=False)
    google.add({"name": "Twin too", "email": "twin@example.com"}, labelled=False)
    await create_resource(client, alice, "/contacts/", {"name": "T", "email": "twin@example.com"})
    assert (await erase(client, alice, f"/contacts/{contact['id']}")).status_code == 204

    dry = (await _sync(client, alice, dry_run=True)).json()
    assert dry["create_in_crm"] == []
    google.calls.clear()
    report = await _synced(client, alice)

    assert [arg for call, arg in google.calls if call == "list"] == ["full"]
    assert report["deleted_in_google"] == 1
    assert report["create_in_crm"] == []
    assert name not in google.people
    async with session_factory() as session:
        names = set(await session.scalars(select(Contact.name)))
    assert "Ada Lovelace" not in names
    assert (await _synced(client, alice))["unlinked"] == 0


async def _archive(client: AsyncClient, account: Account, contact_id: str) -> None:
    response = await client.post(f"/contacts/{contact_id}/archive", headers=account.headers)
    assert response.status_code == 200, response.text


async def _restore(client: AsyncClient, account: Account, contact_id: str) -> None:
    response = await client.post(f"/contacts/{contact_id}/restore", headers=account.headers)
    assert response.status_code == 200, response.text


async def test_an_archived_contact_deleted_in_google_is_not_pushed_back_once_restored(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory)
    await _archive(client, alice, contact["id"])
    google.remove(name)

    assert (await _synced(client, alice))["unlinked"] == 1
    await _restore(client, alice, contact["id"])
    report = await _synced(client, alice)

    assert DELETED_TAG in (await _contact(client, alice, contact["id"]))["tags"]
    assert report["create_in_google"] == []
    assert google.people == {}


async def test_a_google_change_to_an_archived_contact_arrives_once_restored(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory, city="London")
    await _archive(client, alice, contact["id"])
    google.edit(name, phone="+43 660 7654321")

    await _synced(client, alice)
    assert (await _contact(client, alice, contact["id"]))["phone"] is None

    await _restore(client, alice, contact["id"])
    google.calls.clear()
    report = await _synced(client, alice)

    # Incremental, and the pull no longer holds the change: read again.
    assert [arg for call, arg in google.calls if call == "list"] == ["incremental"]
    assert report["updated_in_crm"] == 1
    assert (await _contact(client, alice, contact["id"]))["phone"] == "+43 660 7654321"
    assert (await _synced(client, alice))["updated_in_crm"] == 0


async def test_a_contact_labelled_again_is_relinked_not_duplicated(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory, email="ada@example.com")
    google.unlabel(name)
    await _synced(client, alice)
    assert DELETED_TAG in (await _contact(client, alice, contact["id"]))["tags"]

    google.people[name]["memberships"] = [
        {"contactGroupMembership": {"contactGroupResourceName": google.label()}}
    ]
    google.edit(name)
    report = await _synced(client, alice)

    assert report["create_in_crm"] == []
    assert [m["contact"]["id"] for m in report["matches"]] == [contact["id"]]
    assert (await _links(session_factory)) == {contact["id"]: name}
    assert DELETED_TAG not in (await _contact(client, alice, contact["id"]))["tags"]
    assert await _count(session_factory, Contact) == 1
    assert len(google.people) == 1


async def test_contacts_created_in_google_before_a_failure_are_kept(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_sync, "BATCH_LIMIT", 1)
    for name in ("One", "Two", "Three"):
        await create_resource(client, alice, "/contacts/", {"name": name})
    await connect_and_confirm(client, alice)

    create = google.create_contacts
    made = 0

    async def failing_second(access: str, people: list[Any]) -> list[Any]:
        nonlocal made
        made += 1
        if made == 2:
            # Not a GoogleError: the transaction is rolled back, the first
            # batch's link must survive that.
            raise RuntimeError("boom")
        return await create(access, people)

    monkeypatch.setattr(google, "create_contacts", failing_second)
    async with session_factory() as session:
        with pytest.raises(RuntimeError):
            await sync_user(session, alice.id, google, dry_run=False)

    assert len(await _links(session_factory)) == 1
    assert len(google.people) == 1

    monkeypatch.setattr(google, "create_contacts", create)
    await _synced(client, alice)
    assert len(await _links(session_factory)) == 3
    assert len(google.people) == 3


async def test_a_short_create_answer_keeps_what_was_linked(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_sync, "BATCH_LIMIT", 2)
    for name in ("One", "Two", "Three"):
        await create_resource(client, alice, "/contacts/", {"name": name})
    await connect_and_confirm(client, alice)
    create = google.create_contacts

    async def short(access: str, people: list[Any]) -> list[Any]:
        made = await create(access, people)
        return made if len(people) == 2 else []

    monkeypatch.setattr(google, "create_contacts", short)
    response = await _sync(client, alice)

    assert response.status_code == 502
    assert "created 0 of 1" in response.json()["detail"]
    assert len(await _links(session_factory)) == 2


async def test_a_failed_labelling_keeps_the_created_and_links_no_match(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = await _first_sync_scene(client, alice, google)
    crm, people = scene["crm"], scene["people"]
    await connect_and_confirm(client, alice)
    add_to_group = google.add_to_group

    async def failing(access: str, group: str, resource_names: list[str]) -> None:
        raise GoogleError("Google answered HTTP 503 to members.modify")

    monkeypatch.setattr(google, "add_to_group", failing)
    assert (await _sync(client, alice)).status_code == 502
    assert set(await _links(session_factory)) == {crm["new"]["id"]}

    monkeypatch.setattr(google, "add_to_group", add_to_group)
    await _synced(client, alice)
    links = await _links(session_factory)
    assert links[crm["by_email"]["id"]] == people["by_email"]
    assert DELETED_TAG not in (await _contact(client, alice, crm["by_email"]["id"]))["tags"]
    assert len(google.people) == 7


async def test_a_dry_run_previews_a_relink_and_keeps_the_tag(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact, name = await _linked(client, alice, google, session_factory, email="ada@example.com")
    google.unlabel(name)
    await _synced(client, alice)
    google.people[name]["memberships"] = [
        {"contactGroupMembership": {"contactGroupResourceName": google.label()}}
    ]
    google.edit(name, phone="+43 660 7654321")
    before = google.mutations()

    response = await _sync(client, alice, dry_run=True)

    assert response.status_code == 200, response.text
    report = response.json()
    assert [m["contact"]["id"] for m in report["matches"]] == [contact["id"]]
    assert report["create_in_crm"] == []
    assert report["updated_in_crm"] == 1
    assert google.mutations() == before
    assert await _links(session_factory) == {}
    assert DELETED_TAG in (await _contact(client, alice, contact["id"]))["tags"]


# --- Turning mail reading on and off (#622) ---------------------------------------


async def test_connecting_contacts_does_not_ask_for_mail(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    assert (await connect(client, alice)).endswith("google=connected")

    assert google.asked_mail is False
    assert (await _status(client, alice))["mail"]["enabled"] is False
    assert await _count(session_factory, GoogleMailSync) == 0


async def test_turning_mail_reading_on_keeps_the_contacts_connection(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
) -> None:
    await connect_and_confirm(client, alice)

    assert (await connect(client, alice, mail=True)).endswith("google=connected")

    status = await _status(client, alice)
    assert google.asked_mail is True
    assert status["matching_confirmed"] is True
    assert status["mail"] == {
        "enabled": True,
        "last_synced_at": None,
        "last_error": None,
        "backfill_pending": 0,
        "ai_evaluation": False,
    }


async def test_a_refused_gmail_box_leaves_contacts_connected(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    google.refuse_mail = True

    assert (await connect(client, alice, mail=True)).endswith("google=mail_denied")

    status = await _status(client, alice)
    assert status["connected"] is True
    assert status["mail"]["enabled"] is False
    assert await _count(session_factory, GoogleMailSync) == 0


async def test_a_reconnect_keeps_reading_and_clears_its_error_only_when_asked_for_mail(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await connect(client, alice, mail=True)
    async with session_factory() as session:
        await session.execute(update(GoogleMailSync).values(history_id="7", last_error="boom"))
        await session.commit()

    await connect(client, alice)
    assert (await _status(client, alice))["mail"]["last_error"] == "boom"

    await connect(client, alice, mail=True)
    assert (await _status(client, alice))["mail"] == {
        "enabled": True,
        "last_synced_at": None,
        "last_error": None,
        "backfill_pending": 0,
        "ai_evaluation": False,
    }
    async with session_factory() as session:
        assert await session.scalar(select(GoogleMailSync.history_id)) == "7"


@pytest.mark.parametrize("how", ["grant_lost", "other_account"])
async def test_a_reconnect_without_the_scope_or_to_another_account_turns_it_off(
    client: AsyncClient, alice: Account, google: FakeGoogle, how: str
) -> None:
    await connect(client, alice, mail=True)

    if how == "grant_lost":
        google.refuse_mail = True
    else:
        google.email = "other@gmail.example"
    await connect(client, alice)

    assert (await _status(client, alice))["mail"]["enabled"] is False


async def test_turning_mail_reading_on_does_not_switch_accounts(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada", "email": "ada@example.com"})
    await connect_and_confirm(client, alice)
    await _synced(client, alice)
    assert google.login_hint is None
    links = await _links(session_factory)
    google.email = "other@gmail.example"
    google.calls.clear()

    assert (await connect(client, alice, mail=True)).endswith("google=other_account")

    assert google.login_hint == "alice@gmail.example"
    # Nothing was done in the other account either.
    assert google.mutations() == []
    status = await _status(client, alice)
    assert status["email"] == "alice@gmail.example"
    assert status["matching_confirmed"] is True
    assert status["mail"]["enabled"] is False
    assert links and await _links(session_factory) == links


async def test_turning_mail_off_leaves_the_contacts_sync(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    await connect_and_confirm(client, alice)
    await connect(client, alice, mail=True)

    response = await client.delete("/google/mail", headers=alice.headers)

    assert response.status_code == 204
    status = await _status(client, alice)
    assert (status["connected"], status["mail"]["enabled"]) == (True, False)
    assert google.revoked == []
    again = await client.delete("/google/mail", headers=alice.headers)
    assert again.status_code == 404


async def test_disconnecting_stops_mail_reading(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await connect(client, alice, mail=True)

    await client.delete("/google/connection", headers=alice.headers)

    assert await _count(session_factory, GoogleMailSync) == 0


async def test_mail_is_turned_off_for_oneself_only(
    client: AsyncClient, alice: Account, bob: Account, google: FakeGoogle
) -> None:
    await connect(client, alice, mail=True)

    assert (await client.delete("/google/mail", headers=bob.headers)).status_code == 404
    assert (await _status(client, alice))["mail"]["enabled"] is True


async def test_the_status_says_when_an_ai_reads_the_mail(
    client: AsyncClient, alice: Account, google: FakeGoogle, mail_ai_on: None
) -> None:
    await connect(client, alice)
    assert (await _status(client, alice))["mail"]["ai_evaluation"] is True

    await connect(client, alice, mail=True)
    assert (await _status(client, alice))["mail"]["ai_evaluation"] is True


# --- Turning mail sending on and off (#625) ---------------------------------------


async def test_turning_sending_on_keeps_contacts_and_reading(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    await connect_and_confirm(client, alice)
    await connect(client, alice, mail=True)
    assert google.asked_send is False
    assert (await _status(client, alice))["mail_sending"] is False

    assert (await connect(client, alice, send=True)).endswith("google=connected")

    status = await _status(client, alice)
    assert google.asked_send is True
    assert google.login_hint == "alice@gmail.example"
    assert status["mail_sending"] is True
    assert status["matching_confirmed"] is True
    assert status["mail"]["enabled"] is True


async def test_an_unticked_box_leaves_sending_off(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    google.refuse_send = True

    assert (await connect(client, alice, send=True)).endswith("google=send_denied")

    status = await _status(client, alice)
    assert (status["connected"], status["mail_sending"]) == (True, False)


async def test_turning_sending_on_does_not_switch_accounts(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    await connect(client, alice)
    google.email = "other@gmail.example"

    assert (await connect(client, alice, send=True)).endswith("google=other_account")

    status = await _status(client, alice)
    assert (status["email"], status["mail_sending"]) == ("alice@gmail.example", False)


async def test_a_reconnect_keeps_sending_as_it_is(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    await connect(client, alice, send=True)
    await connect(client, alice)
    assert (await _status(client, alice))["mail_sending"] is True

    # Turned off here, while Google still holds the grant.
    await client.delete("/google/sending", headers=alice.headers)
    await connect(client, alice)
    assert (await _status(client, alice))["mail_sending"] is False


@pytest.mark.parametrize("how", ["grant_lost", "other_account"])
async def test_a_reconnect_without_the_grant_turns_sending_off(
    client: AsyncClient, alice: Account, google: FakeGoogle, how: str
) -> None:
    await connect(client, alice, send=True)
    if how == "grant_lost":
        google.refuse_send = True
    else:
        google.email, google.send_granted = "other@gmail.example", False

    await connect(client, alice)

    assert (await _status(client, alice))["mail_sending"] is False


async def test_turning_sending_off_leaves_the_rest_and_only_for_oneself(
    client: AsyncClient, alice: Account, bob: Account, google: FakeGoogle
) -> None:
    await connect_and_confirm(client, alice)
    await connect(client, alice, mail=True)
    await connect(client, alice, send=True)
    assert (await client.delete("/google/sending", headers=bob.headers)).status_code == 404

    assert (await client.delete("/google/sending", headers=alice.headers)).status_code == 204

    status = await _status(client, alice)
    assert (status["connected"], status["mail_sending"]) == (True, False)
    assert status["mail"]["enabled"] is True
    assert google.revoked == []
    assert (await client.delete("/google/sending", headers=alice.headers)).status_code == 404


async def test_disconnecting_turns_sending_off(
    client: AsyncClient, alice: Account, google: FakeGoogle
) -> None:
    await connect(client, alice, send=True)

    await client.delete("/google/connection", headers=alice.headers)
    google.send_granted = False
    await connect(client, alice)

    assert (await _status(client, alice))["mail_sending"] is False
