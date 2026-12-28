"""Outreach retention (#596): what the nightly job marks, and what it leaves alone."""

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select

from app.jobs import jobs_app
from app.models import (
    Contact,
    Deal,
    DealStageEvent,
    Document,
    Interaction,
    LeadCandidate,
    Letter,
    Organization,
    Project,
    RetentionMark,
    Task,
)
from app.retention import Party, PartyStatus, evaluate, refresh_marks
from tests.conftest import Account
from tests.retention_data import (
    Sessions,
    add,
    contact,
    count,
    deal,
    interaction,
    naive,
    organization,
    seed_acme,
)

RunJobs = Callable[[], Awaitable[None]]

NOW = datetime(2026, 12, 20, 3, 37, tzinfo=UTC)
JUST_OVER = datetime(2024, 12, 19, 12, 0, tzinfo=UTC)  # two years and a day
JUST_INSIDE = datetime(2024, 12, 21, 12, 0, tzinfo=UTC)  # a day short of two years


async def _status(sessions: Sessions, account: Account) -> dict[Party, PartyStatus]:
    async with sessions() as session:
        return await evaluate(session, account.id, NOW)


async def _refresh(sessions: Sessions, account: Account, now: datetime = NOW) -> None:
    async with sessions() as session:
        await refresh_marks(session, account.id, now)
        await session.commit()


@pytest.mark.parametrize(("moment", "due"), [(JUST_OVER, True), (JUST_INSIDE, False)])
async def test_an_outreach_organization_is_due_two_years_after_the_last_contact(
    session_factory: Sessions, alice: Account, moment: datetime, due: bool
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice, created_at=naive(moment))
        await deal(session, alice, organization_id=org.id, stage_changed_at=moment)
        await session.commit()

    await _refresh(session_factory, alice)

    assert await count(session_factory, RetentionMark) == int(due)


@pytest.mark.parametrize(
    "sign",
    [
        "outbound deal",
        "letter on deal",
        "outbound contact",
        "lead candidate",
        "letter entry",
        "do not contact",
    ],
)
async def test_each_outreach_sign_alone_makes_a_party_due(
    session_factory: Sessions, alice: Account, sign: str
) -> None:
    async with session_factory() as session:
        org = await organization(
            session, alice, created_at=naive(JUST_OVER), do_not_contact=sign == "do not contact"
        )
        if sign in ("outbound deal", "letter on deal"):
            sale = await deal(
                session,
                alice,
                organization_id=org.id,
                source="outbound" if sign == "outbound deal" else None,
                stage_changed_at=JUST_OVER,
            )
            if sign == "letter on deal":
                await add(session, Letter(user_id=alice.id, deal_id=sale.id))
        elif sign == "outbound contact":
            await contact(
                session,
                alice,
                organization_id=org.id,
                source="outbound",
                created_at=naive(JUST_OVER),
            )
        elif sign == "lead candidate":
            await add(
                session,
                LeadCandidate(
                    user_id=alice.id,
                    company_name="Acme",
                    source="WKO",
                    collected_on=date(2020, 1, 1),
                    promoted_organization_id=org.id,
                ),
            )
        elif sign == "letter entry":
            await interaction(
                session, alice, kind="letter", organizations=[org], occurred_at=JUST_OVER
            )
        await session.commit()

    assert (await _status(session_factory, alice))[("organization", org.id)].due


@pytest.mark.parametrize(("moment", "due"), [(JUST_OVER, True), (JUST_INSIDE, False)])
async def test_a_do_not_contact_organization_is_due_two_years_after_the_last_contact(
    session_factory: Sessions, alice: Account, moment: datetime, due: bool
) -> None:
    async with session_factory() as session:
        await organization(session, alice, created_at=naive(moment), do_not_contact=True)
        await session.commit()

    await _refresh(session_factory, alice)

    assert await count(session_factory, RetentionMark) == int(due)


async def test_an_organization_is_still_listed_after_its_objection_erased_the_lead(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice)
        await contact(session, alice, organization_id=org.id)
        await add(
            session,
            LeadCandidate(
                user_id=alice.id,
                company_name="Acme GmbH",
                source="WKO",
                collected_on=date(2020, 1, 1),
                promoted_organization_id=org.id,
            ),
        )
        await session.commit()

    blocked = await client.post(
        "/leads/blocks", json={"company_name": "Acme"}, headers=alice.headers
    )
    assert blocked.status_code == 201, blocked.text
    assert await count(session_factory, LeadCandidate) == 0
    await jobs_app.configure_task("purge_lead_data").defer_async(timestamp=0)
    await run_jobs()

    listed = await client.get("/retention/", headers=alice.headers)
    [entry] = listed.json()["items"]
    assert (entry["kind"], entry["name"]) == ("organization", "Acme GmbH")
    assert entry["counts"]["contacts"] == 1


