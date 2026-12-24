"""GET /briefing — the morning briefing as data.

The same `gather_briefing` the 07:00 Slack message is built from, for the
signed-in user and for today in BRIEFING_TIMEZONE. The dashboard renders this
instead of assembling "today" from the list endpoints, which have no due-date
or confirmation filters and would need their own idea of where today starts.
"""

from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user
from app.auth.users import User
from app.briefing import Briefing, DayWindow, gather_briefing
from app.config import settings
from app.db import get_session
from app.keep_in_touch import DueContact
from app.models import Capture, Deal, Interaction, Task, Watch
from app.schemas.briefing import (
    BriefingCapture,
    BriefingDeal,
    BriefingInteraction,
    BriefingKeepInTouch,
    BriefingOverdueDeal,
    BriefingRead,
    BriefingRepliedSequence,
    BriefingRevisitDeal,
    BriefingTask,
    BriefingTenderDeadline,
    BriefingWatch,
)

router = APIRouter(prefix="/briefing", tags=["briefing"])


def current_time() -> datetime:
    """The clock, as a dependency so a test can pin it."""
    return datetime.now(UTC)


def _task(
    task: Task, window: DayWindow, steps: dict[UUID, tuple[int, int]] | None = None
) -> BriefingTask:
    step = (steps or {}).get(task.id)
    return BriefingTask(
        sequence_step=step[0] if step else None,
        sequence_step_count=step[1] if step else None,
        id=task.id,
        title=task.title,
        due_date=task.due_date,
        priority=task.priority,
        contact_name=task.contact_name,
        deal_title=task.deal_title,
        repeats=task.recurrence_rule is not None,
        days_late=window.days_late(task.due_date) if task.due_date is not None else 0,
    )


def _interaction(interaction: Interaction, window: DayWindow) -> BriefingInteraction:
    names = [c.name for c in interaction.contacts] or [o.name for o in interaction.organizations]
    return BriefingInteraction(
        id=interaction.id,
        kind=interaction.kind,
        subject=interaction.subject,
        occurred_at=interaction.occurred_at,
        duration_minutes=interaction.duration_minutes,
        with_names=names,
        days_late=window.days_late(interaction.occurred_at),
    )


def _watch(watch: Watch, window: DayWindow) -> BriefingWatch:
    return BriefingWatch(
        id=watch.id,
        name=watch.name,
        url=watch.url,
        organization_name=watch.organization_name,
        next_due_at=watch.next_due_at,
        never_swept=watch.last_checked_at is None,
        days_late=window.days_late(watch.next_due_at),
    )


def _capture(capture: Capture, window: DayWindow) -> BriefingCapture:
    return BriefingCapture(
        id=capture.id,
        display_name=capture.display_name,
        url=capture.url,
        note=capture.note,
        created_at=capture.created_at,
        # `days_late` measures calendar days before today, which is the same
        # question asked of a creation date — as the Slack line does.
        days_waiting=window.days_late(capture.created_at),
    )


def _deal(deal: Deal, window: DayWindow) -> BriefingDeal:
    return BriefingDeal(
        id=deal.id,
        title=deal.title,
        stage=deal.stage,
        contact_name=deal.contact_name,
        organization_name=deal.organization_name,
        stage_changed_at=deal.stage_changed_at,
        days_in_stage=window.days_late(deal.stage_changed_at),
    )


def _overdue_deal(deal: Deal, window: DayWindow) -> BriefingOverdueDeal:
    # The query only matches a deal with a date before today.
    assert deal.expected_close_date is not None
    return BriefingOverdueDeal(
        id=deal.id,
        title=deal.title,
        stage=deal.stage,
        contact_name=deal.contact_name,
        organization_name=deal.organization_name,
        expected_close_date=deal.expected_close_date,
        days_overdue=window.days_past(deal.expected_close_date),
    )


def _tender_deadline(deal: Deal, window: DayWindow) -> BriefingTenderDeadline:
    # The query only matches a tender with a deadline inside the horizon.
    assert deal.submission_deadline is not None
    return BriefingTenderDeadline(
        id=deal.id,
        title=deal.title,
        organization_name=deal.organization_name,
        submission_deadline=deal.submission_deadline,
        fit=deal.fit,
        days_left=window.days_until(deal.submission_deadline),
    )


def _revisit_deal(deal: Deal, window: DayWindow) -> BriefingRevisitDeal:
    # The query only matches a deal with a revisit date up to today.
    assert deal.revisit_at is not None
    return BriefingRevisitDeal(
        id=deal.id,
        title=deal.title,
        contact_name=deal.contact_name,
        organization_name=deal.organization_name,
        lost_category=deal.lost_category,
        revisit_at=deal.revisit_at,
        days_since_revisit=window.days_past(deal.revisit_at),
    )


def _keep_in_touch(due: DueContact) -> BriefingKeepInTouch:
    return BriefingKeepInTouch(
        id=due.contact.id,
        name=due.contact.name,
        organization_name=due.contact.organization_name,
        days_quiet=due.days_quiet,
        reasons=due.reasons,
        last_subject=due.last_interaction.subject if due.last_interaction else None,
        project_name=due.project.name if due.project else None,
    )


def to_read(briefing: Briefing) -> BriefingRead:
    window = briefing.window
    return BriefingRead(
        date=window.today,
        timezone=window.tz.key,
        overdue_tasks=[_task(t, window, briefing.sequence_steps) for t in briefing.overdue_tasks],
        tasks_today=[_task(t, window, briefing.sequence_steps) for t in briefing.tasks_today],
        interactions_today=[_interaction(i, window) for i in briefing.interactions_today],
        unconfirmed_interactions=[
            _interaction(i, window) for i in briefing.unconfirmed_interactions
        ],
        watches_due=[_watch(w, window) for w in briefing.watches_due],
        captures_waiting=[_capture(c, window) for c in briefing.captures_waiting],
        stalled_deals=[_deal(d, window) for d in briefing.stalled_deals],
        overdue_deals=[_overdue_deal(d, window) for d in briefing.overdue_deals],
        tender_deadlines=[_tender_deadline(d, window) for d in briefing.tender_deadlines],
        revisit_deals=[_revisit_deal(d, window) for d in briefing.revisit_deals],
        keep_in_touch=[_keep_in_touch(d) for d in briefing.keep_in_touch],
        keep_in_touch_total=briefing.keep_in_touch_count,
        sequences_replied=[
            BriefingRepliedSequence(
                deal_id=r.deal.id,
                deal_title=r.deal.title,
                contact_name=r.deal.contact_name,
                organization_name=r.deal.organization_name,
                template_name=r.template_name,
                ended_at=r.ended_at,
            )
            for r in briefing.sequences_replied
        ],
        sequence_steps_due=briefing.sequence_steps_due,
        retention_pending=briefing.retention_pending,
    )


@router.get("/", response_model=BriefingRead)
async def get_briefing(
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> BriefingRead:
    """What wants attention today: the morning briefing, as data.

    Every list is complete — the Slack message caps its sections, this does
    not, so the client decides how much to show and can say how much it left
    out.
    """
    window = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))
    return to_read(await gather_briefing(session, user, window))
