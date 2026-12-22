"""The agent API (#320): context for an external agent, and proposals (#321).

`/v1/agent/*`, public as `/api/v1/agent/*` (the ingress strips `/api`). Every
route authenticates with an API token and nothing else (app/auth/agent.py), and
returns the token owner's rows only. Compact output; see app/schemas/agent.py.

Reading is the whole of it, with one exception: `POST /proposals`. A proposal
stages a change in `agent_proposals` and nothing else; the CRM is untouched until
the operator approves it in the web client (app/routers/proposals.py). It needs
a token with the `propose` scope.

The one rule for this file: it never imports `current_active_user`, and no
session route imports `current_token_user`. That is the boundary that keeps a
read-only token away from everything a session can do.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import ColumnElement, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload, selectinload

from app.archive import live, require_live
from app.auth.agent import current_token_user, proposing_token_user
from app.auth.users import User
from app.briefing import DayWindow, briefing_queries
from app.config import settings
from app.db import get_session
from app.lead_privacy import redact_person_names
from app.models import Contact, Deal, DealStageEvent, Interaction, Organization, Task
from app.models.deal import OPEN_STAGES
from app.models.interaction import interaction_contacts, interaction_organizations
from app.models.proposal import AgentProposal
from app.models.search import SEARCHABLES
from app.models.sequence import SequenceTemplate
from app.proposals import (
    check_applies,
    check_not_already_proposed,
    check_references,
    entity_label,
    load_target,
    validate_payload,
)
from app.routers.briefing import current_time
from app.routers.search import MIN_QUERY_LENGTH, checked_terms, search_one
from app.schemas.agent import (
    AgentContact,
    AgentDeal,
    AgentDealDetail,
    AgentHit,
    AgentInteraction,
    AgentOrganization,
    AgentOrgContact,
    AgentOrgDeal,
    AgentPipeline,
    AgentRef,
    AgentSearch,
    AgentSequenceStep,
    AgentSequenceTemplate,
    AgentSequenceTemplates,
    AgentStageEvent,
    AgentTask,
    AgentTasks,
    HitType,
)
from app.schemas.proposal import ProposalCreate, ProposalSubmitted

router = APIRouter(prefix="/v1/agent", tags=["agent"])

# Per type, so the whole answer stays small.
MAX_HITS = 20
RECENT_INTERACTIONS = 5
EXCERPT_LENGTH = 280
MAX_ORG_CONTACTS = 25
MAX_PIPELINE_DEALS = 200
RECENT_STAGE_EVENTS = 10
MAX_OPEN_TASKS = 20

# Searched in this order; the value is the hit's `type`.
_SEARCH_TYPES: dict[str, HitType] = {
    "contacts": "contact",
    "organizations": "organization",
    "deals": "deal",
}


def _excerpt(text: str | None) -> str | None:
    if not text:
        return None
    collapsed = " ".join(text.split())
    if len(collapsed) <= EXCERPT_LENGTH:
        return collapsed or None
    return collapsed[:EXCERPT_LENGTH].rstrip() + "…"


def _or_none[T](items: list[T]) -> list[T] | None:
    return items or None


def _interactions(rows: list[Interaction]) -> list[AgentInteraction] | None:
    return _or_none(
        [
            AgentInteraction(
                id=i.id,
                kind=i.kind,
                subject=i.subject,
                occurred_at=i.occurred_at,
                done=i.done,
                notes_excerpt=_excerpt(i.notes),
            )
            for i in rows
        ]
    )


async def _recent_interactions(
    session: AsyncSession, user: User, now: datetime, link: Any, column: Any, entity_id: UUID
) -> list[AgentInteraction] | None:
    rows = await session.scalars(
        select(Interaction)
        .join(link, link.c.interaction_id == Interaction.id)
        .where(
            Interaction.user_id == user.id,
            column == entity_id,
            live(Interaction),
            # Planned meetings are not activity; they would crowd out the past.
            Interaction.occurred_at <= now,
        )
        .order_by(Interaction.occurred_at.desc(), Interaction.id)
        .limit(RECENT_INTERACTIONS)
        .options(raiseload("*"))
    )
    return _interactions(list(rows))


async def _open_tasks(
    session: AsyncSession, user: User, now: datetime, about: ColumnElement[bool]
) -> tuple[list[AgentTask] | None, bool | None]:
    """The caller's open tasks matching `about`, soonest due first, and whether more exist."""
    window = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))
    rows = list(
        await session.scalars(
            select(Task)
            .where(Task.user_id == user.id, Task.done.is_(False), live(Task), about)
            .order_by(Task.due_date.asc().nulls_last(), Task.created.asc(), Task.id.asc())
            .limit(MAX_OPEN_TASKS + 1)
            .options(selectinload(Task.contact), selectinload(Task.deal), raiseload("*"))
        )
    )
    tasks = [
        _task(t, window, late=t.due_date is not None and t.due_date < window.start)
        for t in rows[:MAX_OPEN_TASKS]
    ]
    return _or_none(tasks), True if len(rows) > MAX_OPEN_TASKS else None


