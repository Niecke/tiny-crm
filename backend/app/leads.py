"""Lead candidates: the block list, objections and retention (GDPR.md).

Two paths write lead candidates, and both must keep the block list: the
lead-database import (`app.importers.lead_database`) and an approved agent
proposal (`app.routers.leads.apply_create`). The import calls `is_blocked` before
inserting and writes the `LeadBlock` of every do-not-contact company; a proposal
goes through `check_new_candidate`. The database enforces neither, because the
keys are computed in Python. `same_company` is the one definition of "the same
company" that both use.

`block_company` is the objection: it records the block and erases the lead
data of that company in one transaction. `purge_expired` is the nightly
retention (`app.jobs.leads`). GDPR.md states the same two periods. It shares
its clock with `app.retention`, which marks outreach data for the operator to
delete; that module imports this one, never the other way round.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live
from app.audit import record_update, snapshot
from app.auth.users import User
from app.config import settings
from app.db import one_at_a_time
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.interaction import (
    Interaction,
    interaction_contacts,
    interaction_deals,
    interaction_organizations,
)
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter import Letter
from app.models.organization import Organization
from app.models.proposal import AgentProposal
from app.models.retention import RetentionMark

_OUTBOUND_KINDS = ("letter", "email")

# Constants, not settings: GDPR.md must state the same numbers.
CANDIDATE_RETENTION_YEARS = 2
BLOCK_RETENTION_YEARS = 3

# Legal forms, longest first, matched as whole trailing words once punctuation
# has been reduced to single spaces ("e.U." -> "e u", "GmbH & Co KG" ->
# "gmbh co kg").
_LEGAL_FORMS = (
    "gesellschaft mit beschränkter haftung",
    "flexible kapitalgesellschaft",
    "gesellschaft m b h",
    "gesellschaft mbh",
    "ges m b h",
    "gesmbh",
    "gmbh co kg",
    "gmbh co og",
    "gmbh",
    "e u",
    "og",
    "kg",
    "ag",
    "se",
    "eu",
    "flexco",
    "m b h",
    "mbh",
)
_SUFFIX = re.compile(r"(?: (?:" + "|".join(_LEGAL_FORMS) + r"))+$")


def company_key(name: str) -> str:
    """The comparison key of a company name.

    Case, whitespace, punctuation and a trailing legal form do not count:
    "Foo GmbH", "foo  gmbh" and "FOO" share a key.
    """
    text = unicodedata.normalize("NFKC", name).casefold().replace("&", " ")
    text = re.sub(r"[^\w]+", " ", text).replace("_", " ")
    text = " ".join(text.split())
    stripped = _SUFFIX.sub("", text)
    # A name that is nothing but a legal form keeps it rather than becoming "".
    return stripped or text


_FN = re.compile(r"(?:fn\s*:?\s*)?(\d{1,7})\s*[-_/]?\s*([a-z])", re.IGNORECASE)


def normalize_fn(raw: str | None) -> str | None:
    """A Firmenbuch number as digits plus check letter: "FN 299732 h" -> "299732h".

    Anything that is not one (empty, free text) gives None, so it never becomes
    a dedup key.
    """
    if raw is None:
        return None
    match = _FN.fullmatch(raw.strip())
    if match is None:
        return None
    return f"{match.group(1)}{match.group(2).lower()}"


async def is_blocked(session: AsyncSession, user_id: UUID, name: str) -> bool:
    """Whether `name`, in any spelling, is on this user's block list."""
    return bool(
        await session.scalar(
            select(
                exists().where(
                    LeadBlock.user_id == user_id, LeadBlock.name_key == company_key(name)
                )
            )
        )
    )


