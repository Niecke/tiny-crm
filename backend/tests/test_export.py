"""GET /users/me/export (#143): all of one account's data as a ZIP.

The object store is faked in memory, as in test_documents.py; everything
else — the queries, the serialisation, the archive — runs for real.
"""

import io
import json
import zipfile
from collections.abc import AsyncIterator, Iterator
from datetime import date
from typing import Any, BinaryIO
from uuid import UUID

import pytest
from botocore.exceptions import ClientError
from httpx2 import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import export
from app.auth.users import User
from app.models.business_card import BusinessCardScanRow
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter_sender import CompanySettings, UserLetterSender
from app.models.paperless import PaperlessHandover
from app.models.proposal import AgentProposal
from app.models.research import ResearchSettings
from app.routers import documents
from tests.conftest import Account, create_resource
from tests.fake_research import SETTINGS, research_key, set_up
from tests.test_cross_user_isolation import RESOURCES

__all__ = ["research_key"]

EXPORT = "/users/me/export"


@pytest.fixture
def object_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bytes]]:
    store: dict[str, bytes] = {}

    async def put_object(key: str, data: bytes, content_type: str) -> None:
        store[key] = bytes(data)

    async def put_object_stream(key: str, fileobj: BinaryIO, content_type: str) -> None:
        fileobj.seek(0)
        store[key] = fileobj.read()

    async def get_object_stream(key: str) -> AsyncIterator[bytes]:
        if key not in store:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "gone"}}, "GetObject")
        yield store[key]

    monkeypatch.setattr(documents, "put_object", put_object)
    monkeypatch.setattr(documents, "put_object_stream", put_object_stream)
    monkeypatch.setattr(export, "get_object_stream", get_object_stream)
    yield store