@router.get("/search", response_model=AgentSearch, response_model_exclude_none=True)
async def search(
    q: str = Query(min_length=MIN_QUERY_LENGTH, max_length=200),
    limit: int = Query(default=5, ge=1, le=MAX_HITS),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_token_user),
) -> AgentSearch:
    """Contacts, organizations and open deals matching every word of `q`."""
    terms = checked_terms(q)
    hits: list[AgentHit] = []
    for searchable in SEARCHABLES:
        hit_type = _SEARCH_TYPES.get(searchable.key)
        if hit_type is None:
            continue
        # A won or lost deal is history, not context for what to do next.
        where = [Deal.stage.in_(OPEN_STAGES)] if searchable.key == "deals" else []
        group = await search_one(session, searchable, user.id, terms, 0, limit, where=where)
        hits.extend(
            AgentHit(type=hit_type, id=h.id, title=h.title, subtitle=h.subtitle)
            for h in group.items
        )
    return AgentSearch(q=" ".join(terms), hits=hits)


@router.get("/contacts/{contact_id}", response_model=AgentContact, response_model_exclude_none=True)
async def get_contact(
    contact_id: UUID,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_token_user),
) -> AgentContact:
    """A contact's profile, last interactions and open tasks. Archived ones are flagged.

    `open_tasks` are the open tasks about the contact or one of their deals, any due
    date, soonest first, at most 20 (`open_tasks_truncated` when there are more).
    """
    contact = await session.get(Contact, contact_id)
    if contact is None or contact.user_id != user.id:
        raise HTTPException(status_code=404, detail="Contact not found")
    organization = contact.organization
    their_deals = select(Deal.id).where(Deal.user_id == user.id, Deal.contact_id == contact.id)
    open_tasks, open_tasks_truncated = await _open_tasks(
        session,
        user,
        now,
        or_(Task.contact_id == contact.id, Task.deal_id.in_(their_deals)),
    )
    return AgentContact(
        id=contact.id,
        name=contact.name,
        archived=True if contact.archived_at is not None else None,
        job_title=contact.job_title,
        organization=AgentRef(id=organization.id, name=organization.name)
        if organization is not None
        else None,
        email=contact.email,
        phone=contact.phone,
        city=contact.city,
        country=contact.country,
        lifecycle_status=contact.lifecycle_status,
        relation_type=contact.relation_type,
        tags=_or_none(list(contact.tags)),
        notes=_excerpt(contact.notes),
        recent_interactions=await _recent_interactions(
            session, user, now, interaction_contacts, interaction_contacts.c.contact_id, contact.id
        ),
        open_tasks=open_tasks,
        open_tasks_truncated=open_tasks_truncated,
    )


