"""Lead candidates and the block list (#531): read-only API, normalisation, constraints."""

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from httpx2 import AsyncClient
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.leads import company_key, is_blocked, normalize_fn
from app.models.lead import LeadBlock, LeadCandidate
from app.models.organization import Organization
from tests.conftest import Account


async def _lead(
    session_factory: async_sessionmaker[AsyncSession], account: Account, **fields: Any
) -> UUID:
    values: dict[str, Any] = {
        "company_name": "Acme",
        "source": "WKO",
        "collected_on": date(2026, 12, 1),
    }
    values.update(fields)
    async with session_factory() as session:
        lead = LeadCandidate(user_id=account.id, **values)
        session.add(lead)
        await session.commit()
        return lead.id


async def _block(
    session_factory: async_sessionmaker[AsyncSession], account: Account, name: str
) -> None:
    async with session_factory() as session:
        session.add(
            LeadBlock(
                user_id=account.id, name_key=company_key(name), company_name=name, reason="other"
            )
        )
        await session.commit()


async def _names(client: AsyncClient, account: Account, **params: Any) -> list[str]:
    response = await client.get("/leads/", params=params, headers=account.headers)
    assert response.status_code == 200, response.text
    return [row["company_name"] for row in response.json()["items"]]


async def test_list_and_detail_are_scoped_to_the_caller(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    mine = await _lead(session_factory, alice, company_name="Mine")
    theirs = await _lead(session_factory, bob, company_name="Theirs")

    assert await _names(client, alice) == ["Mine"]
    ok = await client.get(f"/leads/{mine}", headers=alice.headers)
    assert ok.status_code == 200
    assert ok.json()["status"] == "checked"
    assert (await client.get(f"/leads/{theirs}", headers=alice.headers)).status_code == 404
    missing = await client.get("/leads/00000000-0000-0000-0000-000000000000", headers=alice.headers)
    assert missing.status_code == 404


@pytest.mark.parametrize("path", ["/leads/", "/leads/blocks", f"/leads/{UUID(int=1)}"])
async def test_anonymous_calls_are_refused(client: AsyncClient, path: str) -> None:
    assert (await client.get(path)).status_code == 401


async def test_filters_narrow_the_list_and_order_is_score_desc_nulls_last(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    await _lead(
        session_factory,
        alice,
        company_name="B Hot",
        score=9,
        verdict="hot",
        category="client",
        city="Wien",
        industry="Software",
    )
    await _lead(
        session_factory,
        alice,
        company_name="A Hot",
        score=9,
        verdict="hot",
        category="partner",
        status="contacted",
        city="Graz",
        industry="Bau",
    )
    await _lead(session_factory, alice, company_name="Mid", score=4, verdict="watch")
    await _lead(session_factory, alice, company_name="Unscored")

    assert await _names(client, alice) == ["A Hot", "B Hot", "Mid", "Unscored"]
    assert await _names(client, alice, status="contacted") == ["A Hot"]
    assert await _names(client, alice, verdict="watch") == ["Mid"]
    assert await _names(client, alice, category="client") == ["B Hot"]
    assert await _names(client, alice, min_score=5) == ["A Hot", "B Hot"]
    assert await _names(client, alice, city="wien") == ["B Hot"]
    assert await _names(client, alice, industry="bau") == ["A Hot"]
    assert await _names(client, alice, search="unsc") == ["Unscored"]


async def test_organization_name_follows_the_promoted_organization(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    async with session_factory() as session:
        org = Organization(user_id=alice.id, name="Acme GmbH")
        session.add(org)
        await session.commit()
        org_id = org.id
    lead = await _lead(session_factory, alice, promoted_organization_id=org_id)

    detail = await client.get(f"/leads/{lead}", headers=alice.headers)
    assert detail.json()["organization_name"] == "Acme GmbH"

    async with session_factory() as session:
        await session.execute(delete(Organization).where(Organization.id == org_id))
        await session.commit()
    detail = await client.get(f"/leads/{lead}", headers=alice.headers)
    assert detail.status_code == 200
    assert detail.json()["promoted_organization_id"] is None
    assert detail.json()["organization_name"] is None


async def test_a_score_above_ten_is_refused_by_the_database(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    with pytest.raises(IntegrityError):
        await _lead(session_factory, alice, score=11)


async def test_a_block_is_unique_per_user_and_key(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _block(session_factory, alice, "Foo GmbH")
    await _block(session_factory, bob, "Foo GmbH")
    with pytest.raises(IntegrityError):
        await _block(session_factory, alice, "FOO")


async def test_blocks_list_only_the_callers(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    await _block(session_factory, alice, "Foo GmbH")
    await _block(session_factory, bob, "Bar GmbH")

    response = await client.get("/leads/blocks", headers=alice.headers)

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["company_name"] == "Foo GmbH"
    assert body["items"][0]["name_key"] == "foo"


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("Foo GmbH", "foo"),
        ("foo  gmbh", "foo"),
        ("FOO", "foo"),
        ("Foo e.U.", "foo"),
        ("Foo OG", "foo"),
        ("Foo KG", "foo"),
        ("Foo AG", "foo"),
        ("Foo GmbH & Co KG", "foo"),
        ("Foo GmbH & Co. KG", "foo"),
        ("Foo Software GmbH", "foo software"),
        ("  Müller-Bau  GmbH ", "müller bau"),
        ("Ogden", "ogden"),
        ("GmbH", "gmbh"),
        ("Foo FlexCo", "foo"),
        ("Foo Flexible Kapitalgesellschaft", "foo"),
        ("Foo Ges.m.b.H.", "foo"),
        ("Foo Gesellschaft m.b.H.", "foo"),
        ("Foo Gesellschaft mit beschränkter Haftung", "foo"),
        ("Foo GesmbH", "foo"),
        ("Foo mbH", "foo"),
    ],
)
def test_company_key(name: str, key: str) -> None:
    assert company_key(name) == key


async def test_is_blocked_matches_variants_for_the_same_user_only(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _block(session_factory, alice, "Foo GmbH")

    async with session_factory() as session:
        assert await is_blocked(session, alice.id, "FOO  e.U.")
        assert not await is_blocked(session, alice.id, "Bar GmbH")
        assert not await is_blocked(session, bob.id, "Foo GmbH")


@pytest.mark.parametrize(
    ("raw", "fn"),
    [
        ("FN 299732 h", "299732h"),
        ("299732H", "299732h"),
        ("FN: 51234 A", "51234a"),
        ("299732-h", "299732h"),
        (None, None),
        ("", None),
        ("see website", None),
        ("12345", None),
    ],
)
def test_normalize_fn(raw: str | None, fn: str | None) -> None:
    assert normalize_fn(raw) == fn


async def test_a_firmenbuch_number_is_unique_per_user_while_set(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _lead(session_factory, alice, firmenbuch_number="1a")
    await _lead(session_factory, bob, firmenbuch_number="1a")
    await _lead(session_factory, alice, company_name="No number 1")
    await _lead(session_factory, alice, company_name="No number 2")
    with pytest.raises(IntegrityError):
        await _lead(session_factory, alice, company_name="Other", firmenbuch_number="1a")


async def test_detail_returns_the_import_fields(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    lead = await _lead(
        session_factory,
        alice,
        firmenbuch_number="299732h",
        domain="example.at",
        contacted_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )
    for path in (f"/leads/{lead}", "/leads/"):
        response = await client.get(path, headers=alice.headers)
        body = response.json()
        row = body if "id" in body else body["items"][0]
        assert row["firmenbuch_number"] == "299732h"
        assert row["domain"] == "example.at"
        assert row["contacted_at"].startswith("2026-12-01T09:30:00")