async def test_an_objection_keeps_the_date_the_lead_was_last_contacted(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice, created_at=naive(JUST_OVER))
        await add(
            session,
            LeadCandidate(
                user_id=alice.id,
                company_name="Acme GmbH",
                source="WKO",
                collected_on=date(2020, 1, 1),
                status="contacted",
                contacted_at=JUST_INSIDE,
                promoted_organization_id=org.id,
            ),
        )
        await session.commit()

    blocked = await client.post(
        "/leads/blocks", json={"company_name": "Acme"}, headers=alice.headers
    )
    assert blocked.status_code == 201, blocked.text

    status = (await _status(session_factory, alice))[("organization", org.id)]
    assert (status.last_contact, status.due) == (JUST_INSIDE, False)


async def test_a_party_with_no_outreach_sign_is_never_marked(
    session_factory: Sessions, alice: Account
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice)
        await contact(session, alice, organization_id=org.id)
        await interaction(session, alice, organizations=[org])
        await session.commit()

    await _refresh(session_factory, alice)

    status = (await _status(session_factory, alice))[("organization", org.id)]
    assert not status.outreach
    assert await count(session_factory, RetentionMark) == 0


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("organization keep", "keep_flag"),
        ("contact keep", "keep_flag"),
        ("won deal", "won_deal"),
        ("once won deal", "won_deal"),
        ("deal project", "project"),
        ("contact project", "project"),
        ("interaction project", "project"),
        ("lifecycle customer", "customer"),
        ("lifecycle former", "customer"),
        ("relation customer", "customer"),
        ("organization relationship", "customer"),
        ("contact relationship", "customer"),
        ("former colleague", "personal_network"),
        ("network", "personal_network"),
        ("inbound interaction", "inbound"),
        ("inbound contact", "inbound"),
        ("inbound deal", "inbound"),
        ("do not contact, won deal", "won_deal"),
        ("do not contact, organization keep", "keep_flag"),
    ],
)
async def test_each_keep_reason_alone_prevents_a_mark(
    session_factory: Sessions, alice: Account, case: str, reason: str
) -> None:
    fields_of_case: dict[str, dict[str, Any]] = {
        "contact keep": {"retention_keep": True},
        "lifecycle customer": {"lifecycle_status": "customer"},
        "lifecycle former": {"lifecycle_status": "former"},
        "relation customer": {"relation_type": "customer"},
        "contact relationship": {"first_contact_basis": "existing_relationship"},
        "former colleague": {"relation_type": "former_colleague"},
        "network": {"relation_type": "network"},
        "inbound contact": {"source": "inbound"},
    }
    contact_fields = fields_of_case.get(case, {})
    async with session_factory() as session:
        org = await organization(
            session,
            alice,
            retention_keep=case.endswith("organization keep"),
            do_not_contact=case.startswith("do not contact"),
            first_contact_basis="existing_relationship"
            if case == "organization relationship"
            else "postal_or_in_person_only",
        )
        person = await contact(session, alice, organization_id=org.id, **contact_fields)
        sale = await deal(
            session,
            alice,
            organization_id=org.id,
            stage="won" if case in ("won deal", "do not contact, won deal") else "lead",
        )
        # The outreach sign that stays whatever the case sets.
        await add(session, Letter(user_id=alice.id, deal_id=sale.id))
        if case == "once won deal":
            await add(
                session, DealStageEvent(deal_id=sale.id, to_stage="won", changed_at=JUST_OVER)
            )
        if case == "inbound deal":
            sale.source = "inbound"
        if case == "inbound interaction":
            await interaction(session, alice, direction="inbound", contacts=[person])
        if case.endswith("project"):
            project = Project(user_id=alice.id, name="p", start_date=date(2020, 1, 1))
            if case == "deal project":
                project.deal_id = sale.id
            if case == "contact project":
                project.contacts = [person]
            await add(session, project)
            if case == "interaction project":
                await interaction(session, alice, contacts=[person], projects=[project])
        await session.commit()

    status = (await _status(session_factory, alice))[("organization", org.id)]

    assert status.reasons == [reason]
    assert not status.due


