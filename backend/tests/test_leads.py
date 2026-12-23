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

from app.audit import AuditEvent
from app.leads import (
    add_years,
    company_key,
    domain_key,
    is_blocked,
    normalize_fn,
    same_company,
)
from app.models import Deal, DealStageEvent
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter import Letter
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


async def test_anonymous_writes_are_refused(client: AsyncClient) -> None:
    assert (await client.post("/leads/blocks", json={"company_name": "Foo"})).status_code == 401
    assert (await client.delete(f"/leads/blocks/{UUID(int=1)}")).status_code == 401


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
    assert set(response.json()[0]) == {"id", "name", "domain", "do_not_contact", "matched_by"}
    assert [m["matched_by"] for m in response.json()] == [["name"], ["domain"]]


@pytest.mark.parametrize(
    "notes",
    [
        "Firmenbuch: 299732h\nSource: WKO, collected 2026-12-01",
        "Firmenbuch: FN 299732 h | Source: lead-gen",
        "Source: lead-gen | Firmenbuch: 299732h | https://foo.at",
    ],
)
async def test_organization_matches_by_the_firmenbuch_number_in_the_notes(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    notes: str,
) -> None:
    lead = await _lead(session_factory, alice, company_name="Foo", firmenbuch_number="299732h")
    org = await _org(session_factory, alice, name="Totally different", notes=notes)
    await _org(session_factory, alice, name="Other", notes="Firmenbuch: 111111a")
    response = await client.get(f"/leads/{lead}/organization-matches", headers=alice.headers)
    assert [(m["id"], m["matched_by"]) for m in response.json()] == [(str(org), ["firmenbuch"])]


