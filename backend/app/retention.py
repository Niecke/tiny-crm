"""Retention of outreach data (#596, GDPR.md section 3).

Two years after the last contact, data that came from outreach is marked as due
for deletion. Nothing is deleted until the operator approves the mark; then the
worker erases it (`app.jobs.leads`). One rule, `evaluate`, serves the nightly
job, the review list, the record pages and the dry run.

The unit that is marked, approved and erased is a *party*: an organization with
all its contacts, a contact without an organization, or a deal with neither. A
deal belongs to the party of its organization and of its contact; an
interaction, document, task or note to the parties of what it is linked to.
Anonymized deals are ignored everywhere.

Imports from `app.leads` (the shared clock and name key), never the other way round.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Table, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import AuditEvent
from app.config import settings
from app.google_sync import queue_google_deletes
from app.leads import (
    CANDIDATE_RETENTION_YEARS,
    add_years,
    as_utc,
    company_key,
    letter_moment,
    years_before,
)
from app.models.contact import Contact
from app.models.deal import OPEN_STAGES, WON_STAGES, Deal, DealStageEvent
from app.models.document import (
    Document,
    document_contacts,
    document_deals,
    document_organizations,
)
from app.models.interaction import (
    Interaction,
    interaction_contacts,
    interaction_deals,
    interaction_organizations,
    interaction_projects,
)
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter import Letter
from app.models.note import Note
from app.models.organization import Organization
from app.models.paperless import PaperlessHandover
from app.models.project import Project, project_contacts, project_documents, project_tasks
from app.models.proposal import AgentProposal
from app.models.research import ResearchRun
from app.models.retention import RetentionMark
from app.models.sequence import SequenceEnrollment
from app.models.task import Task
from app.storage import delete_object_all_versions

PartyKind = Literal["organization", "contact", "deal"]
Party = tuple[PartyKind, UUID]

# Why a party is a business relationship and kept, in display order.
Reason = Literal["keep_flag", "won_deal", "project", "customer", "personal_network", "inbound"]
REASONS: tuple[Reason, ...] = (
    "keep_flag",
    "won_deal",
    "project",
    "customer",
    "personal_network",
    "inbound",
)

ANONYMIZED_TITLE = "Anonymized deal"


@dataclass(frozen=True)
class PartyStatus:
    outreach: bool
    reasons: list[Reason]
    last_contact: datetime
    due: bool

    @property
    def last_contact_on(self) -> date:
        return self.last_contact.astimezone(_zone()).date()

    @property
    def due_on(self) -> date:
        return add_years(self.last_contact_on, CANDIDATE_RETENTION_YEARS)


@dataclass
class MarkChanges:
    added: list[Party] = field(default_factory=list)
    removed: list[Party] = field(default_factory=list)
    # Marks that were there and stay, not approved.
    marked: list[Party] = field(default_factory=list)
    approved: list[Party] = field(default_factory=list)


@dataclass
class ErasurePlan:
    """What approving one party removes, as ids per record type."""

    organizations: list[UUID] = field(default_factory=list)
    contacts: list[UUID] = field(default_factory=list)
    interactions: list[UUID] = field(default_factory=list)
    letters: list[UUID] = field(default_factory=list)
    documents: list[UUID] = field(default_factory=list)
    tasks: list[UUID] = field(default_factory=list)
    notes: list[UUID] = field(default_factory=list)
    lead_candidates: list[UUID] = field(default_factory=list)
    enrollments: list[UUID] = field(default_factory=list)
    # Masked, not deleted.
    deals: list[UUID] = field(default_factory=list)
    storage_keys: list[str] = field(default_factory=list)
    # Documents with a copy in Paperless-ngx, which is not erased from here.
    paperless_copies: int = 0
    paperless_ids: list[int] = field(default_factory=list)

    def ids(self) -> dict[str, list[UUID]]:
        return {
            "organizations": self.organizations,
            "contacts": self.contacts,
            "interactions": self.interactions,
            "letters": self.letters,
            "documents": self.documents,
            "tasks": self.tasks,
            "notes": self.notes,
            "lead_candidates": self.lead_candidates,
            "enrollments": self.enrollments,
            "deals": self.deals,
        }


def _zone() -> ZoneInfo:
    return ZoneInfo(settings.briefing_timezone)


def party_of(mark: RetentionMark) -> Party:
    if mark.organization_id is not None:
        return ("organization", mark.organization_id)
    if mark.contact_id is not None:
        return ("contact", mark.contact_id)
    assert mark.deal_id is not None
    return ("deal", mark.deal_id)


def contact_party(contact_id: UUID, organization_id: UUID | None) -> Party:
    if organization_id is not None:
        return ("organization", organization_id)
    return ("contact", contact_id)


# --- What is linked to what ---------------------------------------------------


@dataclass
class _Graph:
    """One user's parties and what is linked to them."""

    organizations: dict[UUID, Any]
    contacts: dict[UUID, Any]
    # Without the anonymized ones.
    deals: dict[UUID, Any]
    interactions: dict[UUID, Any]
    # Deal id → the parties it touches.
    deal_parties: dict[UUID, set[Party]]
    # Interaction id → the parties it touches.
    interaction_parties: dict[UUID, set[Party]]
    party_contacts: dict[Party, list[UUID]]
    party_deals: dict[Party, list[UUID]]
    party_interactions: dict[Party, list[UUID]]

    def parties(self) -> list[Party]:
        found: list[Party] = [("organization", i) for i in self.organizations]
        found += [("contact", c.id) for c in self.contacts.values() if c.organization_id is None]
        found += [("deal", i) for i, parties in self.deal_parties.items() if ("deal", i) in parties]
        return found

    def parties_of_links(
        self,
        organization_ids: Collection[UUID] = (),
        contact_ids: Collection[UUID] = (),
        deal_ids: Collection[UUID] = (),
    ) -> set[Party]:
        found: set[Party] = {("organization", i) for i in organization_ids}
        for contact_id in contact_ids:
            contact = self.contacts.get(contact_id)
            if contact is not None:
                found.add(contact_party(contact.id, contact.organization_id))
        for deal_id in deal_ids:
            found |= self.deal_parties.get(deal_id, set())
        return found


