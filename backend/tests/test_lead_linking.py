"""`link-leads`: link the candidates that are already organizations (#568)."""

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.lead_linking import link_existing
from app.leads import company_key
from app.models import Deal
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter import Letter
from app.models.organization import Organization
from tests.conftest import Account


async def _org(
    session_factory: async_sessionmaker[AsyncSession], account: Account, name: str, **fields: Any
) -> UUID:
    async with session_factory() as session:
        org = Organization(user_id=account.id, name=name, **fields)
        session.add(org)
        await session.commit()
        return org.id


async def _lead(
    session_factory: async_sessionmaker[AsyncSession], account: Account, name: str, **fields: Any
) -> UUID:
    values: dict[str, Any] = {"source": "WKO", "collected_on": date(2026, 12, 1), **fields}
    async with session_factory() as session:
        lead = LeadCandidate(user_id=account.id, company_name=name, **values)
        session.add(lead)
        await session.commit()
        return lead.id


async def _links(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> dict[str, UUID | None]:
    async with session_factory() as session:
        rows = await session.scalars(
            select(LeadCandidate).where(LeadCandidate.user_id == account.id)
        )
        return {r.company_name: r.promoted_organization_id for r in rows}


async def _run(
    session_factory: async_sessionmaker[AsyncSession], account: Account, *, apply: bool
) -> Any:
    async with session_factory() as session:
        return await link_existing(session, account.id, apply=apply)


@pytest.mark.parametrize(
    ("lead_fields", "org_name", "org_fields", "reason"),
    [
        ({}, "ACME gmbh", {}, "name"),
        ({"domain": "https://acme.at/"}, "Different", {"domain": "www.acme.at"}, "domain"),
        (
            {"firmenbuch_number": "299732h"},
            "Different",
            {"notes": "Source: x | Firmenbuch: FN 299732 h"},
            "firmenbuch",
        ),
    ],
)
async def test_a_single_match_by_each_reason_is_linked(
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    lead_fields: dict[str, Any],
    org_name: str,
    org_fields: dict[str, Any],
    reason: str,
) -> None:
    org = await _org(session_factory, alice, org_name, **org_fields)
    await _lead(session_factory, alice, "Acme", **lead_fields)

    report = await _run(session_factory, alice, apply=True)

    assert report.linked == [("Acme", org_name, [reason])]
    assert await _links(session_factory, alice) == {"Acme": org}


async def test_the_dry_run_reports_what_apply_does_and_writes_nothing(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice, "Acme")
    await _lead(session_factory, alice, "Acme GmbH")
    await _lead(session_factory, alice, "Nobody", status="contacted")
    await _lead(session_factory, alice, "Nobody else")

    dry = await _run(session_factory, alice, apply=False)
    assert await _links(session_factory, alice) == {
        "Acme GmbH": None,
        "Nobody": None,
        "Nobody else": None,
    }
    applied = await _run(session_factory, alice, apply=True)

    assert dry.lines(apply=False)[:-1] == applied.lines(apply=True)[:-1]
    assert applied.read == 3 and len(applied.linked) == 1
    assert applied.without_match == 2
    assert applied.contacted_without_match == ["Nobody"]
    assert (await _links(session_factory, alice))["Acme GmbH"] == org
    assert dry.lines(apply=False)[-1].startswith("Dry run")


async def test_a_second_apply_links_nothing(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _org(session_factory, alice, "Acme")
    await _lead(session_factory, alice, "Acme")
    assert len((await _run(session_factory, alice, apply=True)).linked) == 1
    again = await _run(session_factory, alice, apply=True)
    assert again.read == 0 and again.linked == []


async def test_a_checked_lead_with_a_sent_letter_becomes_contacted(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice, "Acme")
    lead = await _lead(session_factory, alice, "Acme")
    async with session_factory() as session:
        deal = Deal(
            user_id=alice.id,
            title="Outreach",
            stage="lead",
            organization_id=org,
            stage_changed_at=datetime.now(UTC),
        )
        session.add(deal)
        await session.flush()
        session.add(Letter(user_id=alice.id, deal_id=deal.id, sent_on=date(2026, 10, 5)))
        await session.commit()

    report = await _run(session_factory, alice, apply=True)

    assert report.set_contacted == 1
    async with session_factory() as session:
        row = await session.get(LeadCandidate, lead)
        assert row is not None and row.status == "contacted"
        assert row.contacted_at is not None and row.contacted_at.date() == date(2026, 10, 5)


async def test_several_matching_organizations_are_ambiguous(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _org(session_factory, alice, "Acme")
    await _org(session_factory, alice, "Other", domain="acme.at")
    await _lead(session_factory, alice, "Acme", domain="acme.at")

    report = await _run(session_factory, alice, apply=True)

    assert report.linked == []
    assert len(report.ambiguous) == 1 and "several organizations" in report.ambiguous[0][1]
    assert set((await _links(session_factory, alice)).values()) == {None}


async def test_differing_firmenbuch_numbers_are_ambiguous(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _org(session_factory, alice, "Acme", notes="Firmenbuch: 111111a")
    await _lead(session_factory, alice, "Acme", firmenbuch_number="299732h")
    report = await _run(session_factory, alice, apply=True)
    assert report.linked == []
    assert "another Firmenbuch number" in report.ambiguous[0][1]


async def test_several_leads_for_one_organization_are_all_left_alone(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _org(session_factory, alice, "Acme")
    await _lead(session_factory, alice, "Acme GmbH")
    await _lead(session_factory, alice, "ACME")
    report = await _run(session_factory, alice, apply=True)
    assert report.linked == []
    assert len(report.ambiguous) == 2


async def test_an_organization_another_lead_is_linked_to_is_left_alone(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice, "Acme")
    await _lead(session_factory, alice, "Other lead", promoted_organization_id=org)
    await _lead(session_factory, alice, "ACME")
    report = await _run(session_factory, alice, apply=True)
    assert report.linked == []
    assert "already linked" in report.ambiguous[0][1]


async def test_dnc_blocked_and_do_not_contact_are_refused(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _org(session_factory, alice, "Dnc Lead")
    await _org(session_factory, alice, "Blocked")
    await _org(session_factory, alice, "Nope", do_not_contact=True)
    await _lead(session_factory, alice, "Dnc Lead", status="dnc")
    await _lead(session_factory, alice, "Blocked")
    async with session_factory() as session:
        session.add(
            LeadBlock(
                user_id=alice.id,
                name_key=company_key("Blocked"),
                company_name="Blocked",
                reason="other",
            )
        )
        await session.commit()
    await _lead(session_factory, alice, "Nope")

    report = await _run(session_factory, alice, apply=True)

    assert report.linked == []
    assert sorted(name for name, _ in report.refused) == ["Blocked", "Dnc Lead", "Nope"]


async def test_archived_organizations_and_other_users_data_are_ignored(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _org(session_factory, alice, "Acme", archived_at=datetime.now(UTC))
    await _org(session_factory, bob, "Beta")
    await _lead(session_factory, alice, "Acme")
    await _lead(session_factory, alice, "Beta")
    bobs = await _lead(session_factory, bob, "Acme")

    report = await _run(session_factory, alice, apply=True)

    assert report.read == 2 and report.linked == []
    async with session_factory() as session:
        row = await session.get(LeadCandidate, bobs)
        assert row is not None and row.promoted_organization_id is None


async def test_a_failure_writes_nothing(
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _org(session_factory, alice, "Acme")
    await _org(session_factory, alice, "Beta")
    await _lead(session_factory, alice, "Acme")
    await _lead(session_factory, alice, "Beta")
    real = link_existing.__globals__["link_lead"]
    calls = 0

    async def flaky(session: AsyncSession, lead: LeadCandidate, org: Organization) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("boom")
        return await real(session, lead, org)

    monkeypatch.setattr("app.lead_linking.link_lead", flaky)
    with pytest.raises(RuntimeError):
        await _run(session_factory, alice, apply=True)

    assert set((await _links(session_factory, alice)).values()) == {None}
