"""Outreach sequences (#548): starting one, moving it along, ending it.

A sequence is a template of steps that a deal runs through. Only the current
step has a task; completing or skipping it creates the next one. A reply, a
move past `lead`, or Stop ends the sequence. Nothing is ever sent from here:
every step is a task for a person.

No function in this module commits; the caller's transaction does. Routers
import this module, so it must not import them at module level — `apply_stage`
is imported inside the function that needs it.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import mark_archived
from app.audit import record_update, snapshot
from app.auth.users import User
from app.config import settings
from app.db import one_at_a_time, reserved_id
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.interaction import Interaction
from app.models.organization import Organization
from app.models.sequence import (
    SequenceEnrollment,
    SequenceEnrollmentStep,
    SequenceTemplate,
)
from app.models.task import Task
from app.recurrence import follow_up_due

# The sequence every account starts with. The migration that seeded existing
# accounts keeps its own literal copy (migrations must not import app code);
# tests/test_sequences.py checks the two are equal.
DEFAULT_TEMPLATE_NAME = "Letter + LinkedIn"
DEFAULT_END_ACTION = "lost"
DEFAULT_REVISIT_DAYS = 180
DEFAULT_STEPS: list[dict[str, Any]] = [
    {
        "offset_days": 0,
        "channel": "letter",
        "title": "Send letter to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 10,
        "channel": "linkedin_request",
        "title": "Send LinkedIn request to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 3,
        "channel": "linkedin_message",
        "title": "Send LinkedIn message to {contact}",
        "note": None,
        "only_if_previous_done": True,
    },
    {
        "offset_days": 15,
        "channel": "letter",
        "title": "Send second letter with new content to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 17,
        "channel": "linkedin_message",
        "title": "Send LinkedIn message to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 45,
        "channel": "other",
        "title": "Final touch with {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
]

# A sequence starts on a deal that is not yet in play, and only there.
STARTABLE_STAGES = ("draft", "lead")


def seed_default_template(session: AsyncSession, user_id: UUID) -> SequenceTemplate:
    """Add the default template for `user_id`, without committing."""
    template = SequenceTemplate(
        user_id=user_id,
        name=DEFAULT_TEMPLATE_NAME,
        steps=[dict(step) for step in DEFAULT_STEPS],
        end_action=DEFAULT_END_ACTION,
        end_revisit_days=DEFAULT_REVISIT_DAYS,
    )
    session.add(template)
    return template


def email_allowed(contact: Contact | None, organization: Organization | None) -> bool:
    """May this person be written to by email? The server copy of `channelState`
    in frontend-next/src/contacts.ts.

    Either party being do-not-contact means no. Otherwise the contact's basis
    decides, or the organization's when there is no contact; every basis but
    the default, postal or in person only, allows it.
    """
    if (contact is not None and contact.do_not_contact) or (
        organization is not None and organization.do_not_contact
    ):
        return False
    party = contact if contact is not None else organization
    if party is None:
        return False
    return party.first_contact_basis != "postal_or_in_person_only"


def _parties(deal: Deal) -> tuple[Contact | None, Organization | None]:
    """The deal's contact and organization, as the deal page shows them."""
    contact = deal.contact
    organization = deal.organization
    if organization is None and contact is not None:
        organization = contact.organization
    return contact, organization


def render_title(template: str, deal: Deal) -> str:
    """A step's task title for `deal`.

    Plain replacement, never `str.format` on text a user typed. A missing
    contact falls back to the organization, then to the deal's title.
    """
    contact, organization = _parties(deal)
    who = (
        contact.name
        if contact is not None
        else organization.name
        if organization is not None
        else deal.title
    )
    company = organization.name if organization is not None else deal.title
    return (
        template.replace("{contact}", who)
        .replace("{organization}", company)
        .replace("{deal}", deal.title)
    )


def _today() -> date:
    return datetime.now(ZoneInfo(settings.briefing_timezone)).date()


def _blocked_by_do_not_contact(deal: Deal) -> bool:
    contact, organization = deal.contact, deal.organization
    if organization is None and contact is not None:
        organization = contact.organization
    return (contact is not None and contact.do_not_contact) or (
        organization is not None and organization.do_not_contact
    )


