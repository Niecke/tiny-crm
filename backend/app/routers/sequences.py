"""Outreach sequences (#548): templates in the settings, enrollments on deals."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sequences
from app.archive import require_live
from app.audit import check_version
from app.auth import current_active_user
from app.auth.users import User
from app.db import count_rows, get_session
from app.models.deal import Deal
from app.models.sequence import (
    SequenceEnrollment,
    SequenceEnrollmentStep,
    SequenceTemplate,
)
from app.models.task import Task
from app.schemas.page import Page
from app.schemas.sequence import (
    EnrollmentStatus,
    SequenceEnrollmentCreate,
    SequenceEnrollmentRead,
    SequenceEnrollmentStepRead,
    SequenceTemplateCreate,
    SequenceTemplateRead,
    SequenceTemplateUpdate,
)

router = APIRouter(prefix="/sequences", tags=["sequences"])


async def _get_enrollment(
    session: AsyncSession, enrollment_id: UUID, user: User
) -> SequenceEnrollment:
    enrollment = await session.get(SequenceEnrollment, enrollment_id)
    if enrollment is None or enrollment.user_id != user.id:
        raise HTTPException(status_code=404, detail="Sequence not found")
    return enrollment


# --- Templates -------------------------------------------------------------


@router.get("/templates", response_model=Page[SequenceTemplateRead])
async def list_templates(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[SequenceTemplateRead]:
    query = select(SequenceTemplate).where(SequenceTemplate.user_id == user.id)
    total = await count_rows(session, query)
    rows = await session.scalars(
        query.order_by(SequenceTemplate.name, SequenceTemplate.id).offset(skip).limit(limit)
    )
    return Page[SequenceTemplateRead](
        items=[SequenceTemplateRead.model_validate(t) for t in rows.all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.post("/templates", response_model=SequenceTemplateRead, status_code=201)
async def create_template(
    body: SequenceTemplateCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> SequenceTemplate:
    template = SequenceTemplate(
        user_id=user.id,
        name=body.name,
        steps=[step.model_dump() for step in body.steps],
        end_action=body.end_action,
        end_revisit_days=body.end_revisit_days,
    )
    session.add(template)
    await session.commit()
    await session.refresh(template)
    return template


@router.get("/templates/{template_id}", response_model=SequenceTemplateRead)
async def get_template(
    template_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> SequenceTemplate:
    return await sequences.get_owned_template(session, template_id, user)


@router.patch("/templates/{template_id}", response_model=SequenceTemplateRead)
async def update_template(
    template_id: UUID,
    body: SequenceTemplateUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> SequenceTemplate:
    template = await sequences.get_owned_template(session, template_id, user)
    check_version(template, body.version, "Sequence template")
    for field in ("name", "end_action", "end_revisit_days"):
        if field in body.model_fields_set:
            setattr(template, field, getattr(body, field))
    if body.steps is not None:
        # A new list: SQLAlchemy does not see changes made inside the old one.
        template.steps = [step.model_dump() for step in body.steps]
    await session.commit()
    await session.refresh(template)
    return template


@router.delete("/templates/{template_id}", status_code=204)
async def delete_template(
    template_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Delete the template. Sequences already running keep their own copy."""
    template = await sequences.get_owned_template(session, template_id, user)
    await session.delete(template)
    await session.commit()


# --- Enrollments -----------------------------------------------------------


async def read_enrollments(
    session: AsyncSession, enrollments: Sequence[SequenceEnrollment]
) -> list[SequenceEnrollmentRead]:
    """Enrollments with the deal's names and the current task's due date."""
    if not enrollments:
        return []
    deals = {
        deal.id: deal
        for deal in await session.scalars(
            select(Deal).where(Deal.id.in_({e.deal_id for e in enrollments}))
        )
    }
    task_ids = {s.task_id for e in enrollments for s in e.steps if s.status == "open" and s.task_id}
    tasks: dict[UUID, Task] = {
        task.id: task for task in await session.scalars(select(Task).where(Task.id.in_(task_ids)))
    }
    result: list[SequenceEnrollmentRead] = []
    for enrollment in enrollments:
        deal = deals[enrollment.deal_id]
        current = next((s for s in enrollment.steps if s.status == "open"), None)
        task = tasks.get(current.task_id) if current is not None and current.task_id else None
        result.append(
            SequenceEnrollmentRead(
                id=enrollment.id,
                deal_id=enrollment.deal_id,
                sequence_template_id=enrollment.sequence_template_id,
                template_name=enrollment.template_name,
                end_action=enrollment.end_action,
                end_revisit_days=enrollment.end_revisit_days,
                status=enrollment.status,
                end_reason=enrollment.end_reason,
                started_at=enrollment.started_at,
                ended_at=enrollment.ended_at,
                created_at=enrollment.created_at,
                updated_at=enrollment.updated_at,
                deal_title=deal.title,
                contact_name=deal.contact_name,
                organization_name=deal.organization_name,
                step_count=len(enrollment.steps),
                current_position=current.position if current is not None else None,
                current_task_id=task.id if task is not None else None,
                current_task_archived=task is not None and task.archived_at is not None,
                next_due=task.due_date if task is not None else None,
                steps=[SequenceEnrollmentStepRead.model_validate(s) for s in enrollment.steps],
            )
        )
    return result


