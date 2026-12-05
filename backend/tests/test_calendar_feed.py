"""The calendar feed (#132): managing the link, the `.ics` it serves, and what it may not do."""

import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.calendar_feed import CalendarFeed
from app.auth.users import User
from app.calendar_feed import _escape, _fold
from tests.conftest import Account, Outbox, create_resource, erase
from tests.test_password_reset import NEW_PASSWORD, token_from

URL = "/users/me/calendar-feed"

RunJobs = Callable[[], Awaitable[None]]


async def turn_on(client: AsyncClient, account: Account) -> dict[str, Any]:
    response = await client.post(URL, headers=account.headers)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def fetch(client: AsyncClient, path: str) -> str:
    response = await client.get(path)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "text/calendar; charset=utf-8"
    return response.text


def unfold(body: str) -> list[str]:
    """The logical lines of a feed (RFC 5545 §3.1)."""
    return body.replace("\r\n ", "").split("\r\n")


def events(body: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in unfold(body):
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT":
            assert current is not None
            found.append(current)
            current = None
        elif current is not None:
            name, _, value = line.partition(":")
            current[name] = value
    return found


def at(delta: timedelta) -> datetime:
    return (datetime.now(UTC) + delta).replace(microsecond=0)


async def interaction(
    client: AsyncClient, account: Account, subject: str, when: datetime, **fields: object
) -> dict[str, Any]:
    return await create_resource(
        client,
        account,
        "/interactions/",
        {"subject": subject, "occurred_at": when.isoformat(), **fields},
    )


# --- managing the link --------------------------------------------------------


async def test_the_feed_is_off_until_turned_on(client: AsyncClient, alice: Account) -> None:
    response = await client.get(URL, headers=alice.headers)
    assert response.status_code == 200
    assert response.json() == {"enabled": False, "created_at": None, "last_used_at": None}


async def test_turning_on_returns_the_link_once(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)
    assert created["path"] == f"/calendar/{created['token']}.ics"

    status = await client.get(URL, headers=alice.headers)
    assert status.json()["enabled"] is True
    assert status.json()["created_at"] == created["created_at"]
    assert status.json()["last_used_at"] is None
    assert created["token"] not in status.text


async def test_only_the_sha256_is_stored(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    created = await turn_on(client, alice)

    async with session_factory() as session:
        [row] = (await session.scalars(select(CalendarFeed))).all()
    assert row.user_id == alice.id
    assert row.token_hash == hashlib.sha256(created["token"].encode()).hexdigest()


async def test_resetting_the_link_retires_the_old_one(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    first = await turn_on(client, alice)
    second = await turn_on(client, alice)
    assert first["token"] != second["token"]

    assert (await client.get(first["path"])).status_code == 404
    await fetch(client, second["path"])
    async with session_factory() as session:
        assert len((await session.scalars(select(CalendarFeed))).all()) == 1


async def test_turning_off_retires_the_link(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)

    assert (await client.delete(URL, headers=alice.headers)).status_code == 204
    assert (await client.get(created["path"])).status_code == 404
    assert (await client.get(URL, headers=alice.headers)).json()["enabled"] is False
    # Off is off: turning it off again is not an error.
    assert (await client.delete(URL, headers=alice.headers)).status_code == 204


async def test_management_needs_a_signed_in_session(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)
    assert (await client.get(URL)).status_code == 401
    assert (await client.post(URL)).status_code == 401
    assert (await client.delete(URL)).status_code == 401
    # Nor does the feed token stand in for a session.
    bearer = {"Authorization": f"Bearer {created['token']}"}
    assert (await client.get(URL, headers=bearer)).status_code == 401
    assert (await client.delete(URL, headers=bearer)).status_code == 401


async def test_the_feed_token_is_not_a_bearer_anywhere(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)
    for headers in (
        {"Authorization": f"Bearer {created['token']}"},
        {"X-API-Key": created["token"]},
    ):
        assert (await client.get("/interactions/", headers=headers)).status_code == 401
        assert (await client.get("/users/me", headers=headers)).status_code == 401
        assert (await client.get("/v1/agent/search?q=x", headers=headers)).status_code == 401


async def test_an_unknown_token_is_not_found(client: AsyncClient, alice: Account) -> None:
    await turn_on(client, alice)
    assert (await client.get("/calendar/not-a-token.ics")).status_code == 404
    # A session does not open somebody's feed either: only the token does.
    assert (await client.get("/calendar/x.ics", headers=alice.headers)).status_code == 404


async def test_an_inactive_users_feed_is_not_found(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    created = await turn_on(client, alice)
    async with session_factory() as session:
        await session.execute(
            update(User).where(User.id == alice.id).values(is_active=False)  # type: ignore[arg-type]
        )
        await session.commit()

    assert (await client.get(created["path"])).status_code == 404


async def test_a_fetch_records_last_used_at_once_a_minute(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    created = await turn_on(client, alice)

    await fetch(client, created["path"])
    first = (await client.get(URL, headers=alice.headers)).json()["last_used_at"]
    assert first is not None

    await fetch(client, created["path"])
    assert (await client.get(URL, headers=alice.headers)).json()["last_used_at"] == first

    async with session_factory() as session:
        await session.execute(
            update(CalendarFeed).values(last_used_at=datetime.now(UTC) - timedelta(minutes=2))
        )
        await session.commit()
    await fetch(client, created["path"])
    assert (await client.get(URL, headers=alice.headers)).json()["last_used_at"] > first


async def test_a_password_reset_deletes_the_feed(
    client: AsyncClient, alice: Account, bob: Account, outbox: Outbox, run_jobs: RunJobs
) -> None:
    mine = await turn_on(client, alice)
    bobs = await turn_on(client, bob)

    await client.post("/auth/forgot-password", json={"email": alice.email})
    await run_jobs()
    reset = await client.post(
        "/auth/reset-password",
        json={"token": token_from(outbox.sent[0]), "password": NEW_PASSWORD},
    )
    assert reset.status_code == 200

    assert (await client.get(mine["path"])).status_code == 404
    await fetch(client, bobs["path"])


async def test_a_password_change_leaves_the_feed(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)

    changed = await client.post(
        "/users/me/password",
        json={"old_password": alice.password, "new_password": NEW_PASSWORD},
        headers=alice.headers,
    )
    assert changed.status_code == 204

    await fetch(client, created["path"])


async def test_the_token_never_reaches_the_access_log(
    client: AsyncClient, alice: Account, caplog: pytest.LogCaptureFixture
) -> None:
    created = await turn_on(client, alice)
    caplog.set_level(logging.INFO, logger="app.access")

    await fetch(client, created["path"])

    # Only the app's own records: the test client logs the URL it requested.
    app_records = [r for r in caplog.records if r.name.startswith("app")]
    assert all(created["token"] not in r.getMessage() for r in app_records)
    [record] = [
        r
        for r in app_records
        if r.name == "app.access" and r.fields["http_method"] == "GET"  # type: ignore[attr-defined]
    ]
    assert created["token"] not in str(record.fields)  # type: ignore[attr-defined]
    assert record.fields["http_path"] == "/calendar/***"  # type: ignore[attr-defined]


# --- what the feed holds ------------------------------------------------------


async def test_the_feed_is_a_crlf_vcalendar(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)
    response = await client.get(created["path"])

    assert response.headers["cache-control"] == "private, max-age=300"
    body = response.text
    assert body.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//tinyCRM//Calendar feed//EN")
    assert body.endswith("END:VCALENDAR\r\n")
    assert "\n" not in body.replace("\r\n", "")
    assert events(body) == []


async def test_each_live_interaction_is_an_event(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)
    org = await create_resource(client, alice, "/organizations/", {"name": "Acme GmbH"})
    contact = await create_resource(client, alice, "/contacts/", {"name": "Anna Berger"})
    start = at(timedelta(days=3))
    meeting = await interaction(
        client,
        alice,
        "Kickoff",
        start,
        kind="meeting",
        duration_minutes=90,
        notes="Bring the contract",
        contact_ids=[contact["id"]],
        organization_ids=[org["id"]],
    )
    note = await interaction(client, alice, "Called back", at(timedelta(days=-2)))

    [first, second] = events(await fetch(client, created["path"]))

    assert first["UID"] == f"{note['id']}@tinycrm"
    assert first["SUMMARY"] == "Note: Called back"
    assert "DESCRIPTION" not in first

    assert second["UID"] == f"{meeting['id']}@tinycrm"
    assert second["SUMMARY"] == "Meeting: Kickoff"
    assert second["DTSTART"] == start.strftime("%Y%m%dT%H%M%SZ")
    assert second["DTEND"] == (start + timedelta(minutes=90)).strftime("%Y%m%dT%H%M%SZ")
    assert second["DESCRIPTION"] == (
        "Contacts: Anna Berger\\nOrganizations: Acme GmbH\\n\\nBring the contract"
    )
    updated = datetime.fromisoformat(meeting["updated_at"]).astimezone(UTC)
    assert second["DTSTAMP"] == updated.strftime("%Y%m%dT%H%M%SZ")


async def test_an_event_without_a_duration_lasts_thirty_minutes(
    client: AsyncClient, alice: Account
) -> None:
    created = await turn_on(client, alice)
    start = at(timedelta(hours=5))
    await interaction(client, alice, "Quick call", start, kind="call")

    [event] = events(await fetch(client, created["path"]))
    assert event["DTEND"] == (start + timedelta(minutes=30)).strftime("%Y%m%dT%H%M%SZ")


async def test_archived_and_far_away_interactions_are_left_out(
    client: AsyncClient, alice: Account
) -> None:
    created = await turn_on(client, alice)
    kept = await interaction(client, alice, "Kept", at(timedelta(days=1)))
    archived = await interaction(client, alice, "Archived", at(timedelta(days=1)))
    archive = await client.post(f"/interactions/{archived['id']}/archive", headers=alice.headers)
    assert archive.status_code == 200
    await interaction(client, alice, "Long ago", at(timedelta(days=-91)))
    await interaction(client, alice, "Far ahead", at(timedelta(days=366)))
    erased = await interaction(client, alice, "Erased", at(timedelta(days=1)))
    await erase(client, alice, f"/interactions/{erased['id']}")

    assert [e["UID"] for e in events(await fetch(client, created["path"]))] == [
        f"{kept['id']}@tinycrm"
    ]


async def test_another_users_interactions_never_appear(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    alices = await turn_on(client, alice)
    bobs = await turn_on(client, bob)
    await interaction(client, alice, "Alice's meeting", at(timedelta(days=1)))
    await interaction(client, bob, "Bob's meeting", at(timedelta(days=1)))

    alice_feed = await fetch(client, alices["path"])
    bob_feed = await fetch(client, bobs["path"])
    assert [e["SUMMARY"] for e in events(alice_feed)] == ["Note: Alice's meeting"]
    assert [e["SUMMARY"] for e in events(bob_feed)] == ["Note: Bob's meeting"]


async def test_text_is_escaped_and_folded(client: AsyncClient, alice: Account) -> None:
    created = await turn_on(client, alice)
    subject = "Größe, Maß; Übergabe \\ " + "ä" * 200
    await interaction(
        client, alice, subject, at(timedelta(days=1)), notes="line one\nline two, done"
    )

    body = await fetch(client, created["path"])
    for line in body.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    [event] = events(body)
    assert event["SUMMARY"] == "Note: Größe\\, Maß\\; Übergabe \\\\ " + "ä" * 200
    assert event["DESCRIPTION"] == "line one\\nline two\\, done"


# --- the serialiser on its own ------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "escaped"),
    [
        ("a,b", "a\\,b"),
        ("a;b", "a\\;b"),
        ("a\\b", "a\\\\b"),
        ("a\nb", "a\\nb"),
        ("a\r\nb", "a\\nb"),
        ("plain: text", "plain: text"),
    ],
)
def test_escape(raw: str, escaped: str) -> None:
    assert _escape(raw) == escaped


def test_fold_never_splits_a_character_and_unfolds_to_the_original() -> None:
    line = "SUMMARY:" + "ü€" * 100
    folded = _fold(line)
    pieces = folded.split("\r\n")
    assert len(pieces) > 1
    assert all(len(piece.encode("utf-8")) <= 75 for piece in pieces)
    assert all(piece.startswith(" ") for piece in pieces[1:])
    assert folded.replace("\r\n ", "") == line


def test_a_short_line_is_not_folded() -> None:
    line = "X" * 75
    assert _fold(line) == line