async def _links(
    session: AsyncSession, table: Table, owner: str, other: str, where: ColumnElement[bool]
) -> dict[UUID, set[UUID]]:
    """A link table as `owner` id → `other` ids. `where` scopes it to the user."""
    rows = await session.execute(select(table.c[owner], table.c[other]).where(where))
    found: dict[UUID, set[UUID]] = {}
    for key, value in rows.tuples():
        found.setdefault(key, set()).add(value)
    return found


async def _load(session: AsyncSession, user_id: UUID) -> _Graph:
    # Columns, not objects: always what the database holds now, never a row the
    # session read before the erase took its locks.
    organizations = {
        row.id: row
        for row in await session.execute(
            select(
                Organization.id,
                Organization.retention_keep,
                Organization.first_contact_basis,
                Organization.created_at,
                Organization.do_not_contact,
            ).where(Organization.user_id == user_id)
        )
    }
    contacts = {
        row.id: row
        for row in await session.execute(
            select(
                Contact.id,
                Contact.organization_id,
                Contact.lifecycle_status,
                Contact.relation_type,
                Contact.source,
                Contact.first_contact_basis,
                Contact.retention_keep,
                Contact.created_at,
            ).where(Contact.user_id == user_id)
        )
    }
    deals = {
        row.id: row
        for row in await session.execute(
            select(
                Deal.id,
                Deal.organization_id,
                Deal.contact_id,
                Deal.source,
                Deal.stage,
                Deal.stage_changed_at,
            ).where(Deal.user_id == user_id, Deal.anonymized_at.is_(None))
        )
    }
    interactions = {
        row.id: row
        for row in await session.execute(
            select(
                Interaction.id,
                Interaction.kind,
                Interaction.direction,
                Interaction.done,
                Interaction.occurred_at,
            ).where(Interaction.user_id == user_id)
        )
    }

    graph = _Graph(organizations, contacts, deals, interactions, {}, {}, {}, {}, {})
    for contact in contacts.values():
        party = contact_party(contact.id, contact.organization_id)
        graph.party_contacts.setdefault(party, []).append(contact.id)
    for deal in deals.values():
        parties = graph.parties_of_links(
            [deal.organization_id] if deal.organization_id else [],
            [deal.contact_id] if deal.contact_id else [],
        ) or {("deal", deal.id)}
        graph.deal_parties[deal.id] = parties
        for party in parties:
            graph.party_deals.setdefault(party, []).append(deal.id)

    mine = select(Interaction.id).where(Interaction.user_id == user_id)
    via_org = await _links(
        session,
        interaction_organizations,
        "interaction_id",
        "organization_id",
        interaction_organizations.c.interaction_id.in_(mine),
    )
    via_contact = await _links(
        session,
        interaction_contacts,
        "interaction_id",
        "contact_id",
        interaction_contacts.c.interaction_id.in_(mine),
    )
    via_deal = await _links(
        session,
        interaction_deals,
        "interaction_id",
        "deal_id",
        interaction_deals.c.interaction_id.in_(mine),
    )
    for interaction_id in interactions:
        parties = graph.parties_of_links(
            via_org.get(interaction_id, ()),
            via_contact.get(interaction_id, ()),
            via_deal.get(interaction_id, ()),
        )
        graph.interaction_parties[interaction_id] = parties
        for party in parties:
            graph.party_interactions.setdefault(party, []).append(interaction_id)
    return graph


