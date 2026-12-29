from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sequences
from app.archive import require_live
from app.auth import current_active_user
from app.auth.users import User
from app.db import contains, count_rows, get_session, one_at_a_time, reserved_id
from app.lead_overview import lead_overviews
from app.leads import (
    ObjectionConflictError,
    block_company,
    check_new_candidate,
    is_blocked,
    lead_lock_key,
    link_lead,
    match_reasons,
    matching_organizations,
)
from app.models.lead import LeadBlock, LeadCandidate
from app.models.organization import Organization
from app.routers import deals as deals_router
from app.routers import organizations as organizations_router
from app.schemas.deal import DealCreate
from app.schemas.lead import (
    LeadBlockCreate,
    LeadBlockRead,
    LeadCandidateCreate,
    LeadCandidateRead,
    LeadCategory,
    LeadDeal,
    LeadLink,
    LeadOrganizationMatch,
    LeadPromote,
    LeadPromoteResult,
    LeadRead,
    LeadStatus,
    LeadVerdict,
)
from app.schemas.organization import OrganizationCreate
from app.schemas.page import Page
from app.stage_probabilities import read_deal, stage_defaults

router = APIRouter(prefix="/leads", tags=["leads"])


async def _get_owned(session: AsyncSession, lead_id: UUID, user: User) -> LeadCandidate:
    """The candidate, or 404 — whether it is missing or simply someone else's."""
    lead = await session.get(LeadCandidate, lead_id)
    if lead is None or lead.user_id != user.id:
        raise HTTPException(status_code=404, detail="Lead candidate not found")
    return lead


async def _read_leads(
    session: AsyncSession, user: User, leads: list[LeadCandidate]
) -> list[LeadRead]:
    """The leads with their deal and last activity, read for all at once."""
    overviews = await lead_overviews(
        session,
        user.id,
        {lead.promoted_organization_id for lead in leads if lead.promoted_organization_id},
    )
    items: list[LeadRead] = []
    for lead in leads:
        item = LeadRead.model_validate(lead)
        org_id = lead.promoted_organization_id
        overview = overviews.get(org_id) if org_id else None
        if overview is not None:
            if overview.open_deal is not None:
                item.open_deal = LeadDeal(
                    id=overview.open_deal.id,
                    title=overview.open_deal.title,
                    stage=overview.open_deal.stage,
                )
            item.last_activity_on = overview.last_activity_on
        items.append(item)
    return items