@router.get("/enrollments", response_model=Page[SequenceEnrollmentRead])
async def list_enrollments(
    deal_id: UUID | None = None,
    status: EnrollmentStatus | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[SequenceEnrollmentRead]:
    """Running sequences by step, then by when the step is due.

    Those on archived deals are left out unless asked for by `deal_id`.
    """
    query = (
        select(SequenceEnrollment)
        .join(Deal, Deal.id == SequenceEnrollment.deal_id)
        .outerjoin(
            SequenceEnrollmentStep,
            (SequenceEnrollmentStep.enrollment_id == SequenceEnrollment.id)
            & (SequenceEnrollmentStep.status == "open"),
        )
        .outerjoin(Task, Task.id == SequenceEnrollmentStep.task_id)
        .where(SequenceEnrollment.user_id == user.id)
    )
    if deal_id is not None:
        query = query.where(SequenceEnrollment.deal_id == deal_id)
    else:
        query = query.where(Deal.archived_at.is_(None))
    if status is not None:
        query = query.where(SequenceEnrollment.status == status)
    total = await count_rows(session, query)
    order: tuple[Any, ...] = (
        SequenceEnrollmentStep.position.asc().nulls_last(),
        Task.due_date.asc().nulls_last(),
        SequenceEnrollment.started_at.desc(),
        SequenceEnrollment.id.asc(),
    )
    rows = await session.scalars(query.order_by(*order).offset(skip).limit(limit))
    return Page[SequenceEnrollmentRead](
        items=await read_enrollments(session, rows.all()),
        total=total,
        skip=skip,
        limit=limit,
    )


async def apply_create(
    session: AsyncSession,
    body: SequenceEnrollmentCreate,
    user: User,
    *,
    id: UUID | None = None,
) -> SequenceEnrollment:
    """Validate and start a sequence without committing.

    Split from the route so that approving an agent proposal runs exactly this,
    in the same transaction that marks the proposal approved.
    """
    template = await sequences.get_owned_template(session, body.sequence_template_id, user)
    deal = await session.get(Deal, body.deal_id)
    if deal is None or deal.user_id != user.id:
        raise HTTPException(status_code=404, detail="Deal not found")
    require_live(deal, "Deal")
    return await sequences.enroll(
        session, user, deal, template, started_at=datetime.now(UTC), id=id
    )


@router.post("/enrollments", response_model=SequenceEnrollmentRead, status_code=201)
async def create_enrollment(
    body: SequenceEnrollmentCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> SequenceEnrollmentRead:
    enrollment = await apply_create(session, body, user)
    await session.commit()
    await session.refresh(enrollment)
    return (await read_enrollments(session, [enrollment]))[0]


@router.post("/enrollments/{enrollment_id}/skip", response_model=SequenceEnrollmentRead)
async def skip_step(
    enrollment_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> SequenceEnrollmentRead:
    """Complete the current step without doing it and open the next."""
    await _get_enrollment(session, enrollment_id, user)
    progress = await sequences.skip(session, user, enrollment_id)
    await session.commit()
    await session.refresh(progress.enrollment)
    return (await read_enrollments(session, [progress.enrollment]))[0]


@router.post("/enrollments/{enrollment_id}/stop", response_model=SequenceEnrollmentRead)
async def stop_sequence(
    enrollment_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> SequenceEnrollmentRead:
    """End the sequence by hand. The open task is put away; the deal stays as it is."""
    await _get_enrollment(session, enrollment_id, user)
    enrollment = await sequences.stop(session, user, enrollment_id)
    await session.commit()
    await session.refresh(enrollment)
    return (await read_enrollments(session, [enrollment]))[0]