# --- The rule -----------------------------------------------------------------


@dataclass(frozen=True)
class _Facts:
    """What the rule needs beyond the graph, for one user."""

    # Deal id → the `sent_on` of each of its letters.
    letters: dict[UUID, list[date | None]]
    # Deals that were in a won stage at some point.
    ever_won: set[UUID]
    # Organization id → when its lead candidates were contacted.
    promoted: dict[UUID, list[datetime]]
    project_deals: set[UUID]
    project_contacts: set[UUID]
    project_interactions: set[UUID]


async def _load_facts(session: AsyncSession, user_id: UUID) -> _Facts:
    letters: dict[UUID, list[date | None]] = {}
    for deal_id, sent_on in (
        await session.execute(
            select(Letter.deal_id, Letter.sent_on).where(Letter.user_id == user_id)
        )
    ).tuples():
        letters.setdefault(deal_id, []).append(sent_on)
    my_deals = select(Deal.id).where(Deal.user_id == user_id)
    ever_won = set(
        await session.scalars(
            select(DealStageEvent.deal_id).where(
                DealStageEvent.deal_id.in_(my_deals), DealStageEvent.to_stage.in_(WON_STAGES)
            )
        )
    )
    promoted: dict[UUID, list[datetime]] = {}
    for organization_id, contacted_at in (
        await session.execute(
            select(LeadCandidate.promoted_organization_id, LeadCandidate.contacted_at).where(
                LeadCandidate.user_id == user_id,
                LeadCandidate.promoted_organization_id.is_not(None),
            )
        )
    ).tuples():
        assert organization_id is not None, "filtered by the query"
        times = promoted.setdefault(organization_id, [])
        if contacted_at is not None:
            times.append(contacted_at)
    my_projects = select(Project.id).where(Project.user_id == user_id)
    project_deals = set(
        await session.scalars(
            select(Project.deal_id).where(Project.user_id == user_id, Project.deal_id.is_not(None))
        )
    )
    with_project_contacts = set(
        await session.scalars(
            select(project_contacts.c.contact_id).where(
                project_contacts.c.project_id.in_(my_projects)
            )
        )
    )
    with_project_interactions = set(
        await session.scalars(
            select(interaction_projects.c.interaction_id).where(
                interaction_projects.c.project_id.in_(my_projects)
            )
        )
    )
    return _Facts(
        letters=letters,
        ever_won=ever_won,
        promoted=promoted,
        project_deals={i for i in project_deals if i is not None},
        project_contacts=with_project_contacts,
        project_interactions=with_project_interactions,
    )


@dataclass(frozen=True)
class _Records:
    """One party's records out of the graph."""

    organization: Any | None
    contacts: list[Any]
    deals: list[Any]
    interactions: list[Any]


def _records_of(party: Party, graph: _Graph) -> _Records:
    kind, party_id = party
    return _Records(
        organization=graph.organizations[party_id] if kind == "organization" else None,
        contacts=[graph.contacts[i] for i in graph.party_contacts.get(party, [])],
        deals=[graph.deals[i] for i in graph.party_deals.get(party, [])],
        interactions=[graph.interactions[i] for i in graph.party_interactions.get(party, [])],
    )


def _is_outreach(records: _Records, facts: _Facts) -> bool:
    organization = records.organization
    return (
        any(d.source == "outbound" or d.id in facts.letters for d in records.deals)
        or any(c.source == "outbound" for c in records.contacts)
        or (organization is not None and organization.id in facts.promoted)
        # An objection erases the lead candidate, which may have been the only sign.
        or (organization is not None and organization.do_not_contact)
        or any(
            i.done and i.direction == "outbound" and i.kind == "letter"
            for i in records.interactions
        )
    )


