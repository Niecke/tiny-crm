from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import insert, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sequences
from app.archive import archived_is, live, require_archived, require_live, set_archived
from app.audit import check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.db import contains, count_rows, get_session, reserved_id
from app.links import load_scoped
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.interaction import Interaction
from app.models.profile import Profile
from app.models.project import Project, project_tasks
from app.models.task import Task
from app.organization_scope import deals_of, logged_on, people_of
from app.recurrence import RECURRENCE_RULES, RecurrenceRule, next_due_date
from app.schemas.page import Page
from app.schemas.task import (
    TaskCompletionRead,
    TaskCreate,
    TaskRead,
    TaskSequenceRead,
    TaskSort,
    TaskUpdate,
    validate_recurrence,
)
from app.tag_filter import has_tags

router = APIRouter(prefix="/tasks", tags=["tasks"])

# The three things a task can be about. All user-scoped, which is the only
# property this module needs from them.
LinkTarget = Contact | Deal | Interaction

# Where each link's id is checked. The label is what the 404 says, so it names
# the field the caller sent.
LINK_TARGETS: tuple[tuple[str, type[LinkTarget], str], ...] = (
    ("contact_id", Contact, "Contact"),
    ("deal_id", Deal, "Deal"),
    ("interaction_id", Interaction, "Interaction"),
)


async def _get_owned(session: AsyncSession, task_id: UUID, user: User) -> Task:
    task = await session.get(Task, task_id)
    if task is None or task.user_id != user.id:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


async def _check_links(session: AsyncSession, values: dict[str, Any], user: User) -> None:
    """Refuse a link to a record that is missing or belongs to someone else.

    The FKs alone would accept any existing id, attaching a task to another
    tenant's contact — and leaking that contact's name back on every read, since
    reads carry the linked record's name. Same check contacts.py runs on
    organization_id, for the same reason.

    `values` is whatever the caller actually sent, so a PATCH that never
    mentions a link does not re-validate it.
    """
    for field, model, label in LINK_TARGETS:
        target_id = values.get(field)
        if target_id is None:
            continue
        # cast because mypy joins the three model types back to their common
        # Base, which has no user_id. The lookup is keyed by `model` itself, so
        # the row really is one of LinkTarget.
        target = cast(LinkTarget | None, await session.get(model, target_id))
        if target is None or target.user_id != user.id:
            raise HTTPException(status_code=404, detail=f"{label} not found")


async def _spawn_next_occurrence(session: AsyncSession, task: Task) -> Task | None:
    """Create the instance that follows `task` being completed, if there is one.

    The completed row is left alone — history is the point. Returns None when
    the task does not recur, when the series has passed `recurrence_until`, or
    when this row already has a successor (ticking a task done, undone and done
    again must not fork the series).
    """
    if task.due_date is None or task.recurrence_rule not in RECURRENCE_RULES:
        return None

    already_spawned = await session.scalar(
        select(Task.id).where(Task.recurrence_parent_id == task.id).limit(1)
    )
    if already_spawned is not None:
        return None

    due_date = next_due_date(
        task.due_date,
        cast(RecurrenceRule, task.recurrence_rule),
        task.recurrence_interval,
        completed_at=datetime.now(UTC),
        until=task.recurrence_until,
    )
    if due_date is None:
        return None

    successor = Task(
        user_id=task.user_id,
        title=task.title,
        description=task.description,
        due_date=due_date,
        priority=task.priority,
        tags=list(task.tags),
        done=False,
        recurrence_rule=task.recurrence_rule,
        recurrence_interval=task.recurrence_interval,
        recurrence_until=task.recurrence_until,
        recurrence_parent_id=task.id,
        # A repeating task keeps being about the same thing: "check in with
        # Maria monthly" must stay attached to Maria, or the series quietly
        # detaches itself on the first completion.
        contact_id=task.contact_id,
        deal_id=task.deal_id,
        interaction_id=task.interaction_id,
        # A profile's review series stays a review series (#110).
        profile_id=task.profile_id,
    )
    session.add(successor)
    # The link rows below reference the new id, so the row has to exist first.
    await session.flush()

    project_ids = (
        (
            await session.execute(
                select(project_tasks.c.project_id).where(project_tasks.c.task_id == task.id)
            )
        )
        .scalars()
        .all()
    )
    if project_ids:
        # A recurring task that belongs to a project keeps belonging to it.
        await session.execute(
            insert(project_tasks),
            [{"project_id": p, "task_id": successor.id} for p in project_ids],
        )
    return successor


