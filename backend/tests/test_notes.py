"""Notes: free text, written in seconds, linked now, later or never."""

import importlib.util
import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import AuditEvent
from app.models.note import Note
from app.schemas.note import NOTE_MAX_LENGTH
from tests.conftest import Account, create_resource, erase

# Field on the note, and how to make something it can point at.
LINKS = (
    ("contact_id", "/contacts/", {"name": "Ada Lovelace"}, "contact_name", "Ada Lovelace"),
    (
        "organization_id",
        "/organizations/",
        {"name": "Engines Ltd"},
        "organization_name",
        "Engines Ltd",
    ),
    ("deal_id", "/deals/", {"title": "Difference engine"}, "deal_title", "Difference engine"),
)
LINK_IDS = [field for field, *_ in LINKS]


async def _note(client: AsyncClient, account: Account, body: str, **links: str) -> dict[str, Any]:
    return await create_resource(client, account, "/notes/", {"body": body, **links})


async def _list(client: AsyncClient, account: Account, **params: str) -> list[str]:
    response = await client.get("/notes/", params=params, headers=account.headers)
    assert response.status_code == 200, response.text
    return [item["body"] for item in response.json()["items"]]


async def test_a_note_needs_only_its_text(client: AsyncClient, alice: Account) -> None:
    created = await _note(client, alice, "Ask about Q4")

    assert created["body"] == "Ask about Q4"
    assert created["title"] == "Ask about Q4"
    assert created["contact_id"] is None
    assert created["organization_id"] is None
    assert created["deal_id"] is None
    assert created["archived_at"] is None

    fetched = await client.get(f"/notes/{created['id']}", headers=alice.headers)
    assert fetched.json() == created


async def test_line_breaks_are_kept_and_the_ends_trimmed(
    client: AsyncClient, alice: Account
) -> None:
    created = await _note(client, alice, "  Met at the meetup\r\n\r\n  - follow up\n\n")

    assert created["body"] == "Met at the meetup\n\n  - follow up"
    assert created["title"] == "Met at the meetup"


@pytest.mark.parametrize("payload", [{}, {"body": ""}, {"body": " \n\t "}, {"body": None}])
async def test_a_note_without_text_is_rejected(
    payload: dict[str, Any], client: AsyncClient, alice: Account
) -> None:
    response = await client.post("/notes/", json=payload, headers=alice.headers)

    assert response.status_code == 422


async def test_the_length_of_a_note_is_capped(client: AsyncClient, alice: Account) -> None:
    await _note(client, alice, "x" * NOTE_MAX_LENGTH)

    response = await client.post(
        "/notes/", json={"body": "x" * (NOTE_MAX_LENGTH + 1)}, headers=alice.headers
    )

    assert response.status_code == 422


@pytest.mark.parametrize("field,path,payload,name_field,name", LINKS, ids=LINK_IDS)
async def test_a_link_can_be_set_changed_and_cleared(
    field: str,
    path: str,
    payload: dict[str, str],
    name_field: str,
    name: str,
    client: AsyncClient,
    alice: Account,
) -> None:
    first = await create_resource(client, alice, path, payload)
    second = await create_resource(client, alice, path, {k: f"{v} II" for k, v in payload.items()})

    note = await _note(client, alice, "Linked", **{field: first["id"]})
    assert (note[field], note[name_field]) == (first["id"], name)
    url = f"/notes/{note['id']}"

    changed = await client.patch(url, json={field: second["id"]}, headers=alice.headers)
    assert changed.status_code == 200, changed.text
    assert (changed.json()[field], changed.json()[name_field]) == (second["id"], f"{name} II")

    # Editing the text leaves the link alone.
    edited = await client.patch(url, json={"body": "Edited"}, headers=alice.headers)
    assert (edited.json()["body"], edited.json()[field]) == ("Edited", second["id"])

    cleared = await client.patch(url, json={field: None}, headers=alice.headers)
    assert (cleared.json()[field], cleared.json()[name_field]) == (None, None)