def _keep_reasons(records: _Records, facts: _Facts, now: datetime) -> list[Reason]:
    """Why the party is kept, in the order of `REASONS`."""
    organization, contacts = records.organization, records.contacts
    deals, interactions = records.deals, records.interactions
    flagged: list[Any] = [*contacts, *([organization] if organization else [])]
    found: dict[Reason, bool] = {
        "keep_flag": any(r.retention_keep for r in flagged),
        "won_deal": any(d.stage in WON_STAGES or d.id in facts.ever_won for d in deals),
        "project": any(d.id in facts.project_deals for d in deals)
        or any(c.id in facts.project_contacts for c in contacts)
        or any(i.id in facts.project_interactions for i in interactions),
        "customer": any(
            c.lifecycle_status in ("customer", "former") or c.relation_type == "customer"
            for c in contacts
        )
        or any(r.first_contact_basis == "existing_relationship" for r in flagged),
        "personal_network": any(
            c.relation_type in ("former_colleague", "network") for c in contacts
        ),
        # One that happened. API and agent logs leave `done` false, as
        # `app.sequences.stop_for_reply` knows.
        "inbound": any(
            i.direction == "inbound" and (i.done or i.occurred_at <= now) for i in interactions
        )
        or any(c.source == "inbound" for c in contacts)
        or any(d.source == "inbound" for d in deals),
    }
    return [reason for reason in REASONS if found[reason]]


def _last_contact(records: _Records, facts: _Facts) -> datetime:
    organization, deals = records.organization, records.deals
    moments: list[datetime] = [i.occurred_at for i in records.interactions]
    moments += [letter_moment(s) for d in deals for s in facts.letters.get(d.id, []) if s]
    moments += [d.stage_changed_at for d in deals]
    moments += [as_utc(c.created_at) for c in records.contacts]
    if not moments:
        assert organization is not None, "a contact or deal always has a date"
        moments = [as_utc(organization.created_at)]
    # After the fallback: the import dates it without logging an interaction,
    # and an old date must not replace the day a new organization was added.
    if organization is not None:
        moments += facts.promoted.get(organization.id, [])
    return max(moments)


def _status_for(party: Party, graph: _Graph, facts: _Facts, now: datetime) -> PartyStatus:
    records = _records_of(party, graph)
    outreach = _is_outreach(records, facts)
    reasons = _keep_reasons(records, facts, now)
    last_contact = _last_contact(records, facts)
    cutoff = years_before(now, CANDIDATE_RETENTION_YEARS)
    return PartyStatus(
        outreach=outreach,
        reasons=reasons,
        last_contact=last_contact,
        due=outreach and not reasons and last_contact < cutoff,
    )


async def evaluate(
    session: AsyncSession,
    user_id: UUID,
    now: datetime,
    parties: Collection[Party] | None = None,
) -> dict[Party, PartyStatus]:
    """Where the user's parties stand at `now`. `parties=None` means all of them;
    one that does not exist as a party (any more) is left out."""
    graph = await _load(session, user_id)
    facts = await _load_facts(session, user_id)
    existing = graph.parties()
    if parties is not None:
        wanted = set(parties)
        existing = [p for p in existing if p in wanted]
    return {party: _status_for(party, graph, facts, now) for party in existing}


# --- Marks ---------------------------------------------------------------------


async def _marks(session: AsyncSession, user_id: UUID) -> list[RetentionMark]:
    return list(
        await session.scalars(
            select(RetentionMark)
            .where(RetentionMark.user_id == user_id)
            .order_by(RetentionMark.marked_at, RetentionMark.id)
        )
    )


async def refresh_marks(session: AsyncSession, user_id: UUID, now: datetime) -> MarkChanges:
    """Mark the parties that are due and drop the marks of those that are not.
    The caller commits."""
    statuses = await evaluate(session, user_id, now)
    due = {party for party, status in statuses.items() if status.due}
    changes = MarkChanges()
    marked: set[Party] = set()
    for mark in await _marks(session, user_id):
        party = party_of(mark)
        if party not in due:
            changes.removed.append(party)
            await session.delete(mark)
            continue
        marked.add(party)
        (changes.approved if mark.approved_at else changes.marked).append(party)
    await session.flush()
    for kind, party_id in sorted(due - marked):
        await session.execute(
            insert(RetentionMark)
            .values(user_id=user_id, marked_at=now, **{f"{kind}_id": party_id})
            .on_conflict_do_nothing()
        )
        changes.added.append((kind, party_id))
    return changes


async def current_marks(
    session: AsyncSession, user_id: UUID, now: datetime
) -> list[tuple[RetentionMark, PartyStatus]]:
    """The user's marks whose party is still due at `now`. Reads only."""
    marks = await _marks(session, user_id)
    if not marks:
        return []
    statuses = await evaluate(session, user_id, now, [party_of(m) for m in marks])
    return [
        (mark, status)
        for mark in marks
        if (status := statuses.get(party_of(mark))) is not None and status.due
    ]


def is_pending(mark: RetentionMark) -> bool:
    """Waiting for the operator: not approved, or approved and failed."""
    return mark.approved_at is None or mark.error is not None


