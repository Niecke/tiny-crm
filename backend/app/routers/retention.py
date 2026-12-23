"""Outreach data due for deletion (#596): list, approve, keep.

Session only (`current_active_user`): deleting is the operator's decision, so no
API token and no agent reaches this. The worker does the erasing
(`app.jobs.leads.erase_approved`).
"""

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from procrastinate.exceptions import ProcrastinateException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.db import get_session
from app.jobs.leads import defer_erase
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.organization import Organization
from app.models.retention import RetentionMark
from app.retention import (
    Party,
    PartyKind,
    PartyStatus,
    contact_party,
    current_marks,
    evaluate,
    is_pending,
    party_of,
    pending_count,
    plan_erasure,
)
from app.routers.briefing import current_time
from app.schemas.page import Page
from app.schemas.retention import (
    RecordRetention,
    RetentionApproveAll,
    RetentionApproved,
    RetentionCounts,
    RetentionEntry,
    RetentionPending,
    RetentionState,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/retention", tags=["retention"])


async def record_retention(
    session: AsyncSession, record: Organization | Contact, now: datetime
) -> RecordRetention:
    """What the record page says. A contact of an organization shares its
    organization's answer."""
    party: Party = (
        ("organization", record.id)
        if isinstance(record, Organization)
        else contact_party(record.id, record.organization_id)
    )
    status = (await evaluate(session, record.user_id, now, [party]))[party]
    state: RetentionState
    if not status.outreach:
        state = "not_outreach"
    elif status.reasons:
        state = "kept"
    elif not status.due:
        state = "scheduled"
    else:
        kind, party_id = party
        column = (
            RetentionMark.organization_id if kind == "organization" else RetentionMark.contact_id
        )
        mark = await session.scalar(
            select(RetentionMark).where(RetentionMark.user_id == record.user_id, column == party_id)
        )
        if mark is None:
            # Past its date; the next nightly run lists it.
            state = "scheduled"
        else:
            state = "due" if is_pending(mark) else "approved"
    return RecordRetention(
        status=state,
        reasons=status.reasons if state == "kept" else [],
        last_contact_on=status.last_contact_on,
        due_on=status.due_on,
    )


async def _records(
    session: AsyncSession, user_id: UUID, parties: list[Party]
) -> dict[Party, tuple[str, bool]]:
    """Each party's name and whether its record is archived."""
    found: dict[Party, tuple[str, bool]] = {}
    columns: tuple[tuple[PartyKind, type[Organization | Contact | Deal], Any], ...] = (
        ("organization", Organization, Organization.name),
        ("contact", Contact, Contact.name),
        ("deal", Deal, Deal.title),
    )
    for kind, model, name in columns:
        ids = [i for k, i in parties if k == kind]
        if not ids:
            continue
        rows = await session.execute(
            select(model.id, name, model.archived_at).where(
                model.user_id == user_id, model.id.in_(ids)
            )
        )
        for record_id, label, archived_at in rows.tuples():
            found[(kind, record_id)] = (label, archived_at is not None)
    return found


@router.get("/", response_model=Page[RetentionEntry])
async def list_entries(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[RetentionEntry]:
    """What is due for deletion, oldest last contact first."""
    marks = await current_marks(session, user.id, now)

    def order(entry: tuple[RetentionMark, PartyStatus]) -> tuple[datetime, UUID]:
        return entry[1].last_contact, entry[0].id

    shown = sorted(marks, key=order)[skip : skip + limit]
    parties = [party_of(mark) for mark, _ in shown]
    records = await _records(session, user.id, parties)
    plans = await plan_erasure(session, user.id, parties)
    items = []
    for mark, status in shown:
        party = party_of(mark)
        # Erased by the worker since the marks were read.
        if party not in records:
            continue
        plan = plans[party]
        name, archived = records[party]
        items.append(
            RetentionEntry(
                id=mark.id,
                kind=party[0],
                record_id=party[1],
                name=name,
                archived=archived,
                last_contact_on=status.last_contact_on,
                marked_at=mark.marked_at,
                approved_at=mark.approved_at,
                error=mark.error,
                counts=RetentionCounts(
                    contacts=len(plan.contacts),
                    interactions=len(plan.interactions),
                    letters=len(plan.letters),
                    documents=len(plan.documents),
                    tasks=len(plan.tasks),
                    captures=len(plan.captures),
                    lead_candidates=len(plan.lead_candidates),
                    deals=len(plan.deals),
                ),
                paperless_copies=plan.paperless_copies,
            )
        )
    return Page[RetentionEntry](items=items, total=len(marks), skip=skip, limit=limit)


@router.get("/count", response_model=RetentionPending)
async def count_pending(
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> RetentionPending:
    return RetentionPending(pending=await pending_count(session, user.id, now))


async def _get_owned(session: AsyncSession, mark_id: UUID, user: User) -> RetentionMark:
    # Locked: the erase job takes the same lock, so neither acts on a mark the
    # other is changing.
    mark = await session.scalar(
        select(RetentionMark).where(RetentionMark.id == mark_id).with_for_update()
    )
    if mark is None or mark.user_id != user.id:
        raise HTTPException(status_code=404, detail="Entry not found")
    return mark


async def _queue(
    session: AsyncSession, user: User, marks: list[RetentionMark], now: datetime
) -> None:
    """Approve `marks`, commit, then queue the erase job (app/jobs/__init__.py:
    a job is visible to the worker at once)."""
    for mark in marks:
        mark.approved_at = now
        mark.error = None
    await session.commit()
    try:
        await defer_erase(user.id)
    except ProcrastinateException as exc:
        logger.error("Erase job for user %s not queued: %s", user.id, type(exc).__name__)
        for mark in marks:
            mark.approved_at = None
        await session.commit()
        raise HTTPException(
            status_code=503, detail="Could not queue the deletion. Nothing was approved; try again."
        ) from exc


@router.post("/approve-all", response_model=RetentionApproved, status_code=202)
async def approve_all(
    body: RetentionApproveAll,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> RetentionApproved:
    """Approve every waiting entry, if there are as many as the operator saw."""
    pending = [m for m, _ in await current_marks(session, user.id, now) if is_pending(m)]
    if len(pending) != body.expected:
        raise HTTPException(status_code=409, detail="The list has changed, check it again")
    if pending:
        await _queue(session, user, pending, now)
    return RetentionApproved(approved=len(pending))


@router.post("/{mark_id}/approve", status_code=202)
async def approve(
    mark_id: UUID,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Approve one entry's deletion. Safe to repeat; also the retry of a failed one."""
    mark = await _get_owned(session, mark_id, user)
    party = party_of(mark)
    status = (await evaluate(session, user.id, now, [party])).get(party)
    if status is None or not status.due:
        raise HTTPException(status_code=409, detail="No longer due for deletion")
    await _queue(session, user, [mark], now)


@router.post("/{mark_id}/keep", status_code=204)
async def keep(
    mark_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Never list this one again: set the keep flag and drop the mark.

    Its own endpoint because PATCH refuses an archived record.
    """
    mark = await _get_owned(session, mark_id, user)
    kind, party_id = party_of(mark)
    if kind == "deal":
        raise HTTPException(
            status_code=409, detail="A deal without a contact or organization cannot be kept"
        )
    if mark.approved_at is not None:
        raise HTTPException(status_code=409, detail="The deletion is already approved")
    record: Organization | Contact | None = (
        await session.get(Organization, party_id)
        if kind == "organization"
        else await session.get(Contact, party_id)
    )
    assert record is not None and record.user_id == user.id, "a mark goes with its record"
    before = snapshot(record)
    record.retention_keep = True
    record_update(session, user, record, before)
    await session.delete(mark)
    await session.commit()
