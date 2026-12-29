from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.recurrence import MAX_RECURRENCE_INTERVAL, RecurrenceRule
from app.schemas.common import Currency, Money, VersionedUpdate, reject_explicit_null

ProfileType = Literal["agency", "job_board", "directory", "social", "partner_program"]
ProfileStatus = Literal[
    "registered",
    "cv_submitted",
    "framework_contract",
    "active_in_project",
    "paused",
    "outdated",
    "deleted",
]
# Oldest review first, never-reviewed at the very top — the order a review
# round is worked in. The minus flips it.
ProfileSort = Literal["last_reviewed", "-last_reviewed"]

# `review_due_on` adds a cadence step, up to 366 years, to this date. Far
# below year 9999, so that sum cannot overflow and break every read.
ReviewedOn = Annotated[date, Field(ge=date(1900, 1, 1), le=date(2999, 12, 31))]


class ProfileCreate(BaseModel):
    name: str
    type: ProfileType = "agency"
    status: ProfileStatus = "registered"
    organization_id: UUID | None = None
    contact_id: UUID | None = None
    profile_url: str | None = None
    # An email or username. Never a password.
    login: str | None = None
    day_rate: Money | None = None
    currency: Currency = "EUR"
    availability: str | None = None
    notes: str | None = None
    # Set it when the profile was last updated before it was filed here, so
    # the first review is due a cadence after that rather than after today.
    last_reviewed_on: ReviewedOn | None = None
    last_contact_on: date | None = None
    # Every three months unless said otherwise — the issue's own example.
    recurrence_rule: RecurrenceRule = "monthly"
    recurrence_interval: int = Field(default=3, ge=1, le=MAX_RECURRENCE_INTERVAL)


class ProfileUpdate(VersionedUpdate):
    name: str | None = None
    type: ProfileType | None = None
    status: ProfileStatus | None = None
    organization_id: UUID | None = None
    contact_id: UUID | None = None
    profile_url: str | None = None
    login: str | None = None
    day_rate: Money | None = None
    currency: Currency | None = None
    availability: str | None = None
    notes: str | None = None
    last_reviewed_on: ReviewedOn | None = None
    last_contact_on: date | None = None
    recurrence_rule: RecurrenceRule | None = None
    recurrence_interval: int | None = Field(default=None, ge=1, le=MAX_RECURRENCE_INTERVAL)

    @model_validator(mode="after")
    def _required_fields_are_not_blanked(self) -> Self:
        reject_explicit_null(
            self,
            ("name", "type", "status", "currency", "recurrence_rule", "recurrence_interval"),
        )
        return self


class ProfileRead(BaseModel):
    id: UUID
    name: str
    type: ProfileType
    status: ProfileStatus
    organization_id: UUID | None
    # Denormalised so a list row shows the agency without a request per row.
    organization_name: str | None
    contact_id: UUID | None
    contact_name: str | None
    profile_url: str | None
    login: str | None
    day_rate: Decimal | None
    currency: str
    availability: str | None
    notes: str | None
    last_reviewed_on: date | None
    last_contact_on: date | None
    recurrence_rule: RecurrenceRule
    recurrence_interval: int
    # last_reviewed_on (or the day it was filed) plus one cadence step.
    review_due_on: date
    # review_due_on is in the past.
    overdue: bool
    created_at: datetime
    updated_at: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}
