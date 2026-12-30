from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import archived_is, require_archived, require_live, set_archived
from app.audit import check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.briefing import DayWindow
from app.config import settings
from app.db import contains, count_rows, get_session, reserved_id
from app.links import load_scoped
from app.models.attention import QUIET_DAYS, quiet_project, window_start
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.document import Document
from app.models.project import Project
from app.models.task import Task
from app.routers.briefing import current_time
from app.schemas.page import Page
from app.schemas.project import ProjectCreate, ProjectRead, ProjectUpdate

router = APIRouter(prefix="/projects", tags=["projects"])


async def _get_owned(session: AsyncSession, project_id: UUID, user: User) -> Project:
    project = await session.get(Project, project_id)
    if project is None or project.user_id != user.id:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


async def _check_deal(session: AsyncSession, deal_id: UUID | None, user: User) -> None:
    """Refuse a deal that is missing or someone else's.

    The FK alone would accept any existing id, filing a project under another
    tenant's deal. Same check deals.py runs on contact_id and organization_id.
    """
    if deal_id is None:
        return
    deal = await session.get(Deal, deal_id)
    if deal is None or deal.user_id != user.id:
        raise HTTPException(status_code=404, detail="Deal not found")


def _to_read(p: Project) -> ProjectRead:
    return ProjectRead(
        id=p.id,
        name=p.name,
        description=p.description,
        start_date=p.start_date,
        end_date=p.end_date,
        deal_id=p.deal_id,
        contact_ids=[c.id for c in p.contacts],
        task_ids=[t.id for t in p.tasks],
        document_ids=[d.id for d in p.documents],
        archived_at=p.archived_at,
        version=p.version,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


# Shared with the document and interaction routers, which now resolve link
# lists the same way — see app/links.py.
_load_scoped = load_scoped


@router.get("/", response_model=Page[ProjectRead])
async def list_projects(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = None,
    archived: bool = False,
    deal_id: UUID | None = Query(default=None),
    # Running, with no interaction or task activity in 30 days (#271).
    quiet: bool = Query(default=False),
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[ProjectRead]:
    query = select(Project).where(Project.user_id == user.id, archived_is(Project, archived))
    if search:
        query = query.where(contains(Project.name, search))
    if deal_id is not None:
        query = query.where(Project.deal_id == deal_id)
    if quiet:
        day = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))
        query = query.where(quiet_project(day.today, window_start(day, QUIET_DAYS), now))
    total = await count_rows(session, query)
    result = await session.execute(
        query.order_by(Project.start_date.desc(), Project.id.asc()).offset(skip).limit(limit)
    )
    return Page[ProjectRead](
        items=[_to_read(p) for p in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get("/{project_id}", response_model=ProjectRead)
async def get_project(
    project_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ProjectRead:
    return _to_read(await _get_owned(session, project_id, user))


async def apply_create(
    session: AsyncSession, body: ProjectCreate, user: User, *, id: UUID | None = None
) -> Project:
    """Validate and add a project without committing.

    Split from the route so that approving an agent proposal (#321) runs exactly
    this, in the same transaction that marks the proposal approved.
    """
    await _check_deal(session, body.deal_id, user)
    data = body.model_dump(exclude={"contact_ids", "task_ids", "document_ids"})
    project = Project(**data, user_id=user.id, **reserved_id(id))
    project.contacts = await _load_scoped(session, Contact, body.contact_ids, user.id)
    project.tasks = await _load_scoped(session, Task, body.task_ids, user.id)
    project.documents = await _load_scoped(session, Document, body.document_ids, user.id)
    session.add(project)
    await session.flush()
    return project


@router.post("/", response_model=ProjectRead, status_code=201)
async def create_project(
    body: ProjectCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ProjectRead:
    project = await apply_create(session, body, user)
    await session.commit()
    await session.refresh(project)
    return _to_read(project)


async def apply_update(
    session: AsyncSession, project_id: UUID, body: ProjectUpdate, user: User
) -> Project:
    """Change a project without committing; see `apply_create`."""
    project = await _get_owned(session, project_id, user)
    require_live(project, "Project")
    updates = body.model_dump(exclude_unset=True)
    check_version(project, updates.pop("version", None), "Project")
    if "deal_id" in updates:
        await _check_deal(session, updates["deal_id"], user)
    before = snapshot(project)
    for field, value in updates.items():
        if field == "contact_ids":
            project.contacts = await _load_scoped(session, Contact, value, user.id)
        elif field == "task_ids":
            project.tasks = await _load_scoped(session, Task, value, user.id)
        elif field == "document_ids":
            project.documents = await _load_scoped(session, Document, value, user.id)
        else:
            setattr(project, field, value)
    record_update(session, user, project, before)
    await session.flush()
    return project


@router.patch("/{project_id}", response_model=ProjectRead)
async def update_project(
    project_id: UUID,
    body: ProjectUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ProjectRead:
    project = await apply_update(session, project_id, body, user)
    await session.commit()
    await session.refresh(project)
    return _to_read(project)


@router.post("/{project_id}/archive", response_model=ProjectRead)
async def archive_project(
    project_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ProjectRead:
    """Put the project away. Its contacts, tasks and documents stay filed under it."""
    project = await _get_owned(session, project_id, user)
    await set_archived(session, project, True, user)
    return _to_read(project)


@router.post("/{project_id}/restore", response_model=ProjectRead)
async def restore_project(
    project_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ProjectRead:
    """Bring an archived project back, with everything still filed under it."""
    project = await _get_owned(session, project_id, user)
    await set_archived(session, project, False, user)
    return _to_read(project)


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase the project for good. Only once it has been archived."""
    project = await _get_owned(session, project_id, user)
    require_archived(project, "Project")
    await erase_history(session, project)
    await session.delete(project)
    await session.commit()
