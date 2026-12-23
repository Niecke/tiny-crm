"""The keep-in-touch list and its three actions (#551).

Who is due is decided in app/keep_in_touch.py. "Logged contact" has no
endpoint: logging an interaction with the contact is what takes them off the
list. Snooze, stop and the bulk interval each write a history entry per changed
contact, like a merge does.
"""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live, require_live
from app.audit import record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.briefing import DayWindow
from app.config import settings
from app.db import count_rows, get_session
from app.keep_in_touch import DueContact, due_contacts, load_due, snoozed_until
from app.models.contact import Contact
from app.routers.briefing import current_time
from app.schemas.contact import ContactRead
from app.schemas.keep_in_touch import (
    KeepInTouchBulk,
    KeepInTouchBulkResult,
    KeepInTouchDeal,
    KeepInTouchInteraction,
    KeepInTouchLostDeal,
    KeepInTouchProject,
    KeepInTouchRead,
    KeepInTouchSnooze,
)
from app.schemas.page import Page
from app.tag_filter import has_tags

router = APIRouter(prefix="/keep-in-touch", tags=["keep-in-touch"])


def _window(now: datetime) -> DayWindow:
    return DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))


def to_read(due: DueContact) -> KeepInTouchRead:
    lost = due.lost_deal
    interaction = due.last_interaction
    return KeepInTouchRead(
        contact=ContactRead.model_validate(due.contact),
        reasons=due.reasons,
        last_contact_at=due.last_contact_at,
        days_quiet=due.days_quiet,
        last_interaction=(
            KeepInTouchInteraction.model_validate(interaction, from_attributes=True)
            if interaction is not None
            else None
        ),
        open_deals=[
            KeepInTouchDeal.model_validate(d, from_attributes=True) for d in due.open_deals
        ],
        lost_deal=(
            KeepInTouchLostDeal(
                id=lost.id,
                title=lost.title,
                lost_category=lost.lost_category,
                revisit_at=lost.revisit_at,
            )
            if lost is not None and lost.revisit_at is not None
            else None
        ),
        project=(
            KeepInTouchProject(
                id=due.project.id,
                name=due.project.name,
                end_date=due.project.end_date,
            )
            if due.project is not None and due.project.end_date is not None
            else None
        ),
    )


async def _owned_live(session: AsyncSession, contact_id: UUID, user: User) -> Contact:
    contact = await session.get(Contact, contact_id)
    if contact is None or contact.user_id != user.id:
        raise HTTPException(status_code=404, detail="Contact not found")
    require_live(contact, "Contact")
    return contact


@router.get("/", response_model=Page[KeepInTouchRead])
async def list_due(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[KeepInTouchRead]:
    """Contacts due to hear from me, longest without contact first."""
    window = _window(now)
    total = await count_rows(session, due_contacts(user.id, window))
    due = await load_due(session, user.id, window, skip=skip, limit=limit)
    return Page[KeepInTouchRead](
        items=[to_read(d) for d in due], total=total, skip=skip, limit=limit
    )


@router.post("/bulk", response_model=KeepInTouchBulkResult)
async def set_interval_by_tag(
    body: KeepInTouchBulk,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> KeepInTouchBulkResult:
    """Set (or switch off) the interval on every live contact with all the tags."""
    tagged = has_tags(Contact.tags, body.tags)
    assert tagged is not None  # the schema refuses a body with no tag
    contacts = await session.scalars(
        select(Contact).where(Contact.user_id == user.id, live(Contact), tagged)
    )
    updated = 0
    for contact in contacts:
        if contact.keep_in_touch_days == body.keep_in_touch_days:
            continue
        before = snapshot(contact)
        contact.keep_in_touch_days = body.keep_in_touch_days
        record_update(session, user, contact, before)
        updated += 1
    await session.commit()
    return KeepInTouchBulkResult(updated=updated)


@router.post("/{contact_id}/snooze", response_model=ContactRead)
async def snooze(
    contact_id: UUID,
    body: KeepInTouchSnooze | None = None,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    """Hide the contact from the list for 30 days (or `days`)."""
    contact = await _owned_live(session, contact_id, user)
    before = snapshot(contact)
    contact.keep_in_touch_snoozed_until = snoozed_until(
        _window(now), (body or KeepInTouchSnooze()).days
    )
    record_update(session, user, contact, before)
    await session.commit()
    await session.refresh(contact)
    return contact


@router.post("/{contact_id}/stop", response_model=ContactRead)
async def stop(
    contact_id: UUID,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    """Switch the interval off and set the current reactivation reasons aside.

    Only a lost deal or project that ends *after* today brings the contact back.
    """
    contact = await _owned_live(session, contact_id, user)
    before = snapshot(contact)
    contact.keep_in_touch_days = None
    contact.keep_in_touch_snoozed_until = None
    contact.keep_in_touch_stopped_on = _window(now).today
    record_update(session, user, contact, before)
    await session.commit()
    await session.refresh(contact)
    return contact
