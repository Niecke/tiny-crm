import re
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.schemas.common import VersionedUpdate, reject_explicit_null

StepChannel = Literal["letter", "linkedin_request", "linkedin_message", "email", "call", "other"]
EndAction = Literal["none", "lost"]
EnrollmentStatus = Literal["active", "completed", "replied", "advanced", "stopped"]
EndReason = Literal["manual", "lost", "deal_archived", "do_not_contact"]
StepStatus = Literal["pending", "open", "done", "skipped", "cancelled"]
SkipReason = Literal["manual", "previous_skipped", "email_not_allowed"]

# What a step title may mention; anything else in braces is a typo that would
# otherwise reach the task list as literal text.
PLACEHOLDERS = frozenset({"contact", "organization", "deal"})
_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")

MAX_STEPS = 20


class SequenceStep(BaseModel):
    """One step of a template: a task that falls due `offset_days` after the one before."""

    offset_days: int = Field(ge=0, le=365)
    channel: StepChannel
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    note: str | None = None
    only_if_previous_done: bool = False

    @field_validator("title")
    @classmethod
    def _known_placeholders(cls, title: str) -> str:
        unknown = sorted(set(_PLACEHOLDER.findall(title)) - PLACEHOLDERS)
        if unknown:
            allowed = ", ".join("{" + name + "}" for name in sorted(PLACEHOLDERS))
            raise ValueError(f"Unknown placeholder {{{unknown[0]}}}; use {allowed}.")
        return title

    @field_validator("note")
    @classmethod
    def _blank_note_is_none(cls, note: str | None) -> str | None:
        return note if note and note.strip() else None


def _check_steps(steps: list[SequenceStep]) -> list[SequenceStep]:
    if not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError(f"A sequence has 1 to {MAX_STEPS} steps.")
    if steps[0].only_if_previous_done:
        raise ValueError("The first step has no previous step to depend on.")
    return steps


class SequenceTemplateCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    steps: list[SequenceStep]
    end_action: EndAction = "none"
    end_revisit_days: int = Field(default=180, ge=1, le=3650)

    @field_validator("steps")
    @classmethod
    def _steps(cls, steps: list[SequenceStep]) -> list[SequenceStep]:
        return _check_steps(steps)


class SequenceTemplateUpdate(VersionedUpdate):
    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
        | None
    ) = None
    steps: list[SequenceStep] | None = None
    end_action: EndAction | None = None
    end_revisit_days: int | None = Field(default=None, ge=1, le=3650)

    @field_validator("steps")
    @classmethod
    def _steps(cls, steps: list[SequenceStep] | None) -> list[SequenceStep] | None:
        return None if steps is None else _check_steps(steps)

    @model_validator(mode="after")
    def _no_nulls(self) -> Self:
        reject_explicit_null(self, ("name", "steps", "end_action", "end_revisit_days"))
        return self


class SequenceTemplateRead(BaseModel):
    id: UUID
    name: str
    steps: list[SequenceStep]
    end_action: EndAction
    end_revisit_days: int
    created_at: datetime
    updated_at: datetime
    version: int

    model_config = ConfigDict(from_attributes=True)


class SequenceEnrollmentCreate(BaseModel):
    sequence_template_id: UUID
    deal_id: UUID


class SequenceEnrollmentStepRead(BaseModel):
    id: UUID
    position: int
    offset_days: int
    channel: StepChannel
    title: str
    note: str | None
    only_if_previous_done: bool
    status: StepStatus
    skip_reason: SkipReason | None
    task_id: UUID | None
    finished_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class SequenceEnrollmentRead(BaseModel):
    id: UUID
    deal_id: UUID
    sequence_template_id: UUID | None
    template_name: str
    end_action: EndAction
    end_revisit_days: int
    status: EnrollmentStatus
    end_reason: EndReason | None
    started_at: datetime
    ended_at: datetime | None
    created_at: datetime
    updated_at: datetime
    deal_title: str
    contact_name: str | None
    organization_name: str | None
    step_count: int
    # Position (from 1) of the step that has a task now; None once it ended.
    current_position: int | None
    current_task_id: UUID | None
    # The task was put away by hand; Skip and Stop still work.
    current_task_archived: bool
    # When the current step's task falls due.
    next_due: datetime | None
    steps: list[SequenceEnrollmentStepRead]
