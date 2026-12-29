from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import archived_is, require_archived, require_live, set_archived
from app.audit import check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.db import contains, count_rows, get_session
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.note import Note
from app.models.organization import Organization
from app.ratelimit import limit_per_user
from app.schemas.note import NoteCreate, NoteRead, NoteUpdate
from app.schemas.page import Page

router = APIRouter(prefix="/notes", tags=["notes"])

# The three things a note can be about, all user-scoped.
LinkTarget = Contact | Organization | Deal

LINK_TARGETS: tuple[tuple[str, type[LinkTarget], str], ...] = (
    ("contact_id", Contact, "Contact"),
    ("organization_id", Organization, "Organization"),
    ("deal_id", Deal, "Deal"),
)


async def _get_owned(session: AsyncSession, note_id: UUID, user: User) -> Note:
    note = await session.get(Note, note_id)
    if note is None or note.user_id != user.id:
        raise HTTPException(status_code=404, detail="Note not found")
    return note


async def _check_links(session: AsyncSession, values: dict[str, Any], user: User) -> None:
    """Refuse a link to a record that is missing or belongs to someone else.

    The FKs alone would accept any existing id and leak that record's name back
    on every read. `values` is what the caller sent, as in tasks.py.
    """
    for field, model, label in LINK_TARGETS:
        target_id = values.get(field)
        if target_id is None:
            continue
        target = cast(LinkTarget | None, await session.get(model, target_id))
        if target is None or target.user_id != user.id:
            raise HTTPException(status_code=404, detail=f"{label} not found")


@router.get("/", response_model=Page[NoteRead])
async def list_notes(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = None,
    contact_id: UUID | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    deal_id: UUID | None = Query(default=None),
    # "What have I not filed yet?": notes with none of the three links.
    unlinked: bool = False,
    archived: bool = False,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[NoteRead]:
    query = select(Note).where(Note.user_id == user.id, archived_is(Note, archived))
    if search:
        query = query.where(contains(Note.body, search))
    if contact_id is not None:
        query = query.where(Note.contact_id == contact_id)
    if organization_id is not None:
        query = query.where(Note.organization_id == organization_id)
    if deal_id is not None:
        query = query.where(Note.deal_id == deal_id)
    if unlinked:
        query = query.where(
            Note.contact_id.is_(None), Note.organization_id.is_(None), Note.deal_id.is_(None)
        )
    total = await count_rows(session, query)
    result = await session.execute(
        query.order_by(Note.created_at.desc(), Note.id.desc()).offset(skip).limit(limit)
    )
    return Page[NoteRead](
        items=[NoteRead.model_validate(n) for n in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get("/{note_id}", response_model=NoteRead)
async def get_note(
    note_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Note:
    return await _get_owned(session, note_id, user)


@router.post(
    "/",
    response_model=NoteRead,
    status_code=201,
    dependencies=[Depends(limit_per_user("notes", "rate_limit_notes"))],
)
async def create_note(
    body: NoteCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Note:
    values = body.model_dump()
    await _check_links(session, values, user)
    note = Note(**values, user_id=user.id)
    session.add(note)
    await session.commit()
    await session.refresh(note)
    return note


@router.patch("/{note_id}", response_model=NoteRead)
async def update_note(
    note_id: UUID,
    body: NoteUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Note:
    note = await _get_owned(session, note_id, user)
    require_live(note, "Note")
    updates = body.model_dump(exclude_unset=True)
    check_version(note, updates.pop("version", None), "Note")
    await _check_links(session, updates, user)
    before = snapshot(note)
    for field, value in updates.items():
        setattr(note, field, value)
    record_update(session, user, note, before)
    await session.commit()
    # The relationships too: a changed link must not answer with the old name.
    await session.refresh(note)
    return note


@router.post("/{note_id}/archive", response_model=NoteRead)
async def archive_note(
    note_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Note:
    note = await _get_owned(session, note_id, user)
    await set_archived(session, note, True, user)
    return note


@router.post("/{note_id}/restore", response_model=NoteRead)
async def restore_note(
    note_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Note:
    note = await _get_owned(session, note_id, user)
    await set_archived(session, note, False, user)
    return note


@router.delete("/{note_id}", status_code=204)
async def delete_note(
    note_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase the note for good. Only once it has been archived."""
    note = await _get_owned(session, note_id, user)
    require_archived(note, "Note")
    await erase_history(session, note)
    await session.delete(note)
    await session.commit()
