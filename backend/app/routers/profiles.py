from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import archived_is, live, require_archived, require_live, set_archived
from app.audit import check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.db import contains, count_rows, get_session, reserved_id
from app.links import load_scoped
from app.models.contact import Contact
from app.models.organization import Organization
from app.models.profile import Profile
from app.models.task import Task
from app.schemas.page import Page
from app.schemas.profile import (
    ProfileCreate,
    ProfileRead,
    ProfileSort,
    ProfileStatus,
    ProfileType,
    ProfileUpdate,
)

router = APIRouter(prefix="/profiles", tags=["profiles"])

# The tag every review task carries, so the task list can be filtered to them.
REVIEW_TAG = "profile-review"

# A review is a morning job: the task falls due at the start of the working day
# rather than at midnight UTC, which is the evening before in Vienna's winter.
REVIEW_TIME = time(9, 0, tzinfo=UTC)


def review_title(name: str) -> str:
    return f"Review profile: {name}"


async def _get_owned(session: AsyncSession, profile_id: UUID, user: User) -> Profile:
    profile = await session.get(Profile, profile_id)
    if profile is None or profile.user_id != user.id:
        raise HTTPException(status_code=404, detail="Profile not found")
    return profile


async def _check_links(session: AsyncSession, values: dict[str, Any], user: User) -> None:
    """Refuse an organization or contact that is missing or someone else's.

    The FKs alone would accept any existing id, filing a listing under another
    tenant's agency and leaking its name back on every read. `values` is what
    the caller sent, so a PATCH that leaves a link alone does not re-check it.
    """
    if values.get("organization_id") is not None:
        await load_scoped(session, Organization, [values["organization_id"]], user.id)
    if values.get("contact_id") is not None:
        await load_scoped(session, Contact, [values["contact_id"]], user.id)


async def _open_review_task(session: AsyncSession, profile: Profile) -> Task | None:
    """The review task still waiting to be done, if there is one.

    One at a time: completing it spawns the next, which keeps the link.
    """
    result = await session.execute(
        select(Task)
        .where(
            Task.profile_id == profile.id,
            Task.user_id == profile.user_id,
            Task.done.is_(False),
            live(Task),
        )
        .order_by(Task.due_date.asc().nulls_last(), Task.id.asc())
        .limit(1)
    )
    return result.scalars().first()


@router.get("/", response_model=Page[ProfileRead])
async def list_profiles(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = Query(default=None),
    type: ProfileType | None = Query(default=None),
    status: ProfileStatus | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    contact_id: UUID | None = Query(default=None),
    sort: ProfileSort = Query(default="last_reviewed"),
    archived: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[ProfileRead]:
    q = select(Profile).where(Profile.user_id == user.id, archived_is(Profile, archived))
    if search:
        q = q.where(contains(Profile.name, search))
    if type is not None:
        q = q.where(Profile.type == type)
    if status is not None:
        q = q.where(Profile.status == status)
    if organization_id is not None:
        q = q.where(Profile.organization_id == organization_id)
    if contact_id is not None:
        q = q.where(Profile.contact_id == contact_id)

    total = await count_rows(session, q)
    # Never-reviewed rows count as the oldest of all, so they lead the
    # ascending order and trail the descending one. Name and id break ties so
    # paging stays stable.
    order = (
        Profile.last_reviewed_on.asc().nulls_first()
        if sort == "last_reviewed"
        else Profile.last_reviewed_on.desc().nulls_last()
    )
    result = await session.execute(
        q.order_by(order, Profile.name.asc(), Profile.id.asc()).offset(skip).limit(limit)
    )
    return Page[ProfileRead](
        items=[ProfileRead.model_validate(p) for p in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get("/{profile_id}", response_model=ProfileRead)
async def get_profile(
    profile_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Profile:
    return await _get_owned(session, profile_id, user)


async def apply_create(
    session: AsyncSession, body: ProfileCreate, user: User, *, id: UUID | None = None
) -> Profile:
    """Add a profile and its review series, without committing.

    Split from the route so that approving an agent proposal (#321) runs exactly
    this, in the same transaction that marks the proposal approved.
    """
    data = body.model_dump()
    await _check_links(session, data, user)

    profile = Profile(**data, user_id=user.id, **reserved_id(id))
    session.add(profile)
    await session.flush()
    # created_at is set by the database, and review_due_on counts from it.
    await session.refresh(profile)

    session.add(
        Task(
            user_id=user.id,
            title=review_title(profile.name),
            due_date=datetime.combine(profile.review_due_on, REVIEW_TIME),
            tags=[REVIEW_TAG],
            recurrence_rule=profile.recurrence_rule,
            recurrence_interval=profile.recurrence_interval,
            profile_id=profile.id,
            contact_id=profile.contact_id,
        )
    )
    await session.flush()
    return profile


async def apply_update(
    session: AsyncSession, profile_id: UUID, body: ProfileUpdate, user: User
) -> Profile:
    """Change a profile without committing; see `apply_create`."""
    profile = await _get_owned(session, profile_id, user)
    require_live(profile, "Profile")

    updates = body.model_dump(exclude_unset=True)
    check_version(profile, updates.pop("version", None), "Profile")
    await _check_links(session, updates, user)

    before = snapshot(profile)
    for field, value in updates.items():
        setattr(profile, field, value)
    record_update(session, user, profile, before)

    # Keep the open review task in step with what it reviews: the title names
    # the profile, and the series repeats on the profile's cadence. The due
    # date stays; the next completion re-anchors it.
    if any(f in updates for f in ("name", "recurrence_rule", "recurrence_interval")):
        task = await _open_review_task(session, profile)
        if task is not None:
            task_before = snapshot(task)
            task.title = review_title(profile.name)
            task.recurrence_rule = profile.recurrence_rule
            task.recurrence_interval = profile.recurrence_interval
            record_update(session, user, task, task_before)

    await session.flush()
    return profile


@router.post("/", response_model=ProfileRead, status_code=201)
async def create_profile(
    body: ProfileCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Profile:
    """File a profile, and start its review series in the same commit.

    The review is an ordinary recurring task, so it shows up wherever tasks do
    — the list, the briefing, the nav's due count — with no second schedule to
    keep in sync. Completing it stamps `last_reviewed_on` (see tasks.py).
    """
    profile = await apply_create(session, body, user)
    await session.commit()
    await session.refresh(profile)
    return profile


@router.patch("/{profile_id}", response_model=ProfileRead)
async def update_profile(
    profile_id: UUID,
    body: ProfileUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Profile:
    profile = await apply_update(session, profile_id, body, user)
    await session.commit()
    await session.refresh(profile)
    return profile


@router.post("/{profile_id}/archive", response_model=ProfileRead)
async def archive_profile(
    profile_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Profile:
    """Put the profile away. Its open review task is left as it is: nothing
    cascades (app/archive.py), and completing it no longer touches the profile."""
    profile = await _get_owned(session, profile_id, user)
    await set_archived(session, profile, True, user)
    return profile


@router.post("/{profile_id}/restore", response_model=ProfileRead)
async def restore_profile(
    profile_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Profile:
    profile = await _get_owned(session, profile_id, user)
    await set_archived(session, profile, False, user)
    return profile


@router.delete("/{profile_id}", status_code=204)
async def delete_profile(
    profile_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase a profile for good. Only once it has been archived.

    Its review tasks stay, unlinked (SET NULL): they record that the reviews
    happened.
    """
    profile = await _get_owned(session, profile_id, user)
    require_archived(profile, "Profile")
    await erase_history(session, profile)
    await session.delete(profile)
    await session.commit()