async def pending_count(session: AsyncSession, user_id: UUID, now: datetime) -> int:
    return sum(1 for mark, _ in await current_marks(session, user_id, now) if is_pending(mark))


# --- Erasing --------------------------------------------------------------------


@dataclass
class _Touched:
    """Records of one type, and the parties each of them touches."""

    parties: dict[UUID, set[Party]] = field(default_factory=dict)
    # The same the other way round, so that a plan does not scan every record.
    by_party: dict[Party, list[UUID]] = field(default_factory=dict)

    def add(self, record_id: UUID, parties: set[Party]) -> None:
        self.parties[record_id] = parties
        for party in parties:
            self.by_party.setdefault(party, []).append(record_id)

    def only(self, party: Party) -> list[UUID]:
        """The records that touch `party` and no other."""
        return [i for i in self.by_party.get(party, []) if self.parties[i] == {party}]


@dataclass
class _Links:
    """What a plan needs beyond the graph, for one user."""

    documents: _Touched
    tasks: _Touched
    notes: _Touched
    project_documents: set[UUID]
    project_tasks: set[UUID]


async def _load_links(session: AsyncSession, user_id: UUID, graph: _Graph) -> _Links:
    my_documents = select(Document.id).where(Document.user_id == user_id)
    document_links = [
        await _links(session, table, "document_id", column, table.c.document_id.in_(my_documents))
        for table, column in (
            (document_organizations, "organization_id"),
            (document_contacts, "contact_id"),
            (document_deals, "deal_id"),
        )
    ]
    in_project = set(
        await session.scalars(
            select(project_documents.c.document_id).where(
                project_documents.c.document_id.in_(my_documents)
            )
        )
    )
    documents = _Touched()
    for document_id in set().union(*document_links):
        documents.add(
            document_id,
            graph.parties_of_links(*(links.get(document_id, ()) for links in document_links)),
        )

    project_task_ids = set(
        await session.scalars(
            select(project_tasks.c.task_id).where(
                project_tasks.c.task_id.in_(select(Task.id).where(Task.user_id == user_id))
            )
        )
    )
    tasks = _Touched()
    for row in await session.execute(
        select(Task.id, Task.contact_id, Task.deal_id, Task.interaction_id).where(
            Task.user_id == user_id
        )
    ):
        tasks.add(
            row.id,
            graph.parties_of_links(
                contact_ids=[row.contact_id] if row.contact_id else [],
                deal_ids=[row.deal_id] if row.deal_id else [],
            )
            | graph.interaction_parties.get(row.interaction_id, set()),
        )

    notes = _Touched()
    for note in await session.execute(
        select(Note.id, Note.contact_id, Note.organization_id, Note.deal_id).where(
            Note.user_id == user_id
        )
    ):
        notes.add(
            note.id,
            graph.parties_of_links(
                organization_ids=[note.organization_id] if note.organization_id else [],
                contact_ids=[note.contact_id] if note.contact_id else [],
                deal_ids=[note.deal_id] if note.deal_id else [],
            ),
        )
    return _Links(documents, tasks, notes, in_project, project_task_ids)


def _plan_for(party: Party, graph: _Graph, links: _Links) -> ErasurePlan:
    """The party's own records. One that also touches another party stays, and so
    does a document or task of a project."""
    kind, party_id = party
    own = {party}
    return ErasurePlan(
        organizations=[party_id] if kind == "organization" else [],
        contacts=list(graph.party_contacts.get(party, [])),
        deals=[i for i in graph.party_deals.get(party, []) if graph.deal_parties[i] == own],
        interactions=[
            i
            for i in graph.party_interactions.get(party, [])
            if graph.interaction_parties[i] == own
        ],
        documents=[i for i in links.documents.only(party) if i not in links.project_documents],
        tasks=[i for i in links.tasks.only(party) if i not in links.project_tasks],
        notes=links.notes.only(party),
    )


@dataclass(frozen=True)
class _Contents:
    """What hangs on the planned records, as rows."""

    letters: Sequence[Any]
    enrollments: Sequence[Any]
    candidates: Sequence[Any]
    # Document id → its storage keys and Paperless handover.
    files: dict[UUID, Any]


