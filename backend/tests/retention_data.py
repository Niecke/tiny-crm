"""Records for the outreach retention tests (#596): old, outreach, no relationship."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    Contact,
    Deal,
    DealStageEvent,
    Document,
    Interaction,
    LeadCandidate,
    Letter,
    Note,
    Organization,
    Task,
)
from tests.conftest import Account

Sessions = async_sessionmaker[AsyncSession]

# Relative to the real clock, which the worker and the API read.
OLD = datetime.now(UTC) - timedelta(days=3 * 365)


def naive(moment: datetime) -> datetime:
    """`created_at` of contacts and organizations: UTC without a time zone."""
    return moment.astimezone(UTC).replace(tzinfo=None)


async def add(session: AsyncSession, record: Any) -> Any:
    session.add(record)
    await session.flush()
    return record


async def organization(
    session: AsyncSession, account: Account, name: str = "Acme GmbH", **fields: Any
) -> Organization:
    values: dict[str, Any] = {"created_at": naive(OLD), **fields}
    result: Organization = await add(session, Organization(user_id=account.id, name=name, **values))
    return result


async def contact(
    session: AsyncSession, account: Account, name: str = "Maria Muster", **fields: Any
) -> Contact:
    values: dict[str, Any] = {"created_at": naive(OLD), **fields}
    result: Contact = await add(session, Contact(user_id=account.id, name=name, **values))
    return result


async def deal(
    session: AsyncSession, account: Account, title: str = "Audit for Acme", **fields: Any
) -> Deal:
    values: dict[str, Any] = {"source": "outbound", "stage": "lead", "stage_changed_at": OLD}
    values.update(fields)
    result: Deal = await add(session, Deal(user_id=account.id, title=title, **values))
    return result


async def interaction(session: AsyncSession, account: Account, **fields: Any) -> Interaction:
    values: dict[str, Any] = {
        "subject": "Call with Maria",
        "kind": "call",
        "direction": "outbound",
        "done": True,
        "occurred_at": OLD,
        **fields,
    }
    result: Interaction = await add(session, Interaction(user_id=account.id, **values))
    return result


async def document(
    session: AsyncSession, account: Account, key: str = "docs/offer", **fields: Any
) -> Document:
    result: Document = await add(
        session,
        Document(
            user_id=account.id,
            title="Offer for Maria",
            format="pdf",
            size=1,
            storage_key=key,
            **fields,
        ),
    )
    return result


class Acme:
    """One outreach organization with one record of every kind, all old."""

    def __init__(self) -> None:
        self.ids: dict[str, UUID] = {}


async def seed_acme(sessions: Sessions, account: Account) -> Acme:
    acme = Acme()
    async with sessions() as session:
        org = await organization(session, account)
        person = await contact(session, account, organization_id=org.id, source="outbound")
        sale = await deal(
            session,
            account,
            organization_id=org.id,
            contact_id=person.id,
            notes="Maria prefers mornings",
            fit_reason=None,
            fixed_value=1000,
        )
        await add(
            session,
            DealStageEvent(deal_id=sale.id, to_stage="lead", changed_at=OLD, lost_reason="Maria"),
        )
        call = await interaction(session, account, contacts=[person], deals=[sale])
        letter = await add(
            session,
            Letter(user_id=account.id, deal_id=sale.id, sent_on=date(2020, 1, 1)),
        )
        offer = await document(session, account, organizations=[org], deals=[sale])
        task = await add(
            session, Task(user_id=account.id, title="Ring Maria", contact_id=person.id)
        )
        note = await add(
            session, Note(user_id=account.id, body="Maria Muster", contact_id=person.id)
        )
        # Filed under the company alone, not under anyone in it.
        company_note = await add(
            session, Note(user_id=account.id, body="Acme pays late", organization_id=org.id)
        )
        lead = await add(
            session,
            LeadCandidate(
                user_id=account.id,
                company_name="Acme GmbH",
                source="WKO",
                collected_on=date(2020, 1, 1),
                promoted_organization_id=org.id,
            ),
        )
        await session.commit()
        acme.ids = {
            "organization": org.id,
            "contact": person.id,
            "deal": sale.id,
            "interaction": call.id,
            "letter": letter.id,
            "document": offer.id,
            "task": task.id,
            "note": note.id,
            "company_note": company_note.id,
            "lead": lead.id,
        }
    return acme


async def count(sessions: Sessions, model: Any) -> int:
    async with sessions() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0