async def _download(client: AsyncClient, account: Account) -> zipfile.ZipFile:
    response = await client.get(EXPORT, headers=account.headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="tinycrm-export-')
    assert disposition.endswith('.zip"')
    return zipfile.ZipFile(io.BytesIO(response.content))


def _read(archive: zipfile.ZipFile, name: str) -> Any:
    return json.loads(archive.read(name))


def _ids(archive: zipfile.ZipFile, name: str) -> set[str]:
    return {row["id"] for row in _read(archive, name)}


async def _one_live_and_one_archived(
    client: AsyncClient, account: Account
) -> dict[str, tuple[str, str]]:
    """Per record type: (live id, archived id)."""
    made: dict[str, tuple[str, str]] = {}
    for resource in RESOURCES:
        live = await resource.create(client, account)
        archived = await resource.create(client, account)
        response = await client.post(
            f"{resource.path}{archived['id']}/archive", headers=account.headers
        )
        assert response.status_code == 200, response.text
        made[resource.name] = (live["id"], archived["id"])
    return made


async def test_the_export_holds_every_record_archived_ones_included(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    made = await _one_live_and_one_archived(client, alice)

    archive = await _download(client, alice)

    # Every profile opens its own review task: those are in tasks.json too.
    review_tasks = {row["id"] for row in _read(archive, "tasks.json") if row["profile_id"]}
    for name, (live, archived) in made.items():
        assert _ids(archive, f"{name}.json") - review_tasks == {live, archived}, name
    contact = next(
        row for row in _read(archive, "contacts.json") if row["id"] == made["contacts"][1]
    )
    assert contact["archived_at"] is not None
    # The rows are in the API's own shape: money as a string.
    assert {row["fixed_value"] for row in _read(archive, "deals.json")} == {"5000.00"}
    # Each deal starts with its creation as a stage event.
    events = _read(archive, "deal_stage_events.json")
    assert {event["deal_id"] for event in events} == set(made["deals"])
    # Archiving is in the history.
    history = _read(archive, "history.json")
    assert {(e["entity_type"], e["entity_id"]) for e in history if e["action"] == "archive"} >= {
        ("contact", made["contacts"][1]),
        ("document", made["documents"][1]),
    }


async def test_the_export_holds_every_documents_file(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    response = await client.post(
        "/documents/",
        data={"title": "Q3 / contract", "tags": "[]"},
        files={"file": ("contract.md", b"# Signed\n", "text/markdown")},
        headers=alice.headers,
    )
    assert response.status_code == 201
    document_id = response.json()["id"]

    archive = await _download(client, alice)

    # The slash in the title must not become a directory in the archive.
    assert archive.read(f"documents/{document_id}/Q3 _ contract.md") == b"# Signed\n"
    assert _read(archive, "manifest.json")["documents_missing_file"] == []


async def test_the_export_says_which_documents_are_in_paperless(
    client: AsyncClient,
    alice: Account,
    object_store: dict[str, bytes],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    created = await RESOURCES[-1].create(client, alice)
    async with session_factory() as session:
        session.add(
            PaperlessHandover(
                document_id=UUID(created["id"]), status="done", paperless_document_id=8
            )
        )
        await session.commit()

    archive = await _download(client, alice)

    [row] = _read(archive, "documents.json")
    assert row["paperless"]["status"] == "done"


async def test_a_document_without_its_file_is_named_not_dropped(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    created = await RESOURCES[-1].create(client, alice)
    object_store.clear()

    archive = await _download(client, alice)

    assert _ids(archive, "documents.json") == {created["id"]}
    assert not [name for name in archive.namelist() if name.startswith("documents/")]
    assert _read(archive, "manifest.json")["documents_missing_file"] == [created["id"]]


async def test_watch_checks_proposals_and_profile_are_exported(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    watch = await create_resource(
        client,
        alice,
        "/watches/",
        {"name": "Jobs", "url": "https://example.com/jobs", "recurrence_rule": "weekly"},
    )
    check = await client.post(
        f"/watches/{watch['id']}/check", json={"outcome": "nothing"}, headers=alice.headers
    )
    assert check.status_code == 201, check.text
    token = await client.post(
        "/users/me/api-tokens/",
        json={"name": "claude-code", "scopes": ["read", "propose"]},
        headers=alice.headers,
    )
    assert token.status_code == 201
    proposal = await client.post(
        "/v1/agent/proposals",
        json={
            "entity_type": "contact",
            "action": "create",
            "payload": {"name": "Maria"},
            "reason": "From the conference notes",
        },
        headers={"Authorization": f"Bearer {token.json()['token']}"},
    )
    assert proposal.status_code == 201, proposal.text
    child = await client.post(
        "/v1/agent/proposals",
        json={
            "entity_type": "task",
            "action": "create",
            "payload": {"title": "Call", "contact_id": proposal.json()["entity_id"]},
            "reason": "Follow up",
        },
        headers={"Authorization": f"Bearer {token.json()['token']}"},
    )
    assert child.status_code == 201, child.text

    archive = await _download(client, alice)

    assert _ids(archive, "watch_checks.json") == {check.json()["check"]["id"]}
    (watch_row,) = _read(archive, "watches.json")
    assert watch_row["check_count"] == 1
    rows = {row["id"]: row for row in _read(archive, "proposals.json")}
    proposal_row = rows[proposal.json()["id"]]
    assert rows[child.json()["id"]]["depends_on"] == [proposal.json()["id"]]
    assert proposal_row["token_name"] == "claude-code"
    assert proposal_row["interaction_id"] is None
    assert _read(archive, "profile.json") == {
        "id": str(alice.id),
        "email": alice.email,
        "name": None,
        "password_changed_at": None,
        "mfa_enabled_at": None,
    }
    manifest = _read(archive, "manifest.json")
    assert manifest["user_id"] == str(alice.id)
    assert manifest["counts"]["watch_checks"] == 1


async def test_the_sources_of_a_research_proposal_are_exported(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
    object_store: dict[str, bytes],
) -> None:
    sources = {"city": {"url": "https://acme.example/imprint", "verified": True}}
    async with session_factory() as session:
        session.add(
            AgentProposal(
                user_id=alice.id,
                source="research",
                entity_type="contact",
                action="create",
                proposed_payload={"name": "Maria", "city": "Vienna"},
                field_sources=sources,
                reason="Automated AI web research",
            )
        )
        await session.commit()

    archive = await _download(client, alice)

    (row,) = _read(archive, "proposals.json")
    assert row["field_sources"] == sources


async def test_another_users_data_never_appears(
    client: AsyncClient, alice: Account, bob: Account, object_store: dict[str, bytes]
) -> None:
    await _one_live_and_one_archived(client, alice)
    bobs = await _one_live_and_one_archived(client, bob)

    archive = await _download(client, alice)

    everything = b"".join(archive.read(name) for name in archive.namelist())
    for live, archived in bobs.values():
        assert live.encode() not in everything
        assert archived.encode() not in everything
    assert str(bob.id).encode() not in everything
    assert bob.email.encode() not in everything


async def test_the_export_holds_no_secrets(
    client: AsyncClient,
    alice: Account,
    object_store: dict[str, bytes],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    token = await client.post(
        "/users/me/api-tokens/", json={"name": "claude-code"}, headers=alice.headers
    )
    assert token.status_code == 201
    await RESOURCES[0].create(client, alice)
    async with session_factory() as session:
        user = await session.get(User, alice.id)
        assert user is not None
        password_hash = user.hashed_password

    archive = await _download(client, alice)

    everything = b"".join(archive.read(name) for name in archive.namelist()).decode()
    for secret in (password_hash, token.json()["token"], alice.refresh_token):
        assert secret not in everything
    for field in ("hashed_password", "mfa_secret", "token_hash", "refresh", "recovery"):
        assert field not in everything


async def test_the_export_holds_neither_research_key(
    client: AsyncClient,
    alice: Account,
    object_store: dict[str, bytes],
    research_key: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await set_up(client, alice)
    async with session_factory() as session:
        row = await session.get(ResearchSettings, alice.id)
        assert row is not None
        sealed = (str(row.api_key_sealed), str(row.search_api_key_sealed))

    archive = await _download(client, alice)

    everything = b"".join(archive.read(name) for name in archive.namelist()).decode()
    for secret in (SETTINGS["api_key"], SETTINGS["search_api_key"], *sealed, research_key):
        assert secret not in everything


async def test_the_export_needs_a_signed_in_user(client: AsyncClient) -> None:
    assert (await client.get(EXPORT)).status_code == 401


async def test_lead_candidates_and_blocks_are_exported_for_the_caller_only(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
    object_store: dict[str, bytes],
) -> None:
    async with session_factory() as session:
        mine = LeadCandidate(
            user_id=alice.id, company_name="Mine", source="WKO", collected_on=date(2026, 12, 1)
        )
        theirs = LeadCandidate(
            user_id=bob.id, company_name="Theirs", source="WKO", collected_on=date(2026, 12, 1)
        )
        my_block = LeadBlock(user_id=alice.id, name_key="foo", company_name="Foo", reason="other")
        their_block = LeadBlock(user_id=bob.id, name_key="bar", company_name="Bar", reason="other")
        session.add_all([mine, theirs, my_block, their_block])
        await session.commit()
        mine_id, block_id = str(mine.id), str(my_block.id)

    archive = await _download(client, alice)

    assert _ids(archive, "lead_candidates.json") == {mine_id}
    assert _ids(archive, "lead_blocks.json") == {block_id}
    assert "expires_on" in _read(archive, "lead_blocks.json")[0]
    assert _read(archive, "manifest.json")["counts"]["lead_blocks"] == 1


async def test_a_lead_candidate_proposal_is_exported(client: AsyncClient, alice: Account) -> None:
    token = await client.post(
        "/users/me/api-tokens/",
        json={"name": "leadgen", "scopes": ["read", "propose"]},
        headers=alice.headers,
    )
    proposal = await client.post(
        "/v1/agent/proposals",
        json={
            "entity_type": "lead_candidate",
            "action": "create",
            "payload": {"company_name": "Foo GmbH", "source": "WKO", "collected_on": "2026-12-01"},
            "reason": "Found by research",
        },
        headers={"Authorization": f"Bearer {token.json()['token']}"},
    )
    assert proposal.status_code == 201, proposal.text

    archive = await _download(client, alice)

    (row,) = _read(archive, "proposals.json")
    assert row["entity_type"] == "lead_candidate"
    assert row["proposed_payload"]["company_name"] == "Foo GmbH"


async def test_letters_of_the_caller_only_are_exported(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    object_store: dict[str, bytes],
) -> None:
    mine_deal = await create_resource(client, alice, "/deals/", {"title": "Mine", "stage": "draft"})
    their_deal = await create_resource(
        client, bob, "/deals/", {"title": "Theirs", "stage": "draft"}
    )
    mine = await create_resource(client, alice, "/letters/", {"deal_id": mine_deal["id"]})
    await create_resource(client, bob, "/letters/", {"deal_id": their_deal["id"]})

    archive = await _download(client, alice)

    assert _ids(archive, "letters.json") == {mine["id"]}
    assert _read(archive, "letters.json")[0]["body"].startswith("Sehr geehrte")
    assert _read(archive, "manifest.json")["counts"]["letters"] == 1


async def test_open_card_scans_are_exported_without_their_photos(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        scans = [
            BusinessCardScanRow(
                user_id=account.id,
                status="ready",
                front=b"photo",
                reading={"name": "Ada Lovelace"},
            )
            for account in (alice, bob)
        ]
        session.add_all(scans)
        await session.commit()
        mine = str(scans[0].id)

    archive = await _download(client, alice)
    (row,) = _read(archive, "business_card_scans.json")
    assert set(row) == {"id", "status", "created_at", "reading"}
    assert (row["id"], row["reading"]) == (mine, {"name": "Ada Lovelace"})


async def test_the_own_letter_sender_is_exported_and_nobody_elses(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    session_factory: async_sessionmaker[AsyncSession],
    object_store: dict[str, bytes],
) -> None:
    assert _read(await _download(client, alice), "letter_sender.json") == []
    own = {
        "inhaber": "Alice Ahorn",
        "rolle": "Inhaberin",
        "email": "alice@beispiel.example",
        "termin_url": "https://beispiel.example/alice",
    }
    async with session_factory() as session:
        session.add(UserLetterSender(user_id=alice.id, **own))
        session.add(UserLetterSender(user_id=bob.id, **{**own, "inhaber": "Bob Birke"}))
        company = dict.fromkeys(
            (
                "firma",
                "adresse_zeile1",
                "adresse_zeile2",
                "ort_kurz",
                "web",
                "gisa",
                "fn",
                "gericht",
                "tagline",
            ),
            "Nur die Firma GmbH",
        )
        session.add(CompanySettings(id=1, **company))
        await session.commit()

    archive = await _download(client, alice)

    assert _read(archive, "letter_sender.json") == [own]
    everything = b"".join(archive.read(name) for name in archive.namelist())
    assert b"Bob Birke" not in everything
    assert b"Nur die Firma GmbH" not in everything