async def _withdraw_next_occurrence(
    session: AsyncSession, task: Task, project_ids: list[str]
) -> None:
    """Take back the instance that completing `task` spawned, now it is open again.

    Otherwise a mis-tap leaves the series with two open tasks. Only a successor
    nobody has touched goes: one that was edited, completed or archived stays,
    and `_spawn_next_occurrence` then creates no second one. So does one filed
    under other projects than `project_ids`, the ones `task` handed it: filing
    from the project's side leaves the task's `version` alone.
    """
    successors = await session.scalars(
        select(Task)
        .where(Task.recurrence_parent_id == task.id, Task.user_id == task.user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for successor in successors.all():
        if (
            successor.version == 1
            and not successor.done
            and successor.archived_at is None
            and sorted(str(p.id) for p in successor.projects) == project_ids
        ):
            await erase_history(session, successor)
            await session.delete(successor)


@router.get("/", response_model=Page[TaskRead])
async def list_tasks(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = None,
    include_done: bool = False,
    # "What do I owe this person?" — the question tasks-on-projects could not
    # answer, and what the contact and deal detail screens are built on.
    contact_id: UUID | None = Query(default=None),
    deal_id: UUID | None = Query(default=None),
    interaction_id: UUID | None = Query(default=None),
    # Everything about an organization (#691): tasks about its contacts, about
    # its deals (those without an organization of their own count with their
    # contact's), or about an interaction logged on it. A task has no
    # organization of its own, so there is no narrower meaning and no
    # include_contacts here.
    organization_id: UUID | None = Query(default=None),
    # The review series of one profile (#110), for its detail page.
    profile_id: UUID | None = Query(default=None),
    # Due before this moment — the nav's "due" count. The client sends the
    # start of tomorrow in its own time zone, which the server does not know,
    # so tasks due today count as well as overdue ones.
    # Aware only: comparing a naive bound with an aware one would be a 500.
    due_before: AwareDatetime | None = Query(default=None),
    # Due at or after this moment: with due_before, a window ("due next week").
    due_after: AwareDatetime | None = Query(default=None),
    # Every given tag, exactly as GET /tags returns it: see app/tag_filter.py.
    tag: list[str] | None = Query(default=None),
    sort: TaskSort | None = Query(default=None),
    archived: bool = False,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[TaskRead]:
    if due_after is not None and due_before is not None and due_after > due_before:
        raise HTTPException(status_code=422, detail="due_after must not be after due_before.")
    query = select(Task).where(Task.user_id == user.id, archived_is(Task, archived))
    if not include_done:
        query = query.where(Task.done.is_(False))
    if search:
        # What the picker row shows: the contact's name as well as the title.
        query = query.outerjoin(Contact, Task.contact_id == Contact.id).where(
            or_(contains(Task.title, search), contains(Contact.name, search))
        )
    if contact_id is not None:
        query = query.where(Task.contact_id == contact_id)
    if deal_id is not None:
        query = query.where(Task.deal_id == deal_id)
    if interaction_id is not None:
        query = query.where(Task.interaction_id == interaction_id)
    if organization_id is not None:
        query = query.where(
            or_(
                Task.contact_id.in_(people_of(organization_id, user.id)),
                # Live deals and interactions only: an archived one is not on the
                # organization's tabs, so it brings no tasks with it.
                Task.deal_id.in_(deals_of(organization_id, user.id).where(live(Deal))),
                Task.interaction_id.in_(
                    select(Interaction.id).where(
                        Interaction.id.in_(logged_on(organization_id)), live(Interaction)
                    )
                ),
            )
        )
    if profile_id is not None:
        query = query.where(Task.profile_id == profile_id)
    if due_before is not None:
        query = query.where(Task.due_date < due_before)
    if due_after is not None:
        query = query.where(Task.due_date >= due_after)
    if (tagged := has_tags(Task.tags, tag)) is not None:
        query = query.where(tagged)
    total = await count_rows(session, query)
    # NULLS LAST so tasks without a due date sink to the bottom; client renders
    # overdue (due_date < now) red, and ascending order naturally floats them up.
    order: tuple[Any, ...]
    if sort == "priority":
        # Most important first; among equals, the one due soonest.
        order = (Task.priority.desc(), Task.due_date.asc().nulls_last(), Task.id.asc())
    else:
        order = (Task.due_date.asc().nulls_last(), Task.created.asc(), Task.id.asc())
    result = await session.execute(query.order_by(*order).offset(skip).limit(limit))
    return Page[TaskRead](
        items=[TaskRead.model_validate(t) for t in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get("/{task_id}", response_model=TaskRead)
async def get_task(
    task_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Task:
    return await _get_owned(session, task_id, user)


async def apply_create(
    session: AsyncSession, body: TaskCreate, user: User, *, id: UUID | None = None
) -> Task:
    """Validate and add a task without committing.

    Split from the route so that approving an agent proposal (#321) runs exactly
    this, in the same transaction that marks the proposal approved.
    """
    await _check_links(session, body.model_dump(), user)
    data = body.model_dump(exclude={"project_ids"})
    task = Task(**data, user_id=user.id, **reserved_id(id))
    task.projects = await load_scoped(session, Project, body.project_ids, user.id)
    # Entered as already done: it was completed as far as anyone can say now.
    if task.done:
        task.completed_at = datetime.now(UTC)
    session.add(task)
    await session.flush()
    return task


@router.post("/", response_model=TaskRead, status_code=201)
async def create_task(
    body: TaskCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Task:
    task = await apply_create(session, body, user)
    await session.commit()
    await session.refresh(task)
    return task


async def apply_update(
    session: AsyncSession, task_id: UUID, body: TaskUpdate, user: User
) -> tuple[Task, Task | None, sequences.Progress | None]:
    """Validate and apply a task change without committing.

    Returns the task, the next occurrence it spawned if completing it did, and
    how a sequence moved on if the task was one of its steps (#548).
    """
    task = await _get_owned(session, task_id, user)
    # Which also keeps an archived task from being completed, and so from
    # spawning the next one of a series nobody is looking at.
    require_live(task, "Task")

    updates = body.model_dump(exclude_unset=True)
    check_version(task, updates.pop("version", None), "Task")
    # Only links the caller actually sent are checked; clearing one to null is
    # always allowed, and one already on the row is not re-validated.
    await _check_links(session, updates, user)
    # The recurrence fields have to hold together across the merge, not just
    # within the patch: clearing the due date of a repeating task, or adding a
    # rule to a task that has none, both leave nothing to repeat from.
    try:
        validate_recurrence(
            recurrence_rule=updates.get("recurrence_rule", task.recurrence_rule),
            recurrence_until=updates.get("recurrence_until", task.recurrence_until),
            due_date=updates.get("due_date", task.due_date),
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    was_done = task.done
    before = snapshot(task)
    if "project_ids" in updates:
        ids = updates.pop("project_ids") or []
        task.projects = await load_scoped(session, Project, ids, user.id)
    for field, value in updates.items():
        setattr(task, field, value)
    # Only on the change itself: a form sends `done` with every save, and
    # renaming a finished task must not move the day it was finished.
    if task.done and not was_done:
        task.completed_at = datetime.now(UTC)
    elif was_done and not task.done:
        task.completed_at = None
    record_update(session, user, task, before)

    successor = None
    progress = None
    if task.done and not was_done:
        await _mark_profile_reviewed(session, task)
        successor = await _spawn_next_occurrence(session, task)
        progress = await sequences.complete_for_task(session, user, task)
    elif was_done and not task.done:
        await _withdraw_next_occurrence(session, task, before["project_ids"])
    return task, successor, progress


async def _mark_profile_reviewed(session: AsyncSession, task: Task) -> None:
    """Completing a review task is reviewing the profile (#110).

    Same transaction as the completion, so the two cannot disagree. An archived
    profile is read-only and is left alone; the task still completes.
    """
    if task.profile_id is None:
        return
    profile = await session.get(Profile, task.profile_id)
    if profile is None or profile.user_id != task.user_id or profile.archived_at is not None:
        return
    profile.last_reviewed_on = datetime.now(UTC).date()


@router.patch("/{task_id}", response_model=TaskCompletionRead)
async def update_task(
    task_id: UUID,
    body: TaskUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> TaskCompletionRead:
    task, successor, progress = await apply_update(session, task_id, body, user)
    await session.commit()
    await session.refresh(task)
    completed = TaskCompletionRead.model_validate(task)
    completed.is_sequence_step = await sequences.is_step_task(session, task)
    if progress is not None:
        next_task = progress.next_task
        if next_task is not None:
            await session.refresh(next_task)
        completed.sequence = TaskSequenceRead(
            template_name=progress.enrollment.template_name,
            status=progress.enrollment.status,
            next_task=TaskRead.model_validate(next_task) if next_task is not None else None,
            deal_lost=progress.deal_lost,
        )
    if successor is not None:
        await session.refresh(successor)
        completed.next_occurrence = TaskRead.model_validate(successor)
    return completed


@router.post("/{task_id}/archive", response_model=TaskRead)
async def archive_task(
    task_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Task:
    """Put the task away without calling it done.

    Done is a claim that the work happened, and completing a repeating task
    schedules the next one. Archiving says neither: the task leaves the list
    and the briefing, and a series stops where it is.
    """
    task = await _get_owned(session, task_id, user)
    await set_archived(session, task, True, user)
    return task


@router.post("/{task_id}/restore", response_model=TaskRead)
async def restore_task(
    task_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Task:
    """Bring an archived task back, as open or as done as it was."""
    task = await _get_owned(session, task_id, user)
    await set_archived(session, task, False, user)
    return task


@router.delete("/{task_id}", status_code=204)
async def delete_task(
    task_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase the task for good. Only once it has been archived."""
    task = await _get_owned(session, task_id, user)
    require_archived(task, "Task")
    await erase_history(session, task)
    await session.delete(task)
    await session.commit()