@pytest.mark.parametrize(
    ("occurred_at", "kept"), [(JUST_OVER, True), (NOW.replace(year=2027), False)]
)
async def test_an_inbound_log_without_done_keeps_once_it_has_happened(
    session_factory: Sessions, alice: Account, occurred_at: datetime, kept: bool
) -> None:
    async with session_factory() as session:
        person = await contact(session, alice, source="outbound")
        await interaction(
            session,
            alice,
            direction="inbound",
            done=False,
            occurred_at=occurred_at,
            contacts=[person],
        )
        await session.commit()

    status = (await _status(session_factory, alice))[("contact", person.id)]

    assert status.reasons == (["inbound"] if kept else [])


@pytest.mark.parametrize(
    "source", ["interaction", "letter", "stage change", "new contact", "candidate contacted"]
)
async def test_each_last_contact_source_alone_prevents_a_mark(
    session_factory: Sessions, alice: Account, source: str
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice)
        person = await contact(
            session,
            alice,
            organization_id=org.id,
            created_at=naive(JUST_INSIDE if source == "new contact" else JUST_OVER),
        )
        sale = await deal(
            session,
            alice,
            contact_id=person.id,
            stage_changed_at=JUST_INSIDE if source == "stage change" else JUST_OVER,
        )
        if source == "candidate contacted":
            await add(
                session,
                LeadCandidate(
                    user_id=alice.id,
                    company_name="Acme",
                    source="WKO",
                    collected_on=date(2020, 1, 1),
                    contacted_at=JUST_INSIDE,
                    promoted_organization_id=org.id,
                ),
            )
        if source == "letter":
            await add(
                session,
                Letter(user_id=alice.id, deal_id=sale.id, sent_on=JUST_INSIDE.date()),
            )
        if source == "interaction":
            # Planned and archived ones count too.
            await interaction(
                session,
                alice,
                done=False,
                archived_at=NOW,
                deals=[sale],
                occurred_at=JUST_INSIDE,
            )
        await session.commit()

    status = (await _status(session_factory, alice))[("organization", org.id)]

    assert status.outreach
    assert not status.due


async def test_a_contact_without_organization_and_a_deal_without_party_are_parties(
    session_factory: Sessions, alice: Account
) -> None:
    async with session_factory() as session:
        person = await contact(session, alice, source="outbound", archived_at=NOW)
        sale = await deal(session, alice)
        await session.commit()

    await _refresh(session_factory, alice)

    async with session_factory() as session:
        statuses = await evaluate(session, alice.id, NOW)
    assert {p for p, s in statuses.items() if s.due} == {
        ("contact", person.id),
        ("deal", sale.id),
    }
    assert await count(session_factory, RetentionMark) == 2


async def test_an_anonymized_deal_is_no_party(session_factory: Sessions, alice: Account) -> None:
    async with session_factory() as session:
        await deal(session, alice, anonymized_at=NOW)
        await session.commit()

    assert await _status(session_factory, alice) == {}


async def test_the_nightly_job_marks_once_and_deletes_nothing_of_the_party(
    session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    await seed_acme(session_factory, alice)

    async def marks() -> list[tuple[Any, datetime]]:
        async with session_factory() as session:
            rows = await session.execute(select(RetentionMark.id, RetentionMark.marked_at))
            return [(i, at) for i, at in rows.tuples()]

    await jobs_app.configure_task("purge_lead_data").defer_async(timestamp=0)
    await run_jobs()
    first = await marks()
    await jobs_app.configure_task("purge_lead_data").defer_async(timestamp=1)
    await run_jobs()

    assert len(first) == 1
    assert await marks() == first
    for model in (Organization, Contact, Deal, Interaction, Letter, Document, Task, LeadCandidate):
        assert await count(session_factory, model) == 1, model.__name__


@pytest.mark.parametrize("change", ["activity", "keep", "joins an organization"])
async def test_the_next_run_removes_a_mark_that_no_longer_holds(
    session_factory: Sessions, alice: Account, change: str
) -> None:
    async with session_factory() as session:
        person = await contact(session, alice, source="outbound")
        await session.commit()
    await _refresh(session_factory, alice)
    assert await count(session_factory, RetentionMark) == 1

    async with session_factory() as session:
        found = await session.get_one(Contact, person.id)
        if change == "activity":
            await interaction(session, alice, contacts=[found], occurred_at=NOW)
        elif change == "keep":
            found.retention_keep = True
        else:
            org = await organization(session, alice, created_at=naive(NOW))
            found.organization_id = org.id
            await interaction(session, alice, organizations=[org], occurred_at=NOW)
        await session.commit()
    await _refresh(session_factory, alice)

    assert await count(session_factory, RetentionMark) == 0
