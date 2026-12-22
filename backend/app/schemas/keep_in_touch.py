"""The keep-in-touch list (#551): who is due, and why."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.schemas.contact import ContactRead, KeepInTouchDays
from app.schemas.deal import DealStage, LostCategory
from app.schemas.interaction import InteractionDirection, InteractionKind

# interval: the contact's own interval has run out. revisit_deal and
# completed_project are the reactivation reasons, which need no interval.
KeepInTouchReason = Literal["interval", "revisit_deal", "completed_project"]


class KeepInTouchInteraction(BaseModel):
    id: UUID
    kind: InteractionKind
    direction: InteractionDirection
    subject: str
    occurred_at: datetime


class KeepInTouchDeal(BaseModel):
    id: UUID
    title: str
    stage: DealStage


class KeepInTouchLostDeal(BaseModel):
    id: UUID
    title: str
    lost_category: LostCategory | None
    revisit_at: date


class KeepInTouchProject(BaseModel):
    id: UUID
    name: str
    end_date: date


class KeepInTouchRead(BaseModel):
    contact: ContactRead
    # Why the contact is here, at least one.
    reasons: list[KeepInTouchReason]
    # When they were last in touch; None when never. Not an `internal` one.
    last_contact_at: datetime | None
    # Calendar days since then, or since the contact was filed when never.
    days_quiet: int
    last_interaction: KeepInTouchInteraction | None
    open_deals: list[KeepInTouchDeal]
    # The deal that is due for a second look, for `revisit_deal`.
    lost_deal: KeepInTouchLostDeal | None
    # The project that ended, for `completed_project`.
    project: KeepInTouchProject | None


class KeepInTouchSnooze(BaseModel):
    days: int = Field(default=30, ge=1, le=365)


class KeepInTouchBulk(BaseModel):
    """Set the interval on every live contact carrying all of `tags`."""

    tags: list[str]
    # None switches it off.
    keep_in_touch_days: KeepInTouchDays | None

    @field_validator("tags")
    @classmethod
    def _needs_a_tag(cls, tags: list[str]) -> list[str]:
        # Nothing to match would mean every contact, which is never what was meant.
        if not any(t.strip() for t in tags):
            raise ValueError("at least one tag is required")
        return tags


class KeepInTouchBulkResult(BaseModel):
    updated: int