def add_years(day: date, years: int) -> date:
    """`day` plus calendar years; 29 February lands on 28 February."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


def block_expires_on(blocked_at: datetime) -> date:
    """The day a block, and with it the record of the company, may be deleted."""
    return add_years(blocked_at.date(), BLOCK_RETENTION_YEARS)


class ObjectionConflictError(Exception):
    """A weaker reason was posted for a company that has objected."""


async def block_company(
    session: AsyncSession,
    user: User,
    *,
    company_name: str,
    reason: str,
    blocked_on: date,
    note: str | None,
) -> LeadBlock:
    """Block `company_name` and erase its lead candidates. The caller commits.

    Posting an already blocked company updates that block; an objection is never
    overwritten by another reason. A promoted candidate leaves its organization
    in place, marked do-not-contact, with a note dated when it was last contacted.
    """
    # The import's lock, so an import cannot insert the candidate again between
    # the delete and the commit.
    await one_at_a_time(session, lead_lock_key(user.id))
    key = company_key(company_name)
    blocked_at = datetime(blocked_on.year, blocked_on.month, blocked_on.day, tzinfo=UTC)

    block = await session.scalar(
        select(LeadBlock).where(LeadBlock.user_id == user.id, LeadBlock.name_key == key)
    )
    if block is None:
        block = LeadBlock(user_id=user.id, name_key=key, company_name=company_name)
        session.add(block)
    elif block.reason == "objection" and reason != "objection":
        raise ObjectionConflictError(
            "This company has objected; an objection is not replaced by a weaker reason"
        )
    block.reason = reason
    block.blocked_at = blocked_at
    block.note = note

    candidates = [
        c
        for c in await session.scalars(
            select(LeadCandidate).where(LeadCandidate.user_id == user.id)
        )
        if company_key(c.company_name) == key
    ]
    org_ids = {c.promoted_organization_id for c in candidates if c.promoted_organization_id}
    if org_ids:
        # Archived organizations too: the mark must hold if one is restored.
        for org in await session.scalars(
            select(Organization).where(
                Organization.id.in_(org_ids), Organization.user_id == user.id
            )
        ):
            if not org.do_not_contact:
                before = snapshot(org)
                org.do_not_contact = True
                record_update(session, user, org, before)
            # Retention counts from the last contact (`app.retention`), and the
            # candidate that knows it goes now.
            contacted = [
                c.contacted_at
                for c in candidates
                if c.promoted_organization_id == org.id and c.contacted_at is not None
            ]
            if contacted:
                session.add(
                    Interaction(
                        user_id=user.id,
                        kind="note",
                        direction="internal",
                        subject="Last contact before the objection",
                        occurred_at=max(contacted),
                        done=True,
                        organizations=[org],
                    )
                )
    for candidate in candidates:
        await session.delete(candidate)
    # Proposals hold the same lead data (name, address, report) in any status,
    # so they go with the candidates: GDPR.md promises deletion at once.
    for proposal in await session.scalars(
        select(AgentProposal)
        .where(
            AgentProposal.user_id == user.id,
            AgentProposal.entity_type == "lead_candidate",
        )
        .with_for_update()
    ):
        names = (proposal.proposed_payload, proposal.applied_payload or {})
        if any(company_key(str(p.get("company_name", ""))) == key for p in names):
            await session.delete(proposal)
    await session.flush()
    return block


@dataclass
class PurgeCounts:
    candidates: int = 0
    blocks: int = 0
    proposals: int = 0
    # What was deleted, per user: for the dry-run report, which prints ids.
    candidate_ids: dict[UUID, list[UUID]] = field(default_factory=dict)
    block_ids: dict[UUID, list[UUID]] = field(default_factory=dict)
    proposal_ids: dict[UUID, list[UUID]] = field(default_factory=dict)


def years_before(now: datetime, years: int) -> datetime:
    return datetime.combine(add_years(now.date(), -years), now.timetz())


def letter_moment(sent_on: date) -> datetime:
    """When a letter dated `sent_on` counts as sent: noon, local time."""
    zone = ZoneInfo(settings.briefing_timezone)
    return datetime.combine(sent_on, time(12, 0), tzinfo=zone)


def as_utc(moment: datetime) -> datetime:
    """`created_at` of contacts and organizations has no time zone: it is UTC."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


