"""Lead candidates and the block list (#531): read-only API, normalisation, constraints."""

import asyncio
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi import HTTPException
from httpx2 import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.leads import company_key, domain_key, is_blocked, normalize_fn
from app.models import Deal, DealStageEvent
from app.models.lead import LeadBlock, LeadCandidate
from app.models.organization import Organization
from app.routers import deals as deals_router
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


# --- promote (#534) ---------------------------------------------------------


async def _counts(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> tuple[int, int]:
    async with session_factory() as session:
        orgs = await session.scalar(
            select(func.count()).select_from(Organization).where(Organization.user_id == account.id)
        )
        deals = await session.scalar(
            select(func.count()).select_from(Deal).where(Deal.user_id == account.id)
        )
        return orgs or 0, deals or 0


async def _org(
    session_factory: async_sessionmaker[AsyncSession], account: Account, **fields: Any
) -> UUID:
    async with session_factory() as session:
        org = Organization(user_id=account.id, **{"name": "Existing", **fields})
        session.add(org)
        await session.commit()
        return org.id


async def test_promote_creates_organization_deal_and_link(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(
        session_factory,
        alice,
        company_name="Foo GmbH",
        address="Hauptstr. 1",
        postal_code="1010",
        city="Wien",
        industry="IT",
        domain="foo.at",
        firmenbuch_number="299732h",
        source_url="https://wko.at/foo",
        entry_angle="# Report\nGood fit",
        score=9,
    )
    response = await client.post(f"/leads/{lead}/promote", json={}, headers=alice.headers)
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["deal"]["title"] == "Foo GmbH"
    assert data["deal"]["stage"] == "draft"
    assert data["deal"]["source"] == "outbound"
    assert data["deal"]["notes"] == "# Report\nGood fit"
    assert data["lead"]["promoted_organization_id"] == data["deal"]["organization_id"]
    assert data["lead"]["organization_name"] == "Foo GmbH"
    assert data["lead"]["status"] == "checked"

    org = (
        await client.get(f"/organizations/{data['deal']['organization_id']}", headers=alice.headers)
    ).json()
    assert org["name"] == "Foo GmbH"
    assert org["domain"] == "foo.at"
    assert org["industry"] == "IT"
    assert org["address"] == "Hauptstr. 1, 1010 Wien"
    assert org["notes"].splitlines() == [
        "Firmenbuch: 299732h",
        "Source: WKO, collected 2026-12-01",
        "https://wko.at/foo",
    ]
    assert org["first_contact_basis"] == "postal_or_in_person_only"

    async with session_factory() as session:
        events = (
            await session.scalars(
                select(DealStageEvent).where(DealStageEvent.deal_id == UUID(data["deal"]["id"]))
            )
        ).all()
        assert [(e.from_stage, e.to_stage) for e in events] == [(None, "draft")]


async def test_promote_with_a_custom_title_and_a_sparse_lead(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    response = await client.post(
        f"/leads/{lead}/promote", json={"deal_title": "  Intro  "}, headers=alice.headers
    )
    assert response.status_code == 201, response.text
    assert response.json()["deal"]["title"] == "Intro"
    assert response.json()["deal"]["notes"] is None


async def test_promote_rejects_a_blank_title(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    response = await client.post(
        f"/leads/{lead}/promote", json={"deal_title": "   "}, headers=alice.headers
    )
    assert response.status_code == 422
    assert await _counts(session_factory, alice) == (0, 0)


async def test_promote_into_an_existing_organization(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice, industry="IT")
    org = await _org(session_factory, alice, industry="Retail")
    response = await client.post(
        f"/leads/{lead}/promote", json={"organization_id": str(org)}, headers=alice.headers
    )
    assert response.status_code == 201, response.text
    assert response.json()["deal"]["organization_id"] == str(org)
    assert response.json()["lead"]["promoted_organization_id"] == str(org)
    assert await _counts(session_factory, alice) == (1, 1)
    fetched = await client.get(f"/organizations/{org}", headers=alice.headers)
    assert fetched.json()["industry"] == "Retail"


async def test_promote_refusals_write_nothing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    done = await _lead(session_factory, alice, company_name="Done")
    assert (
        await client.post(f"/leads/{done}/promote", json={}, headers=alice.headers)
    ).status_code == 201
    before = await _counts(session_factory, alice)

    dnc = await _lead(session_factory, alice, company_name="Dnc", status="dnc")
    await _block(session_factory, alice, "Blocked GmbH")
    blocked = await _lead(session_factory, alice, company_name="BLOCKED  gmbh")
    plain = await _lead(session_factory, alice, company_name="Plain")
    archived = await _org(session_factory, alice, name="Old", archived_at=datetime.now(UTC))
    dnc_org = await _org(session_factory, alice, name="Nope", do_not_contact=True)
    lookalike = await _lead(session_factory, alice, company_name="Nope")
    before = (before[0] + 2, before[1])

    for lead, body in [
        (done, {}),
        (dnc, {}),
        (blocked, {}),
        (plain, {"organization_id": str(archived)}),
        (plain, {"organization_id": str(dnc_org)}),
        (lookalike, {}),
    ]:
        response = await client.post(f"/leads/{lead}/promote", json=body, headers=alice.headers)
        assert response.status_code == 409, response.text
        assert await _counts(session_factory, alice) == before


async def test_promote_is_scoped_to_the_caller(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    theirs = await _lead(session_factory, bob)
    mine = await _lead(session_factory, alice)
    bobs_org = await _org(session_factory, bob)
    assert (
        await client.post(f"/leads/{theirs}/promote", json={}, headers=alice.headers)
    ).status_code == 404
    response = await client.post(
        f"/leads/{mine}/promote", json={"organization_id": str(bobs_org)}, headers=alice.headers
    )
    assert response.status_code == 404
    assert (
        await client.get(f"/leads/{theirs}/organization-matches", headers=alice.headers)
    ).status_code == 404
    assert await _counts(session_factory, alice) == (0, 0)
    assert await _counts(session_factory, bob) == (1, 0)


async def test_promote_endpoints_refuse_anonymous_calls(client: AsyncClient) -> None:
    assert (await client.post(f"/leads/{UUID(int=1)}/promote", json={})).status_code == 401
    assert (await client.get(f"/leads/{UUID(int=1)}/organization-matches")).status_code == 401


async def test_a_failed_promote_leaves_nothing_behind(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise HTTPException(status_code=422, detail="nope")

    monkeypatch.setattr(deals_router, "apply_create", boom)
    lead = await _lead(session_factory, alice)
    response = await client.post(f"/leads/{lead}/promote", json={}, headers=alice.headers)
    assert response.status_code == 422
    assert await _counts(session_factory, alice) == (0, 0)
    assert (await client.get(f"/leads/{lead}", headers=alice.headers)).json()[
        "promoted_organization_id"
    ] is None


async def test_two_simultaneous_promotes_create_one_organization_and_deal(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    responses = await asyncio.gather(
        client.post(f"/leads/{lead}/promote", json={}, headers=alice.headers),
        client.post(f"/leads/{lead}/promote", json={}, headers=alice.headers),
    )
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert await _counts(session_factory, alice) == (1, 1)


async def test_a_lead_whose_organization_was_erased_can_be_promoted_again(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    first = await client.post(f"/leads/{lead}/promote", json={}, headers=alice.headers)
    org_id = first.json()["lead"]["promoted_organization_id"]
    async with session_factory() as session:
        await session.execute(delete(Deal).where(Deal.user_id == alice.id))
        await session.execute(delete(Organization).where(Organization.id == UUID(org_id)))
        await session.commit()
    again = await client.post(f"/leads/{lead}/promote", json={}, headers=alice.headers)
    assert again.status_code == 201, again.text
    assert again.json()["lead"]["promoted_organization_id"] != org_id


async def test_organization_matches(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    lead = await _lead(session_factory, alice, company_name="Foo GmbH", domain="foo.at")
    by_name = await _org(session_factory, alice, name="FOO")
    by_domain = await _org(session_factory, alice, name="Other", domain="https://www.foo.at/")
    await _org(session_factory, alice, name="Unrelated", domain="bar.at")
    await _org(session_factory, alice, name="Foo", archived_at=datetime.now(UTC))
    await _org(session_factory, bob, name="Foo")
    response = await client.get(f"/leads/{lead}/organization-matches", headers=alice.headers)
    assert response.status_code == 200
    assert [m["id"] for m in response.json()] == [str(by_name), str(by_domain)]
    assert set(response.json()[0]) == {"id", "name", "domain", "do_not_contact"}


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("foo.at", "foo.at"),
        ("https://www.Foo.at/", "foo.at"),
        ("http://foo.at/about?x=1", "foo.at"),
        ("www.foo.at", "foo.at"),
        ("https://www.foo.at:443/x", "foo.at"),
        ("https://user:pw@foo.at:8080", "foo.at"),
        ("  ", None),
        ("", None),
        (None, None),
    ],
)
def test_domain_key(raw: str | None, key: str | None) -> None:
    assert domain_key(raw) == key
