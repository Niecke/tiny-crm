"""The morning briefing as JSON, for the dashboard's "Today" section.

Not the full read models: each item carries what a line of the Slack briefing
shows, plus the day count the briefing computes in the operator's timezone.
The client renders these numbers rather than deriving them, so the dashboard
and the 07:00 message can never disagree about what is late (DASHBOARD.md,
rule 4).
"""

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel

from app.schemas.deal import DealStage, LostCategory, TenderFit
from app.schemas.interaction import InteractionKind
from app.schemas.keep_in_touch import KeepInTouchReason


class BriefingTask(BaseModel):
    id: UUID
    title: str
    due_date: datetime | None
    # 0 low · 1 normal · 2 high, as on the task itself.
    priority: int
    contact_name: str | None
    deal_title: str | None
    repeats: bool
    # Whole calendar days before today; 0 for a task due today.
    days_late: int
    # Set when the task is a sequence's current step (#548): step n of m.
    sequence_step: int | None = None
    sequence_step_count: int | None = None


class BriefingInteraction(BaseModel):
    id: UUID
    kind: InteractionKind
    subject: str
    occurred_at: datetime
    duration_minutes: int | None
    # Who it is with: the linked contacts, or the organizations when no
    # contact is linked — the same fallback the Slack line uses.
    with_names: list[str]
    # 0 for today's plan; for an unconfirmed entry, how long ago it was due.
    days_late: int


class BriefingWatch(BaseModel):
    id: UUID
    name: str
    url: str
    organization_name: str | None
    next_due_at: datetime
    # Never swept is its own state, not "very overdue": the first sweep has no
    # schedule to be late against.
    never_swept: bool
    days_late: int


class BriefingCapture(BaseModel):
    id: UUID
    # The parsed name, or the raw text when parsing found none.
    display_name: str
    url: str | None
    note: str | None
    created_at: datetime
    # Calendar days since it was captured; 0 for today.
    days_waiting: int


class BriefingDeal(BaseModel):
    id: UUID
    title: str
    stage: DealStage
    contact_name: str | None
    organization_name: str | None
    stage_changed_at: datetime
    # Calendar days since it entered its current stage; 0 for today.
    days_in_stage: int


class BriefingOverdueDeal(BaseModel):
    id: UUID
    title: str
    stage: DealStage
    contact_name: str | None
    organization_name: str | None
    expected_close_date: date
    # Calendar days since the expected close date; at least 1.
    days_overdue: int


class BriefingTenderDeadline(BaseModel):
    id: UUID
    title: str
    # The contracting authority: the deal's organization.
    organization_name: str | None
    submission_deadline: datetime
    fit: TenderFit | None
    # Calendar days from today to the deadline's local day; 0 for today.
    days_left: int


class BriefingRevisitDeal(BaseModel):
    id: UUID
    title: str
    contact_name: str | None
    organization_name: str | None
    lost_category: LostCategory | None
    revisit_at: date
    # Calendar days since the revisit date; 0 when it is today.
    days_since_revisit: int


class BriefingKeepInTouch(BaseModel):
    id: UUID
    name: str
    organization_name: str | None
    # Calendar days since the last contact, or since the contact was filed.
    days_quiet: int
    reasons: list[KeepInTouchReason]
    # What the last conversation was about.
    last_subject: str | None
    # The finished project behind `completed_project`.
    project_name: str | None


class BriefingRepliedSequence(BaseModel):
    deal_id: UUID
    deal_title: str
    contact_name: str | None
    organization_name: str | None
    template_name: str
    ended_at: datetime


class BriefingRead(BaseModel):
    # The day this is for, and whose day: echoed so a client can say "today"
    # and mean the same day the briefing meant.
    date: date
    timezone: str
    overdue_tasks: list[BriefingTask]
    tasks_today: list[BriefingTask]
    interactions_today: list[BriefingInteraction]
    unconfirmed_interactions: list[BriefingInteraction]
    watches_due: list[BriefingWatch]
    captures_waiting: list[BriefingCapture]
    # Open deals with no open task and nothing planned, longest in stage first.
    stalled_deals: list[BriefingDeal]
    # In play, expected close before today, furthest past first — the same
    # rows as GET /deals/?overdue=true.
    overdue_deals: list[BriefingOverdueDeal]
    # Open tenders closing from today up to two weeks ahead, soonest first.
    tender_deadlines: list[BriefingTenderDeadline]
    # Lost, with a revisit date today or earlier, oldest date first.
    revisit_deals: list[BriefingRevisitDeal]
    # Contacts due to hear from me, longest quiet first. One whose only reason
    # is a lost deal is not here: it is in `revisit_deals`.
    keep_in_touch: list[BriefingKeepInTouch]
    # All of them; `keep_in_touch` is the first 50.
    keep_in_touch_total: int
    # Sequences that ended because the other side answered, since the previous
    # weekday, newest first.
    sequences_replied: list[BriefingRepliedSequence] = []
    # How many of the overdue and due-today tasks are sequence steps.
    sequence_steps_due: int = 0
    # Entries on the Data retention page waiting for approval.
    retention_pending: int = 0