async def purge_expired(session: AsyncSession, now: datetime) -> PurgeCounts:
    """Delete lead candidates two years after their last contact and blocks
    three years after `blocked_at`, for all users. The caller commits.

    A candidate whose organization is marked for deletion waits for the
    operator's approval and goes with it (`app.retention`). One whose
    organization or contact is marked Keep stays: it may be the only sign that
    the organization came from outreach.

    Never touches organizations, deals, contacts, letters or interactions: they
    are read only to see whether a promoted candidate is still in contact.
    """
    cutoff = years_before(now, CANDIDATE_RETENTION_YEARS)
    collected_cutoff = cutoff.date()
    old = await session.scalars(
        select(LeadCandidate).where(
            or_(
                and_(LeadCandidate.contacted_at.is_not(None), LeadCandidate.contacted_at < cutoff),
                and_(
                    LeadCandidate.contacted_at.is_(None),
                    LeadCandidate.collected_on < collected_cutoff,
                ),
            )
        )
    )
    expired = list(old)
    org_ids = {c.promoted_organization_id for c in expired if c.promoted_organization_id}
    kept: set[UUID] = set()
    if org_ids:
        kept = await _organizations_in_contact_since(session, org_ids, cutoff)
        kept |= await _organizations_new_since(session, org_ids, cutoff)
        kept |= await _organizations_to_keep(session, org_ids)
        marked = await session.scalars(
            select(RetentionMark.organization_id).where(RetentionMark.organization_id.in_(org_ids))
        )
        kept.update(i for i in marked if i is not None)

    counts = PurgeCounts()
    for candidate in expired:
        if candidate.promoted_organization_id in kept:
            continue
        await session.delete(candidate)
        counts.candidates += 1
        counts.candidate_ids.setdefault(candidate.user_id, []).append(candidate.id)

    # Decided proposals keep a copy of the lead data; pending ones are still
    # in the inbox and stay until decided.
    proposals = await session.execute(
        delete(AgentProposal)
        .where(
            AgentProposal.entity_type == "lead_candidate",
            AgentProposal.status != "pending",
            AgentProposal.created_at < cutoff,
        )
        .returning(AgentProposal.user_id, AgentProposal.id)
    )
    for user_id, proposal_id in proposals.tuples():
        counts.proposals += 1
        counts.proposal_ids.setdefault(user_id, []).append(proposal_id)

    block_cutoff = years_before(now, BLOCK_RETENTION_YEARS)
    blocks = await session.execute(
        delete(LeadBlock)
        .where(LeadBlock.blocked_at < block_cutoff)
        .returning(LeadBlock.user_id, LeadBlock.id)
    )
    for user_id, block_id in blocks.tuples():
        counts.blocks += 1
        counts.block_ids.setdefault(user_id, []).append(block_id)
    await session.flush()
    return counts


