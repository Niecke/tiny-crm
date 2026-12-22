"""What a linked lead shows next to the company: the organization's current
outreach deal and the day of the last activity.

Read for a whole page of leads at once (`lead_overviews`), never one query per
lead. Every query is filtered by the user.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live
from app.config import settings
from app.leads import deal_organization
from app.models.contact import Contact
from app.models.deal import OPEN_STAGES, Deal
from app.models.interaction import (
    Interaction,
    interaction_contacts,
    interaction_deals,
    interaction_organizations,
)
from app.models.letter import Letter


@dataclass
class OpenDeal:
    id: UUID
    title: str
    stage: str


@dataclass
class Overview:
    open_deal: OpenDeal | None = None
    last_activity_on: date | None = None


async def lead_overviews(
    session: AsyncSession, user_id: UUID, org_ids: set[UUID]
) -> dict[UUID, Overview]:
    """The overview of each organization in `org_ids`.

    `open_deal` is the newest live outbound deal still being worked on; there is
    no fallback to another deal. `last_activity_on` is the latest of the done
    interactions that already happened (filed under the organization, one of its
    deals or one of its contacts) and the sent dates of its letters, as a day in
    the briefing time zone.
    """
    result = {org_id: Overview() for org_id in org_ids}
    if not org_ids:
        return result
    owner = deal_organization()

    # Newest first, so the first deal seen per organization wins.
    deal_rows = await session.execute(
        select(owner, Deal.id, Deal.title, Deal.stage)
        .select_from(Deal)
        .outerjoin(Contact, Contact.id == Deal.contact_id)
        .where(
            Deal.user_id == user_id,
            live(Deal),
            Deal.stage.in_(OPEN_STAGES),
            Deal.source == "outbound",
            owner.in_(org_ids),
        )
        .order_by(Deal.created_at.desc(), Deal.id.desc())
    )
    for org_id, deal_id, title, stage in deal_rows:
        overview = result[org_id]
        if overview.open_deal is None:
            overview.open_deal = OpenDeal(id=deal_id, title=title, stage=stage)

    zone = ZoneInfo(settings.briefing_timezone)
    happened = (
        Interaction.user_id == user_id,
        live(Interaction),
        Interaction.done.is_(True),
        Interaction.occurred_at <= datetime.now(UTC),
    )
    latest: dict[UUID, date] = {}

    def keep(org_id: UUID | None, day: date | None) -> None:
        if org_id is None or day is None:
            return
        if org_id not in latest or day > latest[org_id]:
            latest[org_id] = day

    via_org = (
        select(interaction_organizations.c.organization_id, Interaction.occurred_at)
        .join(Interaction, Interaction.id == interaction_organizations.c.interaction_id)
        .where(interaction_organizations.c.organization_id.in_(org_ids), *happened)
    )
    via_deal = (
        select(owner, Interaction.occurred_at)
        .select_from(Deal)
        .outerjoin(Contact, Contact.id == Deal.contact_id)
        .join(interaction_deals, interaction_deals.c.deal_id == Deal.id)
        .join(Interaction, Interaction.id == interaction_deals.c.interaction_id)
        .where(Deal.user_id == user_id, owner.in_(org_ids), *happened)
    )
    via_contact = (
        select(Contact.organization_id, Interaction.occurred_at)
        .join(interaction_contacts, interaction_contacts.c.contact_id == Contact.id)
        .join(Interaction, Interaction.id == interaction_contacts.c.interaction_id)
        .where(Contact.user_id == user_id, Contact.organization_id.in_(org_ids), *happened)
    )
    for query in (via_org, via_deal, via_contact):
        for org_id, occurred_at in await session.execute(query):
            keep(org_id, occurred_at.astimezone(zone).date())

    letters = await session.execute(
        select(owner, Letter.sent_on)
        .select_from(Letter)
        .join(Deal, Deal.id == Letter.deal_id)
        .outerjoin(Contact, Contact.id == Deal.contact_id)
        .where(Letter.user_id == user_id, Letter.sent_on.is_not(None), owner.in_(org_ids))
    )
    for org_id, sent_on in letters:
        keep(org_id, sent_on)

    for org_id, day in latest.items():
        result[org_id].last_activity_on = day
    return result