async def _active_enrollment(
    session: AsyncSession, deal_id: UUID, *, lock: bool = False
) -> SequenceEnrollment | None:
    query = select(SequenceEnrollment).where(
        SequenceEnrollment.deal_id == deal_id, SequenceEnrollment.status == "active"
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    found: SequenceEnrollment | None = await session.scalar(query)
    return found


async def lock_enrollment(session: AsyncSession, enrollment_id: UUID) -> SequenceEnrollment:
    """The enrollment, row-locked until the transaction ends and freshly read.

    Two tabs completing or skipping the same step both arrive here; the second
    waits, then sees the first one's result instead of acting on a stale view.
    """
    enrollment = await session.scalar(
        select(SequenceEnrollment)
        .where(SequenceEnrollment.id == enrollment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if enrollment is None:
        raise HTTPException(status_code=404, detail="Sequence not found")
    return enrollment


async def get_owned_template(
    session: AsyncSession, template_id: UUID, user: User
) -> SequenceTemplate:
    """The user's template, or 404 — also for someone else's."""
    template = await session.get(SequenceTemplate, template_id)
    if template is None or template.user_id != user.id:
        raise HTTPException(status_code=404, detail="Sequence template not found")
    return template


def _open_step(enrollment: SequenceEnrollment) -> SequenceEnrollmentStep | None:
    return next((step for step in enrollment.steps if step.status == "open"), None)


async def _archive_task(session: AsyncSession, user: User, step: SequenceEnrollmentStep) -> None:
    """Put the step's task away — not done: the work did not happen."""
    if step.task_id is None:
        return
    task = await session.get(Task, step.task_id)
    if task is not None and not task.done and task.archived_at is None:
        mark_archived(session, task, True, user)


def _finish(enrollment: SequenceEnrollment, status: str, reason: str | None = None) -> None:
    """End the enrollment; whatever has not happened by now never will."""
    now = datetime.now(UTC)
    enrollment.status = status
    enrollment.end_reason = reason
    enrollment.ended_at = now
    for step in enrollment.steps:
        if step.status in ("pending", "open"):
            step.status = "cancelled"
            step.finished_at = now


async def _end_action(
    session: AsyncSession, user: User, enrollment: SequenceEnrollment, deal: Deal
) -> bool:
    """After the last step: lose the deal if the template says so.

    Only a live deal still in draft or lead is touched; one that has moved on
    stays where its owner put it. True if the deal was set to lost.
    """
    if enrollment.end_action != "lost":
        return False
    if deal.archived_at is not None or deal.stage not in STARTABLE_STAGES:
        return False
    # Imported here: the router imports this module.
    from app.routers.deals import apply_stage

    before = snapshot(deal)
    revisit_at = _today() + timedelta(days=enrollment.end_revisit_days)
    apply_stage(deal, "lost", None, "no_response", revisit_at)
    record_update(session, user, deal, before)
    return True


@dataclass
class Progress:
    """Where a sequence stands after a step was completed or skipped."""

    enrollment: SequenceEnrollment
    next_task: Task | None = None
    deal_lost: bool = False


async def _open_next(
    session: AsyncSession,
    user: User,
    enrollment: SequenceEnrollment,
    deal: Deal,
    anchor: datetime,
) -> Progress:
    """Move forward: the one place a sequence advances.

    Walks the steps that have not happened yet. A step is skipped on its own
    when it depends on the one before and that was skipped, or when it is an
    email to someone who may not be emailed; its days still count, so the later
    steps keep their place. The first step left gets its task. When none is
    left the sequence is complete and the end action runs.
    """
    if deal.archived_at is not None:
        _finish(enrollment, "stopped", "deal_archived")
        return Progress(enrollment)
    if _blocked_by_do_not_contact(deal):
        _finish(enrollment, "stopped", "do_not_contact")
        return Progress(enrollment)

    mail_ok = email_allowed(deal.contact, _parties(deal)[1])
    now = datetime.now(UTC)
    days = 0
    previous: SequenceEnrollmentStep | None = None
    for step in enrollment.steps:
        if step.status != "pending":
            previous = step
            continue
        days += step.offset_days
        reason: str | None = None
        if step.only_if_previous_done and previous is not None and previous.status == "skipped":
            reason = "previous_skipped"
        elif step.channel == "email" and not mail_ok:
            reason = "email_not_allowed"
        if reason is not None:
            step.status = "skipped"
            step.skip_reason = reason
            step.finished_at = now
            previous = step
            continue
        task = Task(
            user_id=user.id,
            title=render_title(step.title, deal),
            description=step.note,
            due_date=follow_up_due(anchor, days),
            contact_id=deal.contact_id,
            deal_id=deal.id,
        )
        session.add(task)
        await session.flush()
        step.task_id = task.id
        step.status = "open"
        return Progress(enrollment, next_task=task)

    # Nothing left: set it completed first, so the stage change below, which
    # would otherwise end it as `advanced` or `stopped`, finds it already over.
    enrollment.status = "completed"
    enrollment.ended_at = now
    lost = await _end_action(session, user, enrollment, deal)
    return Progress(enrollment, deal_lost=lost)


async def enroll(
    session: AsyncSession,
    user: User,
    deal: Deal,
    template: SequenceTemplate,
    *,
    started_at: datetime,
    first_done_channel: str | None = None,
    id: UUID | None = None,
) -> SequenceEnrollment:
    """Start `template` on `deal`, without committing.

    `first_done_channel` is for a letter that was just logged as sent: if the
    first step is the same channel, that work is already done and the sequence
    goes on from step 2.
    """
    await one_at_a_time(session, f"sequence:{deal.id}")
    if deal.archived_at is not None:
        raise HTTPException(status_code=409, detail="Deal is archived")
    if deal.stage not in STARTABLE_STAGES:
        raise HTTPException(
            status_code=409, detail="A sequence can only start on a deal in draft or lead"
        )
    if await _active_enrollment(session, deal.id) is not None:
        raise HTTPException(status_code=409, detail="This deal is already in a sequence")
    if _blocked_by_do_not_contact(deal):
        raise HTTPException(
            status_code=409, detail="This contact or organization is do not contact"
        )
    if any(step["channel"] == "email" for step in template.steps) and not email_allowed(
        deal.contact, _parties(deal)[1]
    ):
        raise HTTPException(
            status_code=422,
            detail="This sequence has an email step, but there is no basis to email this contact",
        )

    enrollment = SequenceEnrollment(
        user_id=user.id,
        deal_id=deal.id,
        sequence_template_id=template.id,
        template_name=template.name,
        end_action=template.end_action,
        end_revisit_days=template.end_revisit_days,
        status="active",
        started_at=started_at,
        **reserved_id(id),
    )
    enrollment.steps = [
        SequenceEnrollmentStep(
            position=index,
            offset_days=step["offset_days"],
            channel=step["channel"],
            title=step["title"],
            note=step.get("note"),
            only_if_previous_done=bool(step.get("only_if_previous_done", False)),
            status="pending",
        )
        for index, step in enumerate(template.steps, start=1)
    ]
    session.add(enrollment)
    await session.flush()

    first = enrollment.steps[0]
    if first_done_channel is not None and first.channel == first_done_channel:
        first.status = "done"
        first.finished_at = started_at
    await _open_next(session, user, enrollment, deal, started_at)
    await session.flush()
    return enrollment


async def is_step_task(session: AsyncSession, task: Task) -> bool:
    """Whether `task` belongs to a sequence step, finished or not."""
    step_id = await session.scalar(
        select(SequenceEnrollmentStep.id).where(SequenceEnrollmentStep.task_id == task.id).limit(1)
    )
    return step_id is not None


async def complete_for_task(session: AsyncSession, user: User, task: Task) -> Progress | None:
    """A task was just ticked off: if it was a sequence's current step, move on.

    None when the task is not an open step of an active sequence — which also
    covers un-ticking and re-ticking a step that is already finished.
    """
    step_id = await session.scalar(
        select(SequenceEnrollmentStep.id).where(
            SequenceEnrollmentStep.task_id == task.id, SequenceEnrollmentStep.status == "open"
        )
    )
    if step_id is None:
        return None
    enrollment_id = await session.scalar(
        select(SequenceEnrollmentStep.enrollment_id).where(SequenceEnrollmentStep.id == step_id)
    )
    assert enrollment_id is not None
    enrollment = await lock_enrollment(session, enrollment_id)
    step = next((s for s in enrollment.steps if s.id == step_id), None)
    if enrollment.status != "active" or step is None or step.status != "open":
        return None
    now = datetime.now(UTC)
    step.status = "done"
    step.finished_at = now
    deal = await session.get(Deal, enrollment.deal_id)
    assert deal is not None
    return await _open_next(session, user, enrollment, deal, task.completed_at or now)


async def skip(session: AsyncSession, user: User, enrollment_id: UUID) -> Progress:
    """Complete the current step without doing it: its task is put away."""
    enrollment = await lock_enrollment(session, enrollment_id)
    if enrollment.user_id != user.id:
        raise HTTPException(status_code=404, detail="Sequence not found")
    if enrollment.status != "active":
        raise HTTPException(status_code=409, detail="This sequence is no longer running")
    step = _open_step(enrollment)
    now = datetime.now(UTC)
    if step is not None:
        await _archive_task(session, user, step)
        step.status = "skipped"
        step.skip_reason = "manual"
        step.finished_at = now
    deal = await session.get(Deal, enrollment.deal_id)
    assert deal is not None
    return await _open_next(session, user, enrollment, deal, now)


async def _stop(
    session: AsyncSession,
    user: User,
    enrollment: SequenceEnrollment,
    status: str,
    reason: str | None,
    *,
    done_task_ids: Collection[UUID] = (),
) -> None:
    step = _open_step(enrollment)
    if step is not None:
        if step.task_id in done_task_ids:
            # The caller is completing it: the work happened.
            step.status = "done"
            step.finished_at = datetime.now(UTC)
        else:
            await _archive_task(session, user, step)
    _finish(enrollment, status, reason)


async def stop(session: AsyncSession, user: User, enrollment_id: UUID) -> SequenceEnrollment:
    """Stop by hand: the open task is put away and the deal stays as it is."""
    enrollment = await lock_enrollment(session, enrollment_id)
    if enrollment.user_id != user.id:
        raise HTTPException(status_code=404, detail="Sequence not found")
    if enrollment.status != "active":
        raise HTTPException(status_code=409, detail="This sequence is no longer running")
    await _stop(session, user, enrollment, "stopped", "manual")
    return enrollment


async def stop_for_stage(
    session: AsyncSession, user: User, deal: Deal, *, done_task_ids: Collection[UUID] = ()
) -> None:
    """The deal's stage changed: past `lead` ends the sequence as advanced, lost as stopped.

    `done_task_ids` are tasks the caller completes along with the move: if the
    open step's task is one of them, the step counts as done instead of the task
    being put away. The caller has to call this before completing them, so that
    completing does not move the sequence on.
    """
    if deal.stage in STARTABLE_STAGES:
        return
    enrollment = await _active_enrollment(session, deal.id, lock=True)
    if enrollment is None:
        return
    status, reason = ("stopped", "lost") if deal.stage == "lost" else ("advanced", None)
    await _stop(session, user, enrollment, status, reason, done_task_ids=done_task_ids)


async def stop_for_reply(session: AsyncSession, user: User, interaction: Interaction) -> None:
    """An inbound interaction about the deal or its contact ends the sequence as replied.

    Counts only a live, inbound interaction that happened after the sequence
    started and has either been marked done or is not in the future. `done` is
    not required: agent and API logs leave it false.
    """
    if interaction.archived_at is not None or interaction.direction != "inbound":
        return
    if not interaction.done and interaction.occurred_at > datetime.now(UTC):
        return
    deal_ids = [deal.id for deal in interaction.deals]
    contact_ids = [contact.id for contact in interaction.contacts]
    organization_ids = [organization.id for organization in interaction.organizations]
    if not (deal_ids or contact_ids or organization_ids):
        return
    enrollments = (
        await session.scalars(
            select(SequenceEnrollment)
            .join(Deal, Deal.id == SequenceEnrollment.deal_id)
            .where(
                SequenceEnrollment.user_id == user.id,
                SequenceEnrollment.status == "active",
                SequenceEnrollment.started_at <= interaction.occurred_at,
                or_(
                    Deal.id.in_(deal_ids),
                    Deal.contact_id.in_(contact_ids),
                    and_(Deal.contact_id.is_(None), Deal.organization_id.in_(organization_ids)),
                ),
            )
            .with_for_update(of=SequenceEnrollment)
            .execution_options(populate_existing=True)
        )
    ).all()
    for enrollment in enrollments:
        await _stop(session, user, enrollment, "replied", None)