async def _organizations_in_contact_since(
    session: AsyncSession, org_ids: set[UUID], cutoff: datetime
) -> set[UUID]:
    """Those of `org_ids` with a last contact at or after `cutoff`: an
    interaction (archived ones too) filed under the organization, one of its
    deals or one of its contacts, a letter or a stage change on such a deal, or
    a contact added since. The sources of `app.retention`."""
    newer = Interaction.occurred_at >= cutoff
    # A deal counts for its own organization and for its contact's.
    deal_owners = (
        select(Deal.id.label("deal_id"), Deal.organization_id.label("organization_id"))
        .where(Deal.organization_id.in_(org_ids), Deal.anonymized_at.is_(None))
        .union(
            select(Deal.id, Contact.organization_id)
            .join(Contact, Contact.id == Deal.contact_id)
            .where(Contact.organization_id.in_(org_ids), Deal.anonymized_at.is_(None))
        )
        .subquery()
    )
    via_org = (
        select(interaction_organizations.c.organization_id)
        .join(Interaction, Interaction.id == interaction_organizations.c.interaction_id)
        .where(interaction_organizations.c.organization_id.in_(org_ids), newer)
    )
    via_deal = (
        select(deal_owners.c.organization_id)
        .join(interaction_deals, interaction_deals.c.deal_id == deal_owners.c.deal_id)
        .join(Interaction, Interaction.id == interaction_deals.c.interaction_id)
        .where(newer)
    )
    via_contact = (
        select(Contact.organization_id)
        .join(interaction_contacts, interaction_contacts.c.contact_id == Contact.id)
        .join(Interaction, Interaction.id == interaction_contacts.c.interaction_id)
        .where(Contact.organization_id.in_(org_ids), newer)
    )
    via_stage = (
        select(deal_owners.c.organization_id)
        .join(Deal, Deal.id == deal_owners.c.deal_id)
        .where(Deal.stage_changed_at >= cutoff)
    )
    via_new_contact = select(Contact.organization_id).where(
        Contact.organization_id.in_(org_ids),
        Contact.created_at >= cutoff.astimezone(UTC).replace(tzinfo=None),
    )
    found: set[UUID] = set()
    for query in (via_org, via_deal, via_contact, via_stage, via_new_contact):
        found.update(i for i in await session.scalars(query) if i is not None)

    letters = await session.execute(
        select(deal_owners.c.organization_id, Letter.sent_on)
        .join(Letter, Letter.deal_id == deal_owners.c.deal_id)
        .where(Letter.sent_on.is_not(None))
    )
    found.update(
        org_id
        for org_id, sent_on in letters.tuples()
        if sent_on and letter_moment(sent_on) >= cutoff
    )
    return found


async def _organizations_new_since(
    session: AsyncSession, org_ids: set[UUID], cutoff: datetime
) -> set[UUID]:
    """Those of `org_ids` added at or after `cutoff` with no contact, deal or
    interaction: the day they were added is then their last contact, as in
    `app.retention`."""
    return set(
        await session.scalars(
            select(Organization.id).where(
                Organization.id.in_(org_ids),
                Organization.created_at >= cutoff.astimezone(UTC).replace(tzinfo=None),
                ~exists().where(Contact.organization_id == Organization.id),
                ~exists().where(
                    Deal.organization_id == Organization.id, Deal.anonymized_at.is_(None)
                ),
                ~exists().where(interaction_organizations.c.organization_id == Organization.id),
            )
        )
    )


async def _organizations_to_keep(session: AsyncSession, org_ids: set[UUID]) -> set[UUID]:
    """Those of `org_ids` marked Keep, on the organization or one of its contacts."""
    flagged = await session.scalars(
        select(Organization.id).where(
            Organization.id.in_(org_ids),
            or_(
                Organization.retention_keep,
                exists().where(Contact.organization_id == Organization.id, Contact.retention_keep),
            ),
        )
    )
    return set(flagged)


# Mailbox providers: an address there says nothing about the company.
FREEMAIL_HOSTS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "yahoo.com",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "gmx.at",
        "gmx.de",
        "gmx.net",
        "web.de",
        "t-online.de",
        "aon.at",
        "a1.net",
        "mail.com",
    }
)


def domain_key(raw: str | None) -> str | None:
    """A domain as a comparison key: "https://www.Foo.at/about" -> "foo.at"."""
    if raw is None:
        return None
    text = raw.strip().casefold()
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text)
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    text = text.rsplit("@", 1)[-1]
    text = re.sub(r":\d*$", "", text)
    text = text.removeprefix("www.").strip(".")
    return text or None


_NOTES_FN = re.compile(r"Firmenbuch:[ \t]*([^|\n]+)", re.IGNORECASE)