async def _load_contents(
    session: AsyncSession, user_id: UUID, plans: Collection[ErasurePlan]
) -> _Contents:
    deal_ids = [i for p in plans for i in p.deals]
    letters = (
        await session.execute(
            select(Letter.id, Letter.deal_id).where(
                Letter.user_id == user_id, Letter.deal_id.in_(deal_ids)
            )
        )
    ).all()
    enrollments = (
        await session.execute(
            select(SequenceEnrollment.id, SequenceEnrollment.deal_id).where(
                SequenceEnrollment.user_id == user_id, SequenceEnrollment.deal_id.in_(deal_ids)
            )
        )
    ).all()
    candidates = (
        await session.execute(
            select(LeadCandidate.id, LeadCandidate.promoted_organization_id).where(
                LeadCandidate.user_id == user_id,
                LeadCandidate.promoted_organization_id.in_(
                    [i for p in plans for i in p.organizations]
                ),
            )
        )
    ).all()
    document_ids = [i for p in plans for i in p.documents]
    files = {
        row.id: row
        for row in await session.execute(
            select(
                Document.id,
                Document.storage_key,
                Document.preview_key,
                PaperlessHandover.status,
                PaperlessHandover.paperless_document_id,
            )
            .outerjoin(PaperlessHandover, PaperlessHandover.document_id == Document.id)
            .where(Document.user_id == user_id, Document.id.in_(document_ids))
        )
    }
    return _Contents(letters, enrollments, candidates, files)


def _add_contents(plan: ErasurePlan, contents: _Contents) -> None:
    # The worker may have erased some since the links were read.
    plan.documents = [i for i in plan.documents if i in contents.files]
    plan.letters = [row.id for row in contents.letters if row.deal_id in plan.deals]
    plan.enrollments = [row.id for row in contents.enrollments if row.deal_id in plan.deals]
    plan.lead_candidates = [
        row.id for row in contents.candidates if row.promoted_organization_id in plan.organizations
    ]
    for document_id in plan.documents:
        stored = contents.files[document_id]
        plan.storage_keys.append(stored.storage_key)
        plan.storage_keys.append(stored.preview_key or f"{stored.storage_key}_preview")
        if stored.paperless_document_id is not None:
            plan.paperless_ids.append(stored.paperless_document_id)
        # An upload under way has no id yet, but the file is on its way.
        if stored.paperless_document_id is not None or stored.status in (
            "uploading",
            "processing",
        ):
            plan.paperless_copies += 1


async def plan_erasure(
    session: AsyncSession, user_id: UUID, parties: Sequence[Party]
) -> dict[Party, ErasurePlan]:
    """What approving each party would delete or mask. Reads only.

    A record that also touches another party is not in the plan: it stays and
    only loses the link. A document or task of a project stays too.
    """
    if not parties:
        return {}
    graph = await _load(session, user_id)
    links = await _load_links(session, user_id, graph)
    plans = {party: _plan_for(party, graph, links) for party in parties}
    contents = await _load_contents(session, user_id, plans.values())
    for plan in plans.values():
        _add_contents(plan, contents)
    return plans


async def _lock(session: AsyncSession, user_id: UUID, party: Party) -> None:
    """Lock the party's records until the transaction ends, before they are
    judged. A change to one of them, or a new link to one, waits.

    The organization, contacts and deals come first: a record that is linked to
    one of them from then on cannot slip past the locks on what already is.
    """
    kind, party_id = party
    organization_ids: list[UUID] = []
    contact_ids: list[UUID] = []
    if kind == "organization":
        organization_ids = [party_id]
        await session.execute(
            select(Organization.id)
            .where(Organization.id == party_id, Organization.user_id == user_id)
            .with_for_update()
        )
        contact_ids = list(
            await session.scalars(
                select(Contact.id)
                .where(Contact.organization_id == party_id, Contact.user_id == user_id)
                .with_for_update()
            )
        )
        owned = or_(Deal.organization_id == party_id, Deal.contact_id.in_(contact_ids))
    elif kind == "contact":
        contact_ids = [party_id]
        await session.execute(
            select(Contact.id)
            .where(Contact.id == party_id, Contact.user_id == user_id)
            .with_for_update()
        )
        owned = Deal.contact_id == party_id
    else:
        owned = Deal.id == party_id
    deal_ids = list(
        await session.scalars(
            select(Deal.id).where(owned, Deal.user_id == user_id).with_for_update()
        )
    )

    interactions = or_(
        *(
            Interaction.id.in_(select(table.c.interaction_id).where(table.c[column].in_(ids)))
            for table, column, ids in (
                (interaction_organizations, "organization_id", organization_ids),
                (interaction_contacts, "contact_id", contact_ids),
                (interaction_deals, "deal_id", deal_ids),
            )
        )
    )
    interaction_ids = list(
        await session.scalars(
            select(Interaction.id)
            .where(Interaction.user_id == user_id, interactions)
            .with_for_update()
        )
    )
    documents = or_(
        *(
            Document.id.in_(select(table.c.document_id).where(table.c[column].in_(ids)))
            for table, column, ids in (
                (document_organizations, "organization_id", organization_ids),
                (document_contacts, "contact_id", contact_ids),
                (document_deals, "deal_id", deal_ids),
            )
        )
    )
    for query in (
        select(Document.id).where(Document.user_id == user_id, documents),
        select(Letter.id).where(Letter.user_id == user_id, Letter.deal_id.in_(deal_ids)),
        select(Task.id).where(
            Task.user_id == user_id,
            or_(
                Task.contact_id.in_(contact_ids),
                Task.deal_id.in_(deal_ids),
                Task.interaction_id.in_(interaction_ids),
            ),
        ),
        select(Note.id).where(
            Note.user_id == user_id,
            or_(
                Note.contact_id.in_(contact_ids),
                Note.organization_id.in_(organization_ids),
                Note.deal_id.in_(deal_ids),
            ),
        ),
    ):
        await session.execute(query.with_for_update())