@router.get("/", response_model=Page[LeadRead])
async def list_leads(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    status: LeadStatus | None = Query(default=None),
    verdict: LeadVerdict | None = Query(default=None),
    category: LeadCategory | None = Query(default=None),
    min_score: int | None = Query(default=None, ge=0, le=10),
    city: str | None = Query(default=None),
    industry: str | None = Query(default=None),
    search: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[LeadRead]:
    q = select(LeadCandidate).where(LeadCandidate.user_id == user.id)
    if status:
        q = q.where(LeadCandidate.status == status)
    if verdict:
        q = q.where(LeadCandidate.verdict == verdict)
    if category:
        q = q.where(LeadCandidate.category == category)
    if min_score is not None:
        q = q.where(LeadCandidate.score >= min_score)
    if city:
        q = q.where(contains(LeadCandidate.city, city))
    if industry:
        q = q.where(contains(LeadCandidate.industry, industry))
    if search:
        q = q.where(contains(LeadCandidate.company_name, search))

    total = await count_rows(session, q)
    # Best first; unscored candidates last, since "not yet rated" is not "worst".
    result = await session.execute(
        q.order_by(
            LeadCandidate.score.desc().nulls_last(),
            LeadCandidate.company_name,
            LeadCandidate.id,
        )
        .offset(skip)
        .limit(limit)
    )
    return Page[LeadRead](
        items=await _read_leads(session, user, list(result.scalars().all())),
        total=total,
        skip=skip,
        limit=limit,
    )


# Declared above /{lead_id} on purpose: a UUID path parameter would otherwise
# swallow "blocks" and answer with a 422 (see /proposals/count).
@router.get("/blocks", response_model=Page[LeadBlockRead])
async def list_blocks(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[LeadBlockRead]:
    q = select(LeadBlock).where(LeadBlock.user_id == user.id)
    total = await count_rows(session, q)
    result = await session.execute(
        q.order_by(LeadBlock.company_name, LeadBlock.id).offset(skip).limit(limit)
    )
    return Page[LeadBlockRead](
        items=[LeadBlockRead.model_validate(r) for r in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.post("/blocks", response_model=LeadBlockRead, status_code=201)
async def create_block(
    body: LeadBlockCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LeadBlockRead:
    """Block a company and erase its lead candidates, in one transaction.

    An objection (Art. 21 GDPR) comes through here, also for a company that is
    no candidate. Posting a blocked company again updates its block.
    """
    try:
        block = await block_company(
            session,
            user,
            company_name=body.company_name,
            reason=body.reason,
            blocked_on=body.blocked_on,
            note=body.note,
        )
    except ObjectionConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    await session.commit()
    await session.refresh(block)
    return LeadBlockRead.model_validate(block)


@router.delete("/blocks/{block_id}", status_code=204)
async def delete_block(
    block_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Response:
    """Remove a block entered by mistake. Someone else's block is a 404."""
    block = await session.get(LeadBlock, block_id)
    if block is None or block.user_id != user.id:
        raise HTTPException(status_code=404, detail="Block not found")
    await session.delete(block)
    await session.commit()
    return Response(status_code=204)


@router.get("/{lead_id}", response_model=LeadRead)
async def get_lead(
    lead_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LeadRead:
    lead = await _get_owned(session, lead_id, user)
    return (await _read_leads(session, user, [lead]))[0]


@router.get("/{lead_id}/organization-matches", response_model=list[LeadOrganizationMatch])
async def organization_matches(
    lead_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> list[LeadOrganizationMatch]:
    """Organizations that look like this company, and why. Informs, never blocks."""
    lead = await _get_owned(session, lead_id, user)
    return [
        LeadOrganizationMatch(
            id=org.id,
            name=org.name,
            domain=org.domain,
            do_not_contact=org.do_not_contact,
            matched_by=match_reasons(lead, org),
        )
        for org in await matching_organizations(session, lead)
    ]


async def apply_create(
    session: AsyncSession, body: LeadCandidateCreate, user: User, *, id: UUID | None = None
) -> LeadCandidate:
    """Add a lead candidate without committing; 409 when the company is refused.

    Only an approved agent proposal (#533) gets here: there is no session route.
    Runs the same checks at submission (inside a savepoint) and at approval.
    """
    await one_at_a_time(session, lead_lock_key(user.id))
    lead = LeadCandidate(**body.model_dump(), status="checked", user_id=user.id, **reserved_id(id))
    await check_new_candidate(session, lead)
    session.add(lead)
    await session.flush()
    return lead


def _organization_body(lead: LeadCandidate) -> OrganizationCreate:
    place = " ".join(p for p in (lead.postal_code, lead.city) if p)
    address = ", ".join(p for p in (lead.address, place) if p)
    notes = [f"Source: {lead.source}, collected {lead.collected_on.isoformat()}"]
    if lead.firmenbuch_number:
        notes.insert(0, f"Firmenbuch: {lead.firmenbuch_number}")
    if lead.source_url:
        notes.append(lead.source_url)
    return OrganizationCreate(
        name=lead.company_name,
        domain=lead.domain,
        industry=lead.industry,
        address=address or None,
        notes="\n".join(notes),
    )


async def _lock_linkable(session: AsyncSession, lead_id: UUID, user: User) -> LeadCandidate:
    """The user's candidate, row-locked, if it may still be promoted or linked.

    The lock makes a double click wait for the first request, which then finds
    the candidate linked and gets 409.
    """
    lead = await session.scalar(
        select(LeadCandidate)
        .where(LeadCandidate.id == lead_id, LeadCandidate.user_id == user.id)
        .with_for_update()
    )
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead candidate not found")
    if lead.promoted_organization_id is not None:
        raise HTTPException(status_code=409, detail="This candidate was already promoted")
    if lead.status == "dnc":
        raise HTTPException(status_code=409, detail="This candidate is marked do not contact")
    if await is_blocked(session, user.id, lead.company_name):
        raise HTTPException(status_code=409, detail="This company is on the block list")
    return lead


async def _linkable_organization(
    session: AsyncSession, organization_id: UUID, user: User
) -> Organization:
    """The user's live organization, if it may be written to."""
    found = await session.get(Organization, organization_id)
    if found is None or found.user_id != user.id:
        raise HTTPException(status_code=404, detail="Organization not found")
    require_live(found, "Organization")
    if found.do_not_contact:
        raise HTTPException(status_code=409, detail="This organization is marked do not contact")
    return found


@router.post("/{lead_id}/link", response_model=LeadRead)
async def link_lead_to_organization(
    lead_id: UUID,
    body: LeadLink,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LeadRead:
    """Link a candidate to an organization that already exists. Creates no
    organization and no deal.

    The same lock and checks as promote. A `checked` candidate whose
    organization has been written to already becomes `contacted`.
    """
    lead = await _lock_linkable(session, lead_id, user)
    organization = await _linkable_organization(session, body.organization_id, user)
    await link_lead(session, lead, organization)
    await session.commit()
    await session.refresh(lead)
    return (await _read_leads(session, user, [lead]))[0]


@router.post("/{lead_id}/promote", response_model=LeadPromoteResult, status_code=201)
async def promote_lead(
    lead_id: UUID,
    body: LeadPromote,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LeadPromoteResult:
    """Make a candidate a relationship: an organization and a draft deal.

    One transaction: the organization, the deal and the link are committed
    together or not at all. The row lock makes a double click wait for the
    first request, which then finds the candidate promoted and gets 409.
    """
    lead = await _lock_linkable(session, lead_id, user)

    organization: Organization
    if body.organization_id is not None:
        organization = await _linkable_organization(session, body.organization_id, user)
    else:
        # Matches warn, but a DNC look-alike must not be bypassed by a clean copy.
        if any(m.do_not_contact for m in await matching_organizations(session, lead)):
            raise HTTPException(
                status_code=409,
                detail="An organization with this name or domain is marked do not contact",
            )
        organization = await organizations_router.apply_create(
            session, _organization_body(lead), user
        )

    deal = await deals_router.apply_create(
        session,
        DealCreate(
            title=body.deal_title or lead.company_name,
            stage="draft",
            source="outbound",
            notes=lead.entry_angle,
            organization_id=organization.id,
        ),
        user,
    )
    if body.sequence_template_id is not None:
        # Same transaction: if the sequence cannot start, nothing is promoted.
        template = await sequences.get_owned_template(session, body.sequence_template_id, user)
        await sequences.enroll(session, user, deal, template, started_at=datetime.now(UTC))
    lead.promoted_organization = organization
    await session.commit()
    await session.refresh(lead)
    await session.refresh(deal)
    return LeadPromoteResult(
        lead=LeadCandidateRead.model_validate(lead),
        deal=read_deal(deal, await stage_defaults(session, user.id)),
    )