@pytest.mark.parametrize("field,path,payload,name_field,name", LINKS, ids=LINK_IDS)
async def test_a_missing_or_foreign_link_is_not_found(
    field: str,
    path: str,
    payload: dict[str, str],
    name_field: str,
    name: str,
    client: AsyncClient,
    alice: Account,
    bob: Account,
) -> None:
    foreign = await create_resource(client, bob, path, payload)
    note = await _note(client, alice, "Mine")

    for target in (foreign["id"], str(uuid4())):
        created = await client.post(
            "/notes/", json={"body": "x", field: target}, headers=alice.headers
        )
        assert created.status_code == 404
        patched = await client.patch(
            f"/notes/{note['id']}", json={field: target}, headers=alice.headers
        )
        assert patched.status_code == 404

    assert await _list(client, alice) == ["Mine"]


async def test_the_text_cannot_be_cleared(client: AsyncClient, alice: Account) -> None:
    note = await _note(client, alice, "Keep me")

    for body in (None, "  "):
        response = await client.patch(
            f"/notes/{note['id']}", json={"body": body}, headers=alice.headers
        )
        assert response.status_code == 422, body


async def test_a_stale_save_is_refused(client: AsyncClient, alice: Account) -> None:
    note = await _note(client, alice, "First")
    url = f"/notes/{note['id']}"
    saved = await client.patch(
        url, json={"body": "Second", "version": note["version"]}, headers=alice.headers
    )
    assert saved.status_code == 200

    stale = await client.patch(
        url, json={"body": "Third", "version": note["version"]}, headers=alice.headers
    )

    assert stale.status_code == 409
    assert await _list(client, alice) == ["Second"]