async def erase_party(
    session: AsyncSession, user_id: UUID, mark_id: UUID, now: datetime
) -> ErasurePlan | None:
    """Erase the party of an approved mark. The caller commits, one transaction
    per party.

    The rule is checked again under lock: a party that is no longer due loses its
    mark and nothing else, and the result is None. Files go first, so that a
    store that refuses (StorageEraseError) leaves rows the erase can be retried
    from.
    """
    mark = await session.scalar(
        select(RetentionMark)
        .where(RetentionMark.id == mark_id, RetentionMark.user_id == user_id)
        .with_for_update()
    )
    if mark is None or mark.approved_at is None:
        return None
    party = party_of(mark)
    await _lock(session, user_id, party)
    status = (await evaluate(session, user_id, now, [party])).get(party)
    if status is None or not status.due:
        await session.delete(mark)
        await session.flush()
        return None

    plan = (await plan_erasure(session, user_id, [party]))[party]
    for key in plan.storage_keys:
        await delete_object_all_versions(key)
    await _erase_rows(session, user_id, mark_id, plan, now)
    return plan


async def _erase_rows(
    session: AsyncSession, user_id: UUID, mark_id: UUID, plan: ErasurePlan, now: datetime
) -> None:
    await queue_google_deletes(session, user_id, plan.contacts)

    # History, proposals and research hold copies of these records, and nothing
    # else cleans them up.
    audited = {
        "organization": plan.organizations,
        "contact": plan.contacts,
        "deal": plan.deals,
        "interaction": plan.interactions,
        "document": plan.documents,
        "task": plan.tasks,
        Note.audit_name: plan.notes,
    }
    for entity, ids in audited.items():
        await session.execute(
            delete(AuditEvent).where(
                AuditEvent.user_id == user_id,
                AuditEvent.entity_type == entity,
                AuditEvent.entity_id.in_(ids),
            )
        )
    every_id = [i for ids in plan.ids().values() for i in ids]
    await _delete_proposals(session, user_id, every_id)
    await session.execute(
        delete(ResearchRun).where(
            ResearchRun.user_id == user_id,
            ResearchRun.target_id.in_([*plan.organizations, *plan.contacts]),
        )
    )

    for model, ids in (
        (Letter, plan.letters),
        (SequenceEnrollment, plan.enrollments),
        (Task, plan.tasks),
        (Note, plan.notes),
        (Document, plan.documents),
        (Interaction, plan.interactions),
    ):
        await session.execute(delete(model).where(model.user_id == user_id, model.id.in_(ids)))

    await _detach_deals(session, user_id, plan.deals)
    await _mask_deals(session, user_id, plan.deals, now)
    await _keep_blocked(session, user_id, plan.organizations, plan.lead_candidates, now)

    for parent, parent_ids in (
        (LeadCandidate, plan.lead_candidates),
        (Contact, plan.contacts),
        (Organization, plan.organizations),
    ):
        await session.execute(
            delete(parent).where(parent.user_id == user_id, parent.id.in_(parent_ids))
        )
    # Gone by cascade already, except for a deal: its row survives.
    await session.execute(
        delete(RetentionMark).where(RetentionMark.id == mark_id, RetentionMark.user_id == user_id)
    )


