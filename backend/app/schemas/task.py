from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.recurrence import MAX_RECURRENCE_INTERVAL, RecurrenceRule
from app.schemas.common import UtcDefaultDatetime, VersionedUpdate
from app.schemas.sequence import EnrollmentStatus

# How the list is ordered. Due date is the working order; priority puts the
# most important first and the soonest due among equals (#15).
TaskSort = Literal["due_date", "priority"]


def validate_recurrence(
    *,
    recurrence_rule: str | None,
    recurrence_until: datetime | None,
    due_date: datetime | None,
) -> None:
    """Reject recurrence settings that cannot produce a next instance.

    Called on the *merged* state — a PATCH may set the rule while the due date
    comes from the stored row, or clear the due date out from under a rule that
    is already there.
    """
    if recurrence_rule is None:
        if recurrence_until is not None:
            raise ValueError("recurrence_until needs a recurrence_rule")
        return
    if due_date is None:
        raise ValueError("A recurring task needs a due date to repeat from")
    if recurrence_until is not None and recurrence_until < due_date:
        raise ValueError("recurrence_until must not be before the due date")


class TaskLinks(BaseModel):
    """What a task is about. All independent, all optional.

    A follow-up is normally about a person, sometimes about the deal it moves
    forward, and often about the specific call it came out of — so the three
    are separate fields rather than one polymorphic target.
    """

    contact_id: UUID | None = None
    deal_id: UUID | None = None
    interaction_id: UUID | None = None


class TaskCreate(TaskLinks):
    title: str
    description: str | None = None
    due_date: UtcDefaultDatetime | None = None
    priority: int = 0
    tags: list[str] = []
    done: bool = False
    recurrence_rule: RecurrenceRule | None = None
    recurrence_interval: int = Field(default=1, ge=1, le=MAX_RECURRENCE_INTERVAL)
    recurrence_until: UtcDefaultDatetime | None = None
    project_ids: list[UUID] = []

    @model_validator(mode="after")
    def _recurrence_is_usable(self) -> Self:
        validate_recurrence(
            recurrence_rule=self.recurrence_rule,
            recurrence_until=self.recurrence_until,
            due_date=self.due_date,
        )
        return self


class TaskUpdate(VersionedUpdate, TaskLinks):
    title: str | None = None
    description: str | None = None
    due_date: UtcDefaultDatetime | None = None
    priority: int | None = None
    tags: list[str] | None = None
    done: bool | None = None
    recurrence_rule: RecurrenceRule | None = None
    recurrence_interval: int | None = Field(default=None, ge=1, le=MAX_RECURRENCE_INTERVAL)
    recurrence_until: UtcDefaultDatetime | None = None
    # [] or null takes the task off every project.
    project_ids: list[UUID] | None = None


class TaskRead(TaskCreate):
    id: UUID
    # Stamped by the server when `done` turns true, cleared when it turns back.
    completed_at: datetime | None = None
    # The instance this one was spawned from, walking the series back through
    # its history. NULL for the first task of a series and for one-offs.
    recurrence_parent_id: UUID | None = None
    # Denormalised so a task list can say what each one is about without a
    # request per row — same reasoning as ContactRead.organization_name.
    contact_name: str | None = None
    deal_title: str | None = None
    interaction_subject: str | None = None
    # The profile this task reviews (#110). Read-only: set when the profile is
    # created, not editable through the task API.
    profile_id: UUID | None = None
    profile_name: str | None = None
    created: datetime
    updated: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}


class TaskSequenceRead(BaseModel):
    """What ticking off a sequence task did, for the notice on the screen."""

    template_name: str
    status: EnrollmentStatus
    # The task of the step that follows; None when the sequence ended.
    next_task: TaskRead | None = None
    # The end action set the deal to lost.
    deal_lost: bool = False


class TaskCompletionRead(TaskRead):
    """A patched task, plus the instance that completing it created.

    `next_occurrence` is only filled in on the response that created it, so the
    UI can say when the next one is due instead of guessing that a repeat
    happened (the series may have ended at `recurrence_until`).
    """

    next_occurrence: TaskRead | None = None
    # Filled in when this change moved a sequence on (#548).
    sequence: TaskSequenceRead | None = None
    # A sequence step, whether or not this change moved the sequence.
    is_sequence_step: bool | None = None
