from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user
from app.auth.users import User
from app.db import contains, count_rows, get_session
from app.leads import ObjectionConflictError, block_company
from app.models.lead import LeadBlock, LeadCandidate
from app.schemas.lead import (
    LeadBlockCreate,
    LeadBlockRead,
    LeadCandidateRead,
    LeadCategory,
    LeadStatus,
    LeadVerdict,
)
from app.schemas.page import Page

router = APIRouter(prefix="/leads", tags=["leads"])


async def _get_owned(session: AsyncSession, lead_id: UUID, user: User) -> LeadCandidate:
    """The candidate, or 404 — whether it is missing or simply someone else's."""
    lead = await session.get(LeadCandidate, lead_id)
    if lead is None or lead.user_id != user.id:
        raise HTTPException(status_code=404, detail="Lead candidate not found")
    return lead


@router.get("/", response_model=Page[LeadCandidateRead])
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
) -> Page[LeadCandidateRead]:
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
    return Page[LeadCandidateRead](
        items=[LeadCandidateRead.model_validate(r) for r in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


# Declared above /{lead_id} on purpose: a UUID path parameter would otherwise
# swallow "blocks" and answer with a 422 (see /captures/count).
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


@router.get("/{lead_id}", response_model=LeadCandidateRead)
async def get_lead(
    lead_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LeadCandidateRead:
    return LeadCandidateRead.model_validate(await _get_owned(session, lead_id, user))