async def _keep_blocked(
    session: AsyncSession,
    user_id: UUID,
    organization_ids: list[UUID],
    candidate_ids: list[UUID],
    now: datetime,
) -> None:
    """Put the do-not-contact ones among the organizations on the block list
    before they go, so that the company is not collected again: under its own
    name and under those of its lead candidates, which can differ. An existing
    block stays as it is."""
    marked = select(Organization.id).where(
        Organization.user_id == user_id,
        Organization.id.in_(organization_ids),
        Organization.do_not_contact,
    )
    names = list(
        await session.scalars(select(Organization.name).where(Organization.id.in_(marked)))
    )
    names += await session.scalars(
        select(LeadCandidate.company_name).where(
            LeadCandidate.user_id == user_id,
            LeadCandidate.id.in_(candidate_ids),
            LeadCandidate.promoted_organization_id.in_(marked),
        )
    )
    # Not `block_company`: that also erases lead data and updates a block, and
    # its lock comes before the row locks already held here.
    for name in names:
        await session.execute(
            insert(LeadBlock)
            .values(
                user_id=user_id,
                name_key=company_key(name),
                company_name=name,
                reason="other",
                blocked_at=now,
                note="Added when the organization was deleted (data retention)",
            )
            .on_conflict_do_nothing(constraint="uq_lead_blocks_user_name_key")
        )


async def _delete_proposals(session: AsyncSession, user_id: UUID, record_ids: list[UUID]) -> None:
    """Delete the user's proposals, in any status, that are about one of the
    records or name one in a payload, such as a contact that research proposed
    for an organization. A deleted create takes the proposals that refer to the
    record it would have made with it. An approved create made its record: one
    that survives keeps the other proposals about it."""
    rows = (
        await session.execute(
            select(
                AgentProposal.id,
                AgentProposal.target_id,
                AgentProposal.entity_id,
                AgentProposal.status,
                AgentProposal.proposed_payload,
                AgentProposal.applied_payload,
            ).where(AgentProposal.user_id == user_id)
        )
    ).all()
    named: dict[UUID, set[str]] = {}
    for row in rows:
        values: list[Any] = [row.target_id, row.entity_id]
        for payload in (row.proposed_payload, row.applied_payload or {}):
            for value in payload.values():
                values.extend(value if isinstance(value, list) else [value])
        named[row.id] = {str(v) for v in values if isinstance(v, str | UUID)}

    gone = {str(i) for i in record_ids}
    doomed: set[UUID] = set()
    while found := [row for row in rows if row.id not in doomed and named[row.id] & gone]:
        for row in found:
            doomed.add(row.id)
            if row.entity_id is not None and row.status != "approved":
                gone.add(str(row.entity_id))
    await session.execute(
        delete(AgentProposal).where(AgentProposal.user_id == user_id, AgentProposal.id.in_(doomed))
    )


async def _detach_deals(session: AsyncSession, user_id: UUID, deal_ids: list[UUID]) -> None:
    """Take the deals off the records that stay. A masked deal's row survives,
    so no cascade does it, and its page would still show them."""
    # Counted as a write, so that a form still open on a record cannot put the
    # link back.
    linked: tuple[tuple[type[Interaction] | type[Document], Table], ...] = (
        (Interaction, interaction_deals),
        (Document, document_deals),
    )
    for model, table in linked:
        own_id = table.c[0]
        await session.execute(
            update(model)
            .where(
                model.user_id == user_id,
                model.id.in_(select(own_id).where(table.c.deal_id.in_(deal_ids))),
            )
            .values(version=model.version + 1)
        )
        await session.execute(
            delete(table).where(
                table.c.deal_id.in_(
                    select(Deal.id).where(Deal.user_id == user_id, Deal.id.in_(deal_ids))
                )
            )
        )
    for record in (Task, Note):
        await session.execute(
            update(record)
            .where(record.user_id == user_id, record.deal_id.in_(deal_ids))
            .values(deal_id=None, version=record.version + 1)
        )


async def _mask_deals(
    session: AsyncSession, user_id: UUID, deal_ids: list[UUID], now: datetime
) -> None:
    """Strip everything personal from the deals and keep what the statistics read."""
    mine = (Deal.user_id == user_id, Deal.id.in_(deal_ids))
    await session.execute(
        update(Deal)
        .where(*mine)
        .values(
            title=ANONYMIZED_TITLE,
            notes=None,
            lost_reason=None,
            fit_reason=None,
            revisit_at=None,
            contact_id=None,
            organization_id=None,
            anonymized_at=now,
            # A bulk update does not count the version up by itself, and a form
            # still open on the deal must not write the old text back.
            version=Deal.version + 1,
        )
    )
    # A dead deal leaves the pipeline, without a stage event: one today would
    # count as a loss this quarter.
    await session.execute(
        update(Deal)
        .where(*mine, Deal.stage.in_(OPEN_STAGES))
        .values(stage="lost", probability=0, closed_at=Deal.stage_changed_at)
    )
    await session.execute(
        update(DealStageEvent)
        .where(DealStageEvent.deal_id.in_(select(Deal.id).where(*mine)))
        .values(lost_reason=None)
    )