def organization_fn(org: Organization) -> str | None:
    """The Firmenbuch number of an organization, read from its notes.

    Organizations have no column for it; promote and the lead-generation import
    write a `Firmenbuch: …` part into the notes, on its own line or joined with
    " | " to other parts.
    """
    if not org.notes:
        return None
    for found in _NOTES_FN.finditer(org.notes):
        number = normalize_fn(found.group(1))
        if number is not None:
            return number
    return None


def match_reasons(lead: LeadCandidate, org: Organization) -> list[str]:
    """Why `org` looks like the company of `lead`: any of "firmenbuch", "name", "domain"."""
    reasons: list[str] = []
    lead_fn = normalize_fn(lead.firmenbuch_number)
    if lead_fn is not None and organization_fn(org) == lead_fn:
        reasons.append("firmenbuch")
    if company_key(org.name) == company_key(lead.company_name):
        reasons.append("name")
    domain = domain_key(lead.domain)
    if domain is not None and domain_key(org.domain) == domain:
        reasons.append("domain")
    return reasons


async def matching_organizations(session: AsyncSession, lead: LeadCandidate) -> list[Organization]:
    """The user's live organizations that look like the same company as `lead`.

    Same Firmenbuch number, name key or domain; `match_reasons` says which.
    Compared in Python, because `company_key` only exists there. Differing
    numbers do not rule an organization out: this also protects do-not-contact
    organizations.
    """
    rows = await session.scalars(
        select(Organization)
        .where(Organization.user_id == lead.user_id, live(Organization))
        .order_by(Organization.name, Organization.id)
    )
    return [org for org in rows if match_reasons(lead, org)]


# The organization of a deal: its own, else that of its contact (the rule of
# `app.importers.letters`).
def deal_organization() -> ColumnElement[UUID | None]:
    return func.coalesce(Deal.organization_id, Contact.organization_id)


async def first_outreach_at(session: AsyncSession, user_id: UUID, org_id: UUID) -> datetime | None:
    """When the first letter or mail to `org_id` went out: a done, outbound
    letter or email on one of its deals, or a letter with a sent date. None if
    nothing did."""
    owner = deal_organization()
    via_interaction = (
        select(func.min(Interaction.occurred_at))
        .join(interaction_deals, interaction_deals.c.interaction_id == Interaction.id)
        .join(Deal, Deal.id == interaction_deals.c.deal_id)
        .outerjoin(Contact, Contact.id == Deal.contact_id)
        .where(
            Interaction.user_id == user_id,
            Interaction.kind.in_(_OUTBOUND_KINDS),
            Interaction.direction == "outbound",
            Interaction.done.is_(True),
            live(Interaction),
            Deal.user_id == user_id,
            owner == org_id,
        )
    )
    via_letter = (
        select(func.min(Letter.sent_on))
        .join(Deal, Deal.id == Letter.deal_id)
        .outerjoin(Contact, Contact.id == Deal.contact_id)
        .where(Letter.user_id == user_id, Letter.sent_on.is_not(None), owner == org_id)
    )
    candidates: list[datetime] = []
    interaction_at = await session.scalar(via_interaction)
    if interaction_at is not None:
        candidates.append(interaction_at)
    letter_on = await session.scalar(via_letter)
    if letter_on is not None:
        candidates.append(letter_moment(letter_on))
    return min(candidates) if candidates else None


async def link_lead(
    session: AsyncSession, lead: LeadCandidate, organization: Organization
) -> LeadCandidate:
    """Point `lead` at an existing organization; creates nothing. The caller
    commits and has checked that the lead and the organization may be linked.

    A `checked` lead whose organization has been written to already becomes
    `contacted`, dated by the first letter or mail: otherwise an old letter
    would leave the lead looking uncontacted.
    """
    lead.promoted_organization = organization
    if lead.status == "checked":
        first = await first_outreach_at(session, lead.user_id, organization.id)
        if first is not None:
            lead.status = "contacted"
            lead.contacted_at = lead.contacted_at or first
    return lead


