"""Lead retention (#537): what the nightly job deletes, and what it must keep."""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.jobs.leads import purge_lead_data
from app.leads import add_years, purge_expired
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.interaction import Interaction
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter import Letter
from app.models.organization import Organization
from app.models.proposal import AgentProposal
from app.models.retention import RetentionMark
from tests.conftest import Account

RunJobs = Callable[[], Awaitable[None]]

NOW = datetime(2026, 12, 20, 3, 37, tzinfo=UTC)
JUST_OVER = datetime(2024, 12, 19, 12, 0, tzinfo=UTC)  # two years and a day
JUST_INSIDE = datetime(2024, 12, 21, 12, 0, tzinfo=UTC)  # a day short of two years


async def _candidate(
    session: AsyncSession, account: Account, name: str, **fields: Any
) -> LeadCandidate:
    values: dict[str, Any] = {"source": "WKO", "collected_on": date(2026, 1, 1)}
    values.update(fields)
    lead = LeadCandidate(user_id=account.id, company_name=name, **values)
    session.add(lead)
    await session.flush()
    return lead


async def _names(session_factory: async_sessionmaker[AsyncSession]) -> set[str]:
    async with session_factory() as session:
        return set(await session.scalars(select(LeadCandidate.company_name)))


async def _purge(session_factory: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    async with session_factory() as session:
        counts = await purge_expired(session, NOW)
        await session.commit()
        return counts.candidates, counts.blocks


async def test_contacted_candidates_expire_two_calendar_years_after_the_contact(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        await _candidate(session, alice, "over", contacted_at=JUST_OVER)
        await _candidate(session, alice, "inside", contacted_at=JUST_INSIDE)
        await session.commit()

    assert await _purge(session_factory) == (1, 0)
    assert await _names(session_factory) == {"inside"}


async def test_never_contacted_candidates_expire_two_years_after_collection(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        await _candidate(session, alice, "over", collected_on=date(2024, 12, 19))
        await _candidate(session, alice, "inside", collected_on=date(2024, 12, 21))
        # Two years to the day is not yet over.
        await _candidate(session, alice, "to the day", collected_on=date(2024, 12, 20))
        await session.commit()

    assert await _purge(session_factory) == (1, 0)
    assert await _names(session_factory) == {"inside", "to the day"}


async def test_an_old_collection_date_does_not_beat_a_recent_contact(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        await _candidate(
            session, alice, "kept", collected_on=date(2020, 1, 1), contacted_at=JUST_INSIDE
        )
        await session.commit()

    assert await _purge(session_factory) == (0, 0)


async def _promoted(
    session: AsyncSession, account: Account, name: str
) -> tuple[LeadCandidate, Organization]:
    # Added long ago: a new one with nothing else would count as a last contact.
    org = Organization(user_id=account.id, name=name, created_at=JUST_OVER.replace(tzinfo=None))
    session.add(org)
    await session.flush()
    lead = await _candidate(
        session,
        account,
        name,
        contacted_at=JUST_OVER,
        promoted_organization_id=org.id,
    )
    return lead, org


@pytest.mark.parametrize("flagged", ["organization", "contact"])
async def test_keep_keeps_the_candidate_of_the_organization(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, flagged: str
) -> None:
    async with session_factory() as session:
        _, org = await _promoted(session, alice, "kept")
        await _promoted(session, alice, "silent")
        if flagged == "organization":
            org.retention_keep = True
        else:
            session.add(
                Contact(
                    user_id=alice.id,
                    name="c",
                    organization_id=org.id,
                    retention_keep=True,
                    created_at=JUST_OVER.replace(tzinfo=None),
                )
            )
        await session.commit()

    assert await _purge(session_factory) == (1, 0)
    assert await _names(session_factory) == {"kept"}


async def _interaction(session: AsyncSession, account: Account, **links: Any) -> None:
    session.add(
        Interaction(
            user_id=account.id,
            subject="call",
            occurred_at=JUST_INSIDE,
            archived_at=NOW,  # archived ones count too
            **links,
        )
    )
    await session.flush()


async def test_a_recent_interaction_keeps_a_promoted_candidate_however_it_is_linked(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        _, via_org = await _promoted(session, alice, "via org")
        _, via_deal = await _promoted(session, alice, "via deal")
        _, via_contact = await _promoted(session, alice, "via contact")
        await _promoted(session, alice, "silent")
        deal = Deal(user_id=alice.id, title="d", organization_id=via_deal.id, stage_changed_at=NOW)
        contact = Contact(user_id=alice.id, name="c", organization_id=via_contact.id)
        session.add_all([deal, contact])
        await session.flush()
        await _interaction(session, alice, organizations=[via_org])
        await _interaction(session, alice, deals=[deal])
        await _interaction(session, alice, contacts=[contact])
        await session.commit()

    assert await _purge(session_factory) == (1, 0)
    assert await _names(session_factory) == {"via org", "via deal", "via contact"}


async def test_deleting_a_promoted_candidate_leaves_the_business_records(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        _, org = await _promoted(session, alice, "Gone")
        # Old, like everything else here: a recent stage change or contact would
        # count as a last contact.
        deal = Deal(user_id=alice.id, title="d", organization_id=org.id, stage_changed_at=JUST_OVER)
        contact = Contact(
            user_id=alice.id,
            name="c",
            organization_id=org.id,
            created_at=JUST_OVER.replace(tzinfo=None),
        )
        session.add_all([deal, contact])
        await session.flush()
        old = Interaction(user_id=alice.id, subject="old", occurred_at=JUST_OVER, deals=[deal])
        session.add(old)
        await session.commit()

    assert await _purge(session_factory) == (1, 0)

    async with session_factory() as session:
        for model in (Organization, Deal, Contact, Interaction):
            assert await session.scalar(select(func.count()).select_from(model)) == 1


@pytest.mark.parametrize("source", ["letter", "stage change", "new contact"])
async def test_a_recent_letter_stage_change_or_contact_keeps_a_promoted_candidate(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, source: str
) -> None:
    async with session_factory() as session:
        _, org = await _promoted(session, alice, "kept")
        contact = Contact(
            user_id=alice.id,
            name="c",
            organization_id=org.id,
            created_at=(JUST_INSIDE if source == "new contact" else JUST_OVER).replace(tzinfo=None),
        )
        session.add(contact)
        await session.flush()
        # Filed under the contact only: it counts through the contact's organization.
        deal = Deal(
            user_id=alice.id,
            title="d",
            contact_id=contact.id,
            stage_changed_at=JUST_INSIDE if source == "stage change" else JUST_OVER,
        )
        session.add(deal)
        await session.flush()
        if source == "letter":
            session.add(Letter(user_id=alice.id, deal_id=deal.id, sent_on=JUST_INSIDE.date()))
        await session.commit()

    assert await _purge(session_factory) == (0, 0)


async def test_a_candidate_of_a_marked_organization_waits_for_the_approval(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        _, org = await _promoted(session, alice, "marked")
        session.add(RetentionMark(user_id=alice.id, organization_id=org.id, marked_at=NOW))
        await session.commit()

    assert await _purge(session_factory) == (0, 0)
    assert await _names(session_factory) == {"marked"}


@pytest.mark.parametrize(("created_at", "kept"), [(JUST_INSIDE, True), (JUST_OVER, False)])
async def test_an_organization_with_nothing_else_keeps_its_candidate_while_it_is_new(
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    created_at: datetime,
    kept: bool,
) -> None:
    async with session_factory() as session:
        _, org = await _promoted(session, alice, "lead")
        org.created_at = created_at.replace(tzinfo=None)
        await session.commit()

    assert await _purge(session_factory) == (0 if kept else 1, 0)


@pytest.mark.parametrize("reason", ["objection", "deleted", "other"])
async def test_blocks_expire_three_calendar_years_after_blocked_at(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, reason: str
) -> None:
    async with session_factory() as session:
        for key, blocked_at in {
            "over": datetime(2023, 12, 19, 12, tzinfo=UTC),
            "inside": datetime(2023, 12, 21, 12, tzinfo=UTC),
        }.items():
            session.add(
                LeadBlock(
                    user_id=alice.id,
                    name_key=key,
                    company_name=key,
                    reason=reason,
                    blocked_at=blocked_at,
                )
            )
        await session.commit()

    assert await _purge(session_factory) == (0, 1)
    async with session_factory() as session:
        assert set(await session.scalars(select(LeadBlock.name_key))) == {"inside"}


def test_a_leap_day_expires_on_the_28th() -> None:
    assert add_years(date(2024, 2, 29), 3) == date(2027, 2, 28)


async def test_expiring_a_candidate_adds_no_block_and_a_second_run_deletes_nothing(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        await _candidate(session, alice, "over", contacted_at=JUST_OVER)
        await session.commit()

    assert await _purge(session_factory) == (1, 0)
    assert await _purge(session_factory) == (0, 0)
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(LeadBlock)) == 0


async def test_the_job_logs_counts_and_no_company_name(
    run_jobs: RunJobs,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with session_factory() as session:
        await _candidate(session, alice, "Secret Name GmbH", collected_on=date(2020, 1, 1))
        session.add(
            LeadBlock(
                user_id=alice.id,
                name_key="hidden block",
                company_name="Hidden Block",
                reason="other",
                blocked_at=datetime(2020, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()
    caplog.set_level(logging.INFO)

    await purge_lead_data.configure(task_kwargs={"timestamp": 0}).defer_async()
    await run_jobs()

    text = caplog.text
    assert "deleted 1 candidate(s), 0 proposal(s) and 1 expired block(s)" in text
    assert "Secret" not in text and "Hidden" not in text
    assert await _names(session_factory) == set()


async def test_other_users_data_is_purged_by_the_same_run(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    async with session_factory() as session:
        await _candidate(session, alice, "a", collected_on=date(2020, 1, 1))
        await _candidate(session, bob, "b", collected_on=date(2020, 1, 1))
        await session.commit()

    assert await _purge(session_factory) == (2, 0)


async def test_decided_lead_proposals_expire_with_the_candidates(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    def proposal(status: str, created_at: datetime) -> AgentProposal:
        return AgentProposal(
            user_id=alice.id,
            entity_type="lead_candidate",
            action="create",
            status=status,
            proposed_payload={"company_name": "Old GmbH"},
            reason="r",
            created_at=created_at,
        )

    async with session_factory() as session:
        session.add_all(
            [
                proposal("approved", JUST_OVER),
                proposal("rejected", JUST_OVER),
                proposal("pending", JUST_OVER),
                proposal("approved", JUST_INSIDE),
            ]
        )
        await session.commit()
        counts = await purge_expired(session, NOW)
        await session.commit()
        left = sorted(await session.scalars(select(AgentProposal.status)))
    assert counts.proposals == 2
    assert left == ["approved", "pending"]