async def test_a_match_lists_every_reason(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(
        session_factory, alice, company_name="Foo", domain="foo.at", firmenbuch_number="299732h"
    )
    await _org(
        session_factory, alice, name="Foo GmbH", domain="www.foo.at", notes="Firmenbuch: 299732h"
    )
    response = await client.get(f"/leads/{lead}/organization-matches", headers=alice.headers)
    assert response.json()[0]["matched_by"] == ["firmenbuch", "name", "domain"]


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


# Objections (#537).


async def _post_block(client: AsyncClient, account: Account, **body: Any) -> Any:
    return await client.post("/leads/blocks", json=body, headers=account.headers)


async def _candidate_names(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> list[str]:
    async with session_factory() as session:
        rows = await session.scalars(
            select(LeadCandidate.company_name).where(LeadCandidate.user_id == account.id)
        )
        return sorted(rows)


async def test_blocking_erases_the_candidate_in_any_spelling_and_nothing_else(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    await _lead(session_factory, alice, company_name="Foo GmbH")
    await _lead(session_factory, alice, company_name="FOO  Ges.m.b.H.")
    await _lead(session_factory, alice, company_name="Bar GmbH")
    await _lead(session_factory, bob, company_name="Foo GmbH")

    response = await _post_block(
        client, alice, company_name=" Foo ", reason="objection", note="Letter of 1 Dec"
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["company_name"], body["reason"], body["note"]) == (
        "Foo",
        "objection",
        "Letter of 1 Dec",
    )
    today = datetime.now(UTC).date()
    assert body["blocked_at"].startswith(today.isoformat())
    assert body["expires_on"] == add_years(today, 3).isoformat()
    assert await _candidate_names(session_factory, alice) == ["Bar GmbH"]
    assert await _candidate_names(session_factory, bob) == ["Foo GmbH"]
    async with session_factory() as session:
        assert await is_blocked(session, alice.id, "foo gmbh")
        assert not await is_blocked(session, bob.id, "foo gmbh")


async def test_a_promoted_candidate_keeps_its_organization_marked_do_not_contact(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    async with session_factory() as session:
        org = Organization(user_id=alice.id, name="Foo GmbH")
        archived = Organization(user_id=alice.id, name="Foo Old", archived_at=datetime.now(UTC))
        session.add_all([org, archived])
        await session.flush()
        org_id, archived_id = org.id, archived.id
        await session.commit()
    await _lead(session_factory, alice, company_name="Foo GmbH", promoted_organization_id=org_id)
    await _lead(session_factory, alice, company_name="Foo", promoted_organization_id=archived_id)

    assert (await _post_block(client, alice, company_name="Foo")).status_code == 201

    assert await _candidate_names(session_factory, alice) == []
    async with session_factory() as session:
        for org_pk in (org_id, archived_id):
            kept = await session.get(Organization, org_pk)
            assert kept is not None and kept.do_not_contact is True
            events = list(
                await session.scalars(select(AuditEvent).where(AuditEvent.entity_id == org_pk))
            )
            assert [e.changes for e in events] == [{"do_not_contact": {"old": False, "new": True}}]


async def test_a_company_that_is_no_candidate_can_be_blocked_and_posting_again_updates(
    client: AsyncClient, alice: Account
) -> None:
    first = await _post_block(client, alice, company_name="Foo", reason="other", note="a")
    second = await _post_block(
        client, alice, company_name="foo GmbH", reason="objection", blocked_on="2026-01-02"
    )

    assert (first.status_code, second.status_code) == (201, 201)
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["reason"] == "objection"
    assert second.json()["blocked_at"].startswith("2026-01-02")
    listed = await client.get("/leads/blocks", headers=alice.headers)
    assert listed.json()["total"] == 1


async def test_an_objection_is_never_replaced_by_a_weaker_reason(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    await _post_block(client, alice, company_name="Foo", reason="objection", note="keep")
    await _lead(session_factory, alice, company_name="Foo GmbH")

    response = await _post_block(client, alice, company_name="Foo", reason="other", note="x")

    assert response.status_code == 409
    block = (await client.get("/leads/blocks", headers=alice.headers)).json()["items"][0]
    assert (block["reason"], block["note"]) == ("objection", "keep")
    # Nothing else changed either: the candidate was added after the objection
    # and the refused request deleted nothing.
    assert await _candidate_names(session_factory, alice) == ["Foo GmbH"]


@pytest.mark.parametrize(
    "body",
    [
        {"company_name": "  "},
        {"company_name": ""},
        {"company_name": "Foo", "blocked_on": "2999-01-01"},
        {"company_name": "Foo", "reason": "whim"},
    ],
)
async def test_an_invalid_block_is_a_422(
    client: AsyncClient, alice: Account, body: dict[str, Any]
) -> None:
    assert (await _post_block(client, alice, **body)).status_code == 422


async def test_a_block_can_be_removed_by_its_owner_only(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    mine = (await _post_block(client, alice, company_name="Foo")).json()["id"]

    assert (await client.delete(f"/leads/blocks/{mine}", headers=bob.headers)).status_code == 404
    assert (await client.delete(f"/leads/blocks/{mine}", headers=alice.headers)).status_code == 204
    assert (await client.delete(f"/leads/blocks/{mine}", headers=alice.headers)).status_code == 404
    assert (await client.get("/leads/blocks", headers=alice.headers)).json()["total"] == 0


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (("Foo GmbH", None, None), ("FOO", None, None), True),
        (("Foo GmbH", None, "8010"), ("foo gmbh", None, "8010"), True),
        (("Foo GmbH", None, "8010"), ("Foo GmbH", None, None), True),
        (("Foo GmbH", None, "8010"), ("Foo GmbH", None, "1010"), False),
        (("Foo GmbH", "111111a", None), ("Foo GmbH", "222222b", None), False),
        (("Foo GmbH", "111111a", None), ("Foo GmbH", None, None), True),
        (("Foo GmbH", "111111a", "8010"), ("Other", "111111a", "1010"), True),
        (("Foo GmbH", None, None), ("Bar GmbH", None, None), False),
    ],
)
def test_same_company(
    a: tuple[str, str | None, str | None], b: tuple[str, str | None, str | None], expected: bool
) -> None:
    def call(x: tuple[str, str | None, str | None], y: tuple[str, str | None, str | None]) -> bool:
        return same_company(
            name_a=x[0],
            firmenbuch_a=x[1],
            postcode_a=x[2],
            name_b=y[0],
            firmenbuch_b=y[1],
            postcode_b=y[2],
        )

    assert call(a, b) is expected
    assert call(b, a) is expected


# --- link (#568) -----------------------------------------------------------


async def _link(client: AsyncClient, account: Account, lead: UUID, org: UUID | str) -> Any:
    return await client.post(
        f"/leads/{lead}/link", json={"organization_id": str(org)}, headers=account.headers
    )


async def test_link_sets_the_link_and_creates_nothing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice, status="contacted")
    org = await _org(session_factory, alice, name="Acme")
    before = await _counts(session_factory, alice)

    response = await _link(client, alice, lead, org)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["promoted_organization_id"] == str(org)
    assert body["organization_name"] == "Acme"
    assert body["status"] == "contacted"
    assert body["open_deal"] is None
    assert body["last_activity_on"] is None
    assert await _counts(session_factory, alice) == before
    detail = await client.get(f"/leads/{lead}", headers=alice.headers)
    assert detail.json()["promoted_organization_id"] == str(org)


async def test_link_refusals_write_nothing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    org = await _org(session_factory, alice, name="Acme")
    other = await _org(session_factory, alice, name="Other")
    linked = await _lead(
        session_factory, alice, company_name="Linked", promoted_organization_id=other
    )
    dnc = await _lead(session_factory, alice, company_name="Dnc", status="dnc")
    await _block(session_factory, alice, "Blocked GmbH")
    blocked = await _lead(session_factory, alice, company_name="BLOCKED  gmbh")
    plain = await _lead(session_factory, alice, company_name="Plain")
    archived = await _org(session_factory, alice, name="Old", archived_at=datetime.now(UTC))
    dnc_org = await _org(session_factory, alice, name="Nope", do_not_contact=True)
    before = await _counts(session_factory, alice)

    for lead, target in [
        (linked, org),
        (dnc, org),
        (blocked, org),
        (plain, archived),
        (plain, dnc_org),
    ]:
        response = await _link(client, alice, lead, target)
        assert response.status_code == 409, response.text
    assert await _counts(session_factory, alice) == before
    detail = await client.get(f"/leads/{linked}", headers=alice.headers)
    assert detail.json()["promoted_organization_id"] == str(other)
    for lead in (dnc, blocked, plain):
        detail = await client.get(f"/leads/{lead}", headers=alice.headers)
        assert detail.json()["promoted_organization_id"] is None


async def test_link_is_scoped_to_the_caller(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    theirs = await _lead(session_factory, bob, company_name="Theirs")
    mine = await _lead(session_factory, alice, company_name="Mine")
    bobs_org = await _org(session_factory, bob, name="Bobs")
    mine_org = await _org(session_factory, alice, name="Mine")

    assert (await _link(client, alice, theirs, mine_org)).status_code == 404
    assert (await _link(client, alice, mine, bobs_org)).status_code == 404
    assert (await _link(client, alice, mine, UUID(int=1))).status_code == 404
    assert (await _link(client, alice, UUID(int=1), mine_org)).status_code == 404
    detail = await client.get(f"/leads/{mine}", headers=alice.headers)
    assert detail.json()["promoted_organization_id"] is None


async def test_link_refuses_anonymous_calls(client: AsyncClient) -> None:
    response = await client.post(
        f"/leads/{UUID(int=1)}/link", json={"organization_id": str(UUID(int=2))}
    )
    assert response.status_code == 401


async def test_two_simultaneous_links_give_one_success(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    org = await _org(session_factory, alice)
    other = await _org(session_factory, alice, name="Other")
    responses = await asyncio.gather(
        _link(client, alice, lead, org), _link(client, alice, lead, other)
    )
    assert sorted(r.status_code for r in responses) == [200, 409]


async def test_a_linked_lead_cannot_be_promoted(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    org = await _org(session_factory, alice)
    assert (await _link(client, alice, lead, org)).status_code == 200
    again = await client.post(f"/leads/{lead}/promote", json={}, headers=alice.headers)
    assert again.status_code == 409


async def _sent_letter(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    org: UUID,
    *,
    sent_on: date | None,
) -> None:
    async with session_factory() as session:
        deal = Deal(
            user_id=account.id,
            title="Outreach",
            stage="lead",
            organization_id=org,
            stage_changed_at=datetime.now(UTC),
        )
        session.add(deal)
        await session.flush()
        session.add(Letter(user_id=account.id, deal_id=deal.id, sent_on=sent_on))
        await session.commit()


async def test_linking_to_an_organization_with_sent_letters_sets_contacted_at_the_first(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    org = await _org(session_factory, alice)
    await _sent_letter(session_factory, alice, org, sent_on=date(2026, 11, 20))
    await _sent_letter(session_factory, alice, org, sent_on=date(2026, 10, 5))
    await _sent_letter(session_factory, alice, org, sent_on=None)

    response = await _link(client, alice, lead, org)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "contacted"
    assert response.json()["contacted_at"].startswith("2026-10-05")
    assert response.json()["last_activity_on"] == "2026-11-20"


async def test_a_planned_letter_does_not_make_a_linked_lead_contacted(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    lead = await _lead(session_factory, alice)
    org = await _org(session_factory, alice)
    await _sent_letter(session_factory, alice, org, sent_on=None)
    response = await _link(client, alice, lead, org)
    assert response.json()["status"] == "checked"
    assert response.json()["contacted_at"] is None