@router.get(
    "/organizations/{organization_id}",
    response_model=AgentOrganization,
    response_model_exclude_none=True,
)
async def get_organization(
    organization_id: UUID,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_token_user),
) -> AgentOrganization:
    """An organization with its people, open deals, last interactions and open tasks.

    `open_tasks` are the open tasks about its people, its deals or deals of its people,
    any due date, soonest first, at most 20 (`open_tasks_truncated` when there are more).
    """
    organization = await session.get(Organization, organization_id)
    if organization is None or organization.user_id != user.id:
        raise HTTPException(status_code=404, detail="Organization not found")
    people = await session.scalars(
        select(Contact)
        .where(
            Contact.user_id == user.id, Contact.organization_id == organization.id, live(Contact)
        )
        .order_by(func.lower(Contact.name), Contact.id)
        .limit(MAX_ORG_CONTACTS)
        .options(raiseload("*"))
    )
    deals = await session.scalars(
        select(Deal)
        .where(
            Deal.user_id == user.id,
            Deal.organization_id == organization.id,
            Deal.stage.in_(OPEN_STAGES),
            live(Deal),
        )
        .order_by(Deal.stage_changed_at.desc(), Deal.id)
        .options(selectinload(Deal.contact), raiseload("*"))
    )
    # Not the lists above: those are capped, and open and live only. An open task on a
    # won deal or an archived person is still work that must not be proposed twice.
    all_people = select(Contact.id).where(
        Contact.user_id == user.id, Contact.organization_id == organization.id
    )
    all_deals = select(Deal.id).where(
        Deal.user_id == user.id,
        or_(Deal.organization_id == organization.id, Deal.contact_id.in_(all_people)),
    )
    open_tasks, open_tasks_truncated = await _open_tasks(
        session, user, now, or_(Task.contact_id.in_(all_people), Task.deal_id.in_(all_deals))
    )
    return AgentOrganization(
        id=organization.id,
        name=organization.name,
        archived=True if organization.archived_at is not None else None,
        domain=organization.domain,
        email=organization.email,
        phone=organization.phone,
        address=organization.address,
        industry=organization.industry,
        notes=_excerpt(organization.notes),
        contacts=_or_none(
            [AgentOrgContact(id=c.id, name=c.name, job_title=c.job_title) for c in people]
        ),
        open_deals=_or_none(
            [
                AgentOrgDeal(
                    id=d.id,
                    title=d.title,
                    stage=d.stage,
                    currency=d.currency,
                    expected_value=d.expected_value,
                    contact_id=d.contact_id,
                    contact_name=d.contact_name,
                )
                for d in deals
            ]
        ),
        recent_interactions=await _recent_interactions(
            session,
            user,
            now,
            interaction_organizations,
            interaction_organizations.c.organization_id,
            organization.id,
        ),
        open_tasks=open_tasks,
        open_tasks_truncated=open_tasks_truncated,
    )


@router.get("/deals/open", response_model=AgentPipeline, response_model_exclude_none=True)
async def open_deals(
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_token_user),
) -> AgentPipeline:
    """The open pipeline: every deal still being prepared or competed for."""
    window = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))
    open_ = (Deal.user_id == user.id, Deal.stage.in_(OPEN_STAGES), live(Deal))
    stage_order = case({stage: i for i, stage in enumerate(OPEN_STAGES)}, value=Deal.stage)
    rows = list(
        await session.scalars(
            select(Deal)
            .where(*open_)
            .order_by(
                stage_order, Deal.expected_close_date.asc().nulls_last(), Deal.created_at, Deal.id
            )
            .limit(MAX_PIPELINE_DEALS + 1)
        )
    )
    totals: dict[str, Decimal] = {
        currency: total
        for currency, total in (
            await session.execute(
                select(Deal.currency, func.sum(Deal.expected_value))
                .where(*open_)
                .group_by(Deal.currency)
                .having(func.sum(Deal.expected_value).is_not(None))
                .order_by(Deal.currency)
            )
        ).tuples()
        if total is not None
    }
    return AgentPipeline(
        deals=[
            AgentDeal(
                id=d.id,
                title=d.title,
                stage=d.stage,
                currency=d.currency,
                days_in_stage=window.days_late(d.stage_changed_at),
                expected_value=d.expected_value,
                probability=d.probability,
                expected_close_date=d.expected_close_date,
                contact_id=d.contact_id,
                contact_name=d.contact_name,
                organization_id=d.organization_id,
                organization_name=d.organization_name,
            )
            for d in rows[:MAX_PIPELINE_DEALS]
        ],
        totals=totals,
        truncated=True if len(rows) > MAX_PIPELINE_DEALS else None,
    )


@router.get("/deals/{deal_id}", response_model=AgentDealDetail, response_model_exclude_none=True)
async def get_deal(
    deal_id: UUID,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_token_user),
) -> AgentDealDetail:
    """One deal in any stage, with who it is with, its latest stage moves and open tasks.

    Archived ones are flagged. `open_tasks` are the open tasks about the deal, any due
    date, soonest first, at most 20 (`open_tasks_truncated` when there are more).
    """
    deal = await session.get(Deal, deal_id)
    if deal is None or deal.user_id != user.id:
        raise HTTPException(status_code=404, detail="Deal not found")
    window = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))
    # The deal is the caller's, checked above, so its events need no user filter.
    events = await session.scalars(
        select(DealStageEvent)
        .where(DealStageEvent.deal_id == deal.id)
        .order_by(DealStageEvent.changed_at.desc(), DealStageEvent.id)
        .limit(RECENT_STAGE_EVENTS)
    )
    contact = deal.contact
    organization = deal.organization
    open_tasks, open_tasks_truncated = await _open_tasks(
        session, user, now, Task.deal_id == deal.id
    )
    return AgentDealDetail(
        id=deal.id,
        title=deal.title,
        stage=deal.stage,
        currency=deal.currency,
        days_in_stage=window.days_late(deal.stage_changed_at),
        archived=True if deal.archived_at is not None else None,
        value_type=deal.value_type,
        fixed_value=deal.fixed_value,
        rate=deal.rate,
        rate_unit=deal.rate_unit,
        estimated_volume=deal.estimated_volume,
        volume_unit=deal.volume_unit,
        expected_value=deal.expected_value,
        probability=deal.probability,
        expected_close_date=deal.expected_close_date,
        closed_at=deal.closed_at,
        lost_reason=deal.lost_reason,
        contact=AgentRef(id=contact.id, name=contact.name) if contact is not None else None,
        organization=AgentRef(id=organization.id, name=organization.name)
        if organization is not None
        else None,
        notes=_excerpt(deal.notes),
        stage_events=_or_none(
            [
                AgentStageEvent(
                    from_stage=e.from_stage,
                    to_stage=e.to_stage,
                    changed_at=e.changed_at,
                    lost_reason=e.lost_reason,
                )
                for e in events
            ]
        ),
        open_tasks=open_tasks,
        open_tasks_truncated=open_tasks_truncated,
    )