async def mark_leads_contacted(
    session: AsyncSession, user_id: UUID, deal_ids: list[UUID], occurred_at: datetime
) -> None:
    """A letter or mail went out on these deals: the `checked` leads linked to
    their organizations become `contacted`. `contacted` and `dnc` leads stay.

    Call after a flush, for a done, outbound `letter` or `email` only. Does not
    commit.
    """
    if not deal_ids:
        return
    orgs = (
        select(deal_organization())
        .select_from(Deal)
        .outerjoin(Contact, Contact.id == Deal.contact_id)
        .where(Deal.id.in_(deal_ids), Deal.user_id == user_id)
    )
    await session.execute(
        update(LeadCandidate)
        .where(
            LeadCandidate.user_id == user_id,
            LeadCandidate.status == "checked",
            LeadCandidate.promoted_organization_id.in_(orgs),
        )
        .values(
            status="contacted",
            contacted_at=func.coalesce(LeadCandidate.contacted_at, occurred_at),
        )
        .execution_options(synchronize_session="fetch")
    )


def lead_lock_key(user_id: UUID) -> str:
    """The advisory lock every writer of a user's lead candidates takes: the
    import, a block and an approved proposal wait for each other."""
    return f"import-leads:{user_id}"


def postcodes_agree(a: str | None, b: str | None) -> bool:
    """Postcodes agree when equal or when one side has none."""
    return a is None or b is None or a == b


def same_company(
    *,
    name_a: str,
    firmenbuch_a: str | None,
    postcode_a: str | None,
    name_b: str,
    firmenbuch_b: str | None,
    postcode_b: str | None,
) -> bool:
    """Whether two lead records are the same company.

    Equal Firmenbuch numbers are the same company; two different numbers never
    are. Otherwise the name keys must be equal and the postcodes agree.
    """
    if firmenbuch_a and firmenbuch_b:
        return firmenbuch_a == firmenbuch_b
    return company_key(name_a) == company_key(name_b) and postcodes_agree(postcode_a, postcode_b)


def _same_candidate(a: LeadCandidate, b: LeadCandidate) -> bool:
    return same_company(
        name_a=a.company_name,
        firmenbuch_a=a.firmenbuch_number,
        postcode_a=a.postal_code,
        name_b=b.company_name,
        firmenbuch_b=b.firmenbuch_number,
        postcode_b=b.postal_code,
    )


async def check_new_candidate(session: AsyncSession, lead: LeadCandidate) -> None:
    """409 unless `lead` may become a new candidate of its user. Does not add it.

    In order: the block list; a do-not-contact candidate (deliberately broader
    than the duplicate rule: a different postcode or number does not get around
    an objection); any other candidate that is the same company; a live
    organization. The caller holds `lead_lock_key`.
    """
    if await is_blocked(session, lead.user_id, lead.company_name):
        raise HTTPException(status_code=409, detail="This company is on the block list")
    name = company_key(lead.company_name)
    domain = domain_key(lead.domain)
    existing = list(
        await session.scalars(
            select(LeadCandidate)
            .where(LeadCandidate.user_id == lead.user_id)
            .order_by(LeadCandidate.company_name, LeadCandidate.id)
        )
    )
    for other in existing:
        if other.status == "dnc" and (
            (lead.firmenbuch_number and other.firmenbuch_number == lead.firmenbuch_number)
            or company_key(other.company_name) == name
            or (domain is not None and domain_key(other.domain) == domain)
        ):
            raise HTTPException(
                status_code=409,
                detail=f"This company is marked do not contact: {other.company_name}",
            )
    for other in existing:
        if _same_candidate(lead, other):
            raise HTTPException(
                status_code=409, detail=f"Already a lead candidate: {other.company_name}"
            )
    organizations = await matching_organizations(session, lead)
    if any(o.do_not_contact for o in organizations):
        raise HTTPException(
            status_code=409,
            detail="An organization with this name or domain is marked do not contact",
        )
    if organizations:
        raise HTTPException(
            status_code=409, detail=f"Already an organization: {organizations[0].name}"
        )
