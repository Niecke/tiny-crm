"""A linked lead shows its organization's open deal and last activity, and a
letter or mail that goes out moves it to `contacted` (#568)."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx2 import AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.main import app
from app.models import Deal, Interaction
from app.models.contact import Contact
from app.models.lead import LeadCandidate
from app.models.letter import Letter
from app.models.organization import Organization
from app.routers.briefing import current_time
from tests.conftest import Account, create_resource

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clock() -> Any:
    app.dependency_overrides[current_time] = lambda: NOW
    yield
    app.dependency_overrides.pop(current_time, None)


async def _org(
    session_factory: async_sessionmaker[AsyncSession], account: Account, name: str = "Acme"
) -> UUID:
    async with session_factory() as session:
        org = Organization(user_id=account.id, name=name)
        session.add(org)
        await session.commit()
        return org.id


async def _lead(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    org: UUID | None,
    **fields: Any,
) -> UUID:
    values: dict[str, Any] = {
        "company_name": "Acme",
        "source": "WKO",
        "collected_on": date(2026, 12, 1),
        "promoted_organization_id": org,
    }
    values.update(fields)
    async with session_factory() as session:
        lead = LeadCandidate(user_id=account.id, **values)
        session.add(lead)
        await session.commit()
        return lead.id


async def _deal(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    *,
    org: UUID | None = None,
    contact: UUID | None = None,
    title: str = "Outreach",
    stage: str = "draft",
    source: str | None = "outbound",
    created_at: datetime | None = None,
    archived: bool = False,
) -> UUID:
    async with session_factory() as session:
        deal = Deal(
            user_id=account.id,
            title=title,
            stage=stage,
            source=source,
            organization_id=org,
            contact_id=contact,
            stage_changed_at=NOW,
            archived_at=NOW if archived else None,
        )
        if created_at is not None:
            deal.created_at = created_at
        session.add(deal)
        await session.commit()
        return deal.id


async def _contact(
    session_factory: async_sessionmaker[AsyncSession], account: Account, org: UUID
) -> UUID:
    async with session_factory() as session:
        contact = Contact(user_id=account.id, name="Erika Muster", organization_id=org)
        session.add(contact)
        await session.commit()
        return contact.id


async def _interaction(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    *,
    deal: UUID | None = None,
    org: UUID | None = None,
    contact: UUID | None = None,
    at: datetime,
    done: bool = True,
    archived: bool = False,
) -> None:
    async with session_factory() as session:
        row = Interaction(
            user_id=account.id,
            kind="call",
            subject="x",
            occurred_at=at,
            done=done,
            archived_at=NOW if archived else None,
            deals=[d] if deal and (d := await session.get(Deal, deal)) else [],
            organizations=[o] if org and (o := await session.get(Organization, org)) else [],
            contacts=[c] if contact and (c := await session.get(Contact, contact)) else [],
        )
        session.add(row)
        await session.commit()


async def _read(client: AsyncClient, account: Account, lead: UUID) -> dict[str, Any]:
    response = await client.get(f"/leads/{lead}", headers=account.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# --- open_deal -------------------------------------------------------------


async def test_open_deal_is_the_newest_open_outbound_deal(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    day = timedelta(days=1)
    await _deal(session_factory, alice, org=org, title="Old", created_at=NOW - 3 * day)
    newest = await _deal(
        session_factory, alice, org=org, title="Newest", stage="lead", created_at=NOW - day
    )
    await _deal(session_factory, alice, org=org, title="Archived", archived=True, created_at=NOW)
    await _deal(session_factory, alice, org=org, title="Lost", stage="lost", created_at=NOW)
    await _deal(session_factory, alice, org=org, title="Won", stage="won", created_at=NOW)
    await _deal(session_factory, alice, org=org, title="Inbound", source="inbound", created_at=NOW)

    body = await _read(client, alice, lead)

    assert body["open_deal"] == {"id": str(newest), "title": "Newest", "stage": "lead"}


async def test_there_is_no_open_deal_when_every_deal_is_decided_or_inbound(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    await _deal(session_factory, alice, org=org, stage="lost")
    await _deal(session_factory, alice, org=org, source="inbound")
    assert (await _read(client, alice, lead))["open_deal"] is None


async def test_open_deal_is_found_through_the_contact(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    contact = await _contact(session_factory, alice, org)
    deal = await _deal(session_factory, alice, contact=contact, title="Via contact")
    body = await _read(client, alice, lead)
    assert body["open_deal"]["id"] == str(deal)


async def test_another_users_deal_is_not_shown(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    # Bob's deal on Alice's organization: only possible by hand, never by API.
    await _deal(session_factory, bob, org=org)
    body = await _read(client, alice, lead)
    assert body["open_deal"] is None


async def test_an_unlinked_lead_has_no_deal_and_no_activity(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    lead = await _lead(session_factory, alice, None)
    body = await _read(client, alice, lead)
    assert body["open_deal"] is None
    assert body["last_activity_on"] is None


# --- last_activity_on ------------------------------------------------------


async def test_last_activity_is_the_latest_of_letters_and_interactions(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    deal = await _deal(session_factory, alice, org=org)
    contact = await _contact(session_factory, alice, org)
    await _interaction(
        session_factory, alice, deal=deal, at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    )
    await _interaction(
        session_factory, alice, contact=contact, at=datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    )
    await _interaction(session_factory, alice, org=org, at=datetime(2026, 12, 5, 9, 0, tzinfo=UTC))
    async with session_factory() as session:
        session.add(Letter(user_id=alice.id, deal_id=deal, sent_on=date(2026, 12, 8)))
        await session.commit()

    assert (await _read(client, alice, lead))["last_activity_on"] == "2026-12-10"

    async with session_factory() as session:
        session.add(Letter(user_id=alice.id, deal_id=deal, sent_on=date(2026, 12, 15)))
        await session.commit()
    assert (await _read(client, alice, lead))["last_activity_on"] == "2026-12-15"


async def test_last_activity_ignores_planned_future_and_archived_entries(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    await _interaction(session_factory, alice, org=org, at=datetime(2026, 12, 2, 9, tzinfo=UTC))
    await _interaction(
        session_factory, alice, org=org, at=datetime(2026, 12, 3, 9, tzinfo=UTC), done=False
    )
    await _interaction(session_factory, alice, org=org, at=datetime.now(UTC) + timedelta(days=3))
    await _interaction(
        session_factory, alice, org=org, at=datetime(2026, 12, 4, 9, tzinfo=UTC), archived=True
    )
    assert (await _read(client, alice, lead))["last_activity_on"] == "2026-12-02"


async def test_last_activity_is_a_day_in_the_briefing_time_zone(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    # 23:30 UTC is already the next day in Europe/Berlin.
    await _interaction(
        session_factory, alice, org=org, at=datetime(2026, 12, 2, 23, 30, tzinfo=UTC)
    )
    assert (await _read(client, alice, lead))["last_activity_on"] == "2026-12-03"


# --- list ------------------------------------------------------------------


async def test_the_list_agrees_with_the_detail_and_costs_a_fixed_number_of_queries(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async def build(n: int) -> list[UUID]:
        leads = []
        for i in range(n):
            org = await _org(session_factory, alice, name=f"Org {i}-{n}")
            leads.append(await _lead(session_factory, alice, org, company_name=f"Lead {i}-{n}"))
            deal = await _deal(session_factory, alice, org=org, title=f"Deal {i}")
            await _interaction(
                session_factory, alice, deal=deal, at=datetime(2026, 12, 1 + i, 9, tzinfo=UTC)
            )
        return leads

    statements = 0

    def count(*_: Any) -> None:
        nonlocal statements
        statements += 1

    engine = session_factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", count)
    try:
        counts = []
        for n in (1, 4):
            leads = await build(n)
            statements = 0
            response = await client.get("/leads/", headers=alice.headers)
            assert response.status_code == 200
            counts.append(statements)
        assert counts[0] == counts[1]
    finally:
        event.remove(engine, "before_cursor_execute", count)

    items = {row["id"]: row for row in response.json()["items"]}
    for lead in leads:
        assert items[str(lead)] == await _read(client, alice, lead)
        assert items[str(lead)]["open_deal"] is not None
        assert items[str(lead)]["last_activity_on"] is not None


# --- contacted by sending ---------------------------------------------------


async def _status(
    session_factory: async_sessionmaker[AsyncSession], lead: UUID
) -> tuple[str, datetime | None]:
    async with session_factory() as session:
        row = await session.get(LeadCandidate, lead)
        assert row is not None
        return row.status, row.contacted_at


async def _log(client: AsyncClient, account: Account, deal: UUID, **fields: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kind": "email",
        "subject": "Hello",
        "occurred_at": "2026-12-18T09:30:00+00:00",
        "done": True,
        "deal_ids": [str(deal)],
    }
    payload.update(fields)
    return await create_resource(client, account, "/interactions/", payload)


@pytest.mark.parametrize("kind", ["email", "letter"])
async def test_a_sent_outbound_letter_or_mail_makes_a_checked_lead_contacted(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    kind: str,
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    deal = await _deal(session_factory, alice, org=org)

    await _log(client, alice, deal, kind=kind)

    status, at = await _status(session_factory, lead)
    assert status == "contacted"
    assert at == datetime(2026, 12, 18, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "call"},
        {"kind": "meeting"},
        {"done": False, "occurred_at": "2027-01-10T09:00:00+00:00"},
        {"direction": "inbound"},
    ],
)
async def test_other_entries_do_not_make_a_lead_contacted(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    fields: dict[str, Any],
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    deal = await _deal(session_factory, alice, org=org)
    await _log(client, alice, deal, **fields)
    assert (await _status(session_factory, lead))[0] == "checked"


async def test_marking_a_planned_mail_done_makes_the_lead_contacted(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    deal = await _deal(session_factory, alice, org=org)
    planned = await _log(client, alice, deal, done=False, occurred_at="2027-01-10T09:00:00+00:00")
    assert (await _status(session_factory, lead))[0] == "checked"

    response = await client.patch(
        f"/interactions/{planned['id']}",
        json={"version": planned["version"], "done": True},
        headers=alice.headers,
    )

    assert response.status_code == 200, response.text
    assert (await _status(session_factory, lead))[0] == "contacted"


async def test_an_existing_date_and_a_dnc_lead_stay(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    first = datetime(2026, 6, 1, tzinfo=UTC)
    contacted = await _lead(
        session_factory, alice, org, status="contacted", contacted_at=first, company_name="A"
    )
    dnc = await _lead(session_factory, alice, org, status="dnc", company_name="B")
    deal = await _deal(session_factory, alice, org=org)

    await _log(client, alice, deal)

    assert await _status(session_factory, contacted) == ("contacted", first)
    assert (await _status(session_factory, dnc))[0] == "dnc"


async def test_another_users_lead_is_untouched(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    org = await _org(session_factory, alice)
    theirs = await _lead(session_factory, bob, org)
    deal = await _deal(session_factory, alice, org=org)
    await _log(client, alice, deal)
    assert (await _status(session_factory, theirs))[0] == "checked"


async def test_sending_a_letter_makes_the_lead_contacted(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    deal = await _deal(session_factory, alice, org=org)
    letter = await create_resource(client, alice, "/letters/", {"deal_id": str(deal)})
    filled = await client.patch(
        f"/letters/{letter['id']}",
        json={
            "version": letter["version"],
            "recipient_company": "Acme",
            "subject": "Hello",
            "body": "Text",
        },
        headers=alice.headers,
    )
    assert filled.status_code == 200, filled.text

    sent = await client.post(
        f"/letters/{letter['id']}/send",
        json={"version": filled.json()["version"], "sent_on": "2026-12-18"},
        headers=alice.headers,
    )

    assert sent.status_code == 200, sent.text
    assert (await _status(session_factory, lead))[0] == "contacted"


async def test_sending_a_letter_on_a_reused_interaction_makes_the_lead_contacted(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    deal = await _deal(session_factory, alice, org=org)
    # Logged before the lead was linked, and linked without `link_lead`.
    await _log(client, alice, deal, kind="letter", occurred_at="2026-12-18T09:30:00+01:00")
    lead = await _lead(session_factory, alice, org)
    letter = await create_resource(client, alice, "/letters/", {"deal_id": str(deal)})
    filled = await client.patch(
        f"/letters/{letter['id']}",
        json={
            "version": letter["version"],
            "recipient_company": "Acme",
            "subject": "Hello",
            "body": "Text",
        },
        headers=alice.headers,
    )
    sent = await client.post(
        f"/letters/{letter['id']}/send",
        json={"version": filled.json()["version"], "sent_on": "2026-12-18"},
        headers=alice.headers,
    )
    assert sent.status_code == 200, sent.text
    assert (await _status(session_factory, lead))[0] == "contacted"


async def test_converting_a_capture_with_a_sent_mail_makes_the_lead_contacted(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    org = await _org(session_factory, alice)
    lead = await _lead(session_factory, alice, org)
    contact = await _contact(session_factory, alice, org)
    capture = await create_resource(client, alice, "/captures/", {"raw": "Erika Muster"})

    response = await client.post(
        f"/captures/{capture['id']}/convert",
        json={
            "contact_id": str(contact),
            "deal": {"title": "Outreach - Erika"},
            "interaction": {"kind": "email", "subject": "Wrote to Erika"},
        },
        headers=alice.headers,
    )

    assert response.status_code == 201, response.text
    assert (await _status(session_factory, lead))[0] == "contacted"