def _task(task: Task, window: DayWindow, *, late: bool) -> AgentTask:
    return AgentTask(
        id=task.id,
        title=task.title,
        priority=task.priority,
        due_date=task.due_date,
        days_late=window.days_late(task.due_date) if late and task.due_date else None,
        contact_id=task.contact_id,
        contact_name=task.contact_name,
        deal_id=task.deal_id,
        deal_title=task.deal_title,
    )


@router.get("/tasks/today", response_model=AgentTasks, response_model_exclude_none=True)
async def tasks_today(
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_token_user),
) -> AgentTasks:
    """Open tasks that are overdue, and those due today, in the operator's timezone."""
    window = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))
    queries = briefing_queries(user.id, window)
    overdue = list(await session.scalars(queries.overdue_tasks))
    today = list(await session.scalars(queries.tasks_today))
    return AgentTasks(
        date=window.today,
        timezone=window.tz.key,
        overdue=[_task(t, window, late=True) for t in overdue],
        today=[_task(t, window, late=False) for t in today],
    )


@router.get(
    "/sequence-templates", response_model=AgentSequenceTemplates, response_model_exclude_none=True
)
async def sequence_templates(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_token_user),
) -> AgentSequenceTemplates:
    """The operator's outreach sequences: the ids a sequence_template_id refers to (#548)."""
    rows = await session.scalars(
        select(SequenceTemplate)
        .where(SequenceTemplate.user_id == user.id)
        .order_by(SequenceTemplate.name, SequenceTemplate.id)
    )
    return AgentSequenceTemplates(
        templates=[
            AgentSequenceTemplate(
                id=t.id,
                name=t.name,
                steps=[
                    AgentSequenceStep(
                        **{
                            **step,
                            "only_if_previous_done": step.get("only_if_previous_done") or None,
                        }
                    )
                    for step in t.steps
                ],
                end_action=t.end_action,
            )
            for t in rows
        ]
    )


@router.post("/proposals", response_model=ProposalSubmitted, status_code=201)
async def submit_proposal(
    body: ProposalCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(proposing_token_user),
) -> AgentProposal:
    """Stage a create, update or archive for the operator to approve.

    Checked now against the entity's own schema, so a proposal that could never
    be applied is refused at once instead of waiting in the inbox. Nothing in the
    CRM changes.
    """
    payload = validate_payload(body.entity_type, body.action, body.payload)
    if body.target_id is not None:
        target = await load_target(session, body.entity_type, body.target_id, user)
        require_live(target, entity_label(body.entity_type))
    parents = await check_references(session, payload, user)
    if body.entity_type == "lead_candidate":
        # Before check_applies, so its lock outlives that savepoint's rollback.
        await check_not_already_proposed(session, payload, user)
    await check_applies(
        session, body.entity_type, body.action, body.target_id, payload, user, parents
    )
    reason = body.reason
    if body.entity_type == "lead_candidate":
        # Like the report: no names of people until a letter has gone out (GDPR.md).
        reason = redact_person_names(reason)[0]
    proposal = AgentProposal(
        user_id=user.id,
        api_token_id=request.state.api_token_id,
        entity_type=body.entity_type,
        action=body.action,
        target_id=body.target_id,
        proposed_payload=payload,
        reason=reason,
        # The id the record will get on approval; other proposals may use it.
        entity_id=uuid4() if body.action == "create" else None,
        depends_on=parents,
    )
    session.add(proposal)
    await session.commit()
    await session.refresh(proposal)
    return proposal