async def test_the_list_is_newest_first_and_paged(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    start = datetime.now(UTC)
    for minutes, body in enumerate(("oldest", "middle", "newest")):
        note = await _note(client, alice, body)
        async with session_factory() as session:
            await session.execute(
                update(Note)
                .where(Note.id == UUID(note["id"]))
                .values(created_at=start + timedelta(minutes=minutes))
            )
            await session.commit()

    assert await _list(client, alice) == ["newest", "middle", "oldest"]

    page = await client.get("/notes/", params={"skip": 1, "limit": 1}, headers=alice.headers)
    assert page.json()["total"] == 3
    assert [n["body"] for n in page.json()["items"]] == ["middle"]


async def test_every_filter_narrows_the_list(client: AsyncClient, alice: Account) -> None:
    ids = {
        field: (await create_resource(client, alice, path, payload))["id"]
        for field, path, payload, *_ in LINKS
    }
    for field, target in ids.items():
        await _note(client, alice, field, **{field: target})
    await _note(client, alice, "loose\nwith a second line")
    put_away = await _note(client, alice, "put away")
    await client.post(f"/notes/{put_away['id']}/archive", headers=alice.headers)

    for field, target in ids.items():
        assert await _list(client, alice, **{field: target}) == [field]
    assert await _list(client, alice, unlinked="true") == ["loose\nwith a second line"]
    assert await _list(client, alice, search="SECOND LINE") == ["loose\nwith a second line"]
    assert await _list(client, alice, archived="true") == ["put away"]
    assert len(await _list(client, alice)) == 4


async def test_an_archived_note_is_read_only_until_restored(
    client: AsyncClient, alice: Account
) -> None:
    note = await _note(client, alice, "Done with this")
    url = f"/notes/{note['id']}"

    refused = await client.delete(url, headers=alice.headers)
    assert refused.status_code == 409

    await client.post(f"{url}/archive", headers=alice.headers)
    edit = await client.patch(url, json={"body": "Changed"}, headers=alice.headers)
    assert edit.status_code == 409
    assert edit.json()["detail"] == "Note is archived"

    restored = await client.post(f"{url}/restore", headers=alice.headers)
    assert restored.json()["archived_at"] is None

    assert (await erase(client, alice, url)).status_code == 204
    assert (await client.get(url, headers=alice.headers)).status_code == 404


@pytest.mark.parametrize("field,path,payload,name_field,name", LINKS, ids=LINK_IDS)
async def test_deleting_a_linked_record_leaves_the_note(
    field: str,
    path: str,
    payload: dict[str, str],
    name_field: str,
    name: str,
    client: AsyncClient,
    alice: Account,
) -> None:
    target = await create_resource(client, alice, path, payload)
    note = await _note(client, alice, "Survivor", **{field: target["id"]})

    assert (await erase(client, alice, f"{path}{target['id']}")).status_code == 204

    fetched = await client.get(f"/notes/{note['id']}", headers=alice.headers)
    assert fetched.status_code == 200
    assert fetched.json()[field] is None


async def test_history_is_stored_as_capture_and_read_as_note(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # The previous release, back after a rollback, knows only "capture".
    note = await _note(client, alice, "Ask about Q4")
    response = await client.patch(
        f"/notes/{note['id']}", json={"body": "Ask about Q1"}, headers=alice.headers
    )
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        stored = await session.scalars(select(AuditEvent.entity_type))
        assert stored.all() == ["capture"]

    history = await client.get(f"/history/note/{note['id']}", headers=alice.headers)
    assert [e["entity_type"] for e in history.json()["items"]] == ["note"]
    export = await client.get("/users/me/export", headers=alice.headers)
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        exported = json.loads(archive.read("history.json"))
    assert [e["entity_type"] for e in exported] == ["note"]

    await erase(client, alice, f"/notes/{note['id']}")
    async with session_factory() as session:
        assert (await session.scalars(select(AuditEvent))).all() == []


async def test_the_timeline_preview_skips_blank_lines(client: AsyncClient, alice: Account) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    await _note(client, alice, "Call\n\n\n\nAsk about budget", contact_id=contact["id"])

    response = await client.get(f"/contacts/{contact['id']}/timeline", headers=alice.headers)

    [item] = response.json()["items"]
    assert (item["title"], item["description"]) == ("Call", "Ask about budget")


def _merge_text() -> str:
    """The statement with which the migration folds an Inbox entry into one text."""
    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    spec = importlib.util.spec_from_file_location(
        "captures_become_notes", versions / "d8f3b1c6a2e4_captures_become_notes.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.MERGE_TEXT)


@pytest.mark.parametrize(
    ("raw", "name", "body"),
    [
        # Corrected by hand: the same words, but not what the Inbox guessed.
        ("Doe Jane", "Jane Doe", "Jane Doe\nDoe Jane"),
        ("Doe https://example.com/x Jane", "Jane Doe", "Jane Doe\nDoe https://example.com/x Jane"),
        # The Inbox's own guesses, which the text already says.
        ("Jane https://example.com/x, Doe", "Jane Doe", "Jane https://example.com/x, Doe"),
        ("Jane | https://example.com/x.", "Jane .", "Jane | https://example.com/x."),
        ("https://example.com/x - Jane   Doe", "Jane Doe", "https://example.com/x - Jane   Doe"),
        ("Jane Doe", "Jane Doe", "Jane Doe"),
        # A name read from a profile address is not in the text.
        (
            "https://linkedin.com/in/jane-doe",
            "Jane Doe",
            "Jane Doe\nhttps://linkedin.com/in/jane-doe",
        ),
    ],
)
async def test_the_migration_keeps_a_corrected_name(
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    raw: str,
    name: str,
    body: str,
) -> None:
    async with session_factory() as session:
        session.add(Note(user_id=alice.id, body=raw, name=name))
        await session.commit()
        await (await session.connection()).exec_driver_sql(_merge_text())
        await session.commit()

    async with session_factory() as session:
        [merged] = (await session.scalars(select(Note))).all()
    assert (merged.body, merged.name) == (body, None)
