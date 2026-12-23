"""Outreach data due for deletion (#596): the review list and the record pages."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.retention import PartyKind, Reason

# scheduled: will be listed two years after the last contact (or at the next
# nightly run, when that day has passed). due: listed, waiting for approval.
RetentionState = Literal["scheduled", "due", "approved", "kept", "not_outreach"]


class RecordRetention(BaseModel):
    status: RetentionState
    # Why it is kept; empty unless status is `kept`.
    reasons: list[Reason]
    last_contact_on: date
    # Two calendar years after the last contact.
    due_on: date


class RetentionCounts(BaseModel):
    """What approving an entry removes. `deals` are anonymized, not deleted."""

    contacts: int
    interactions: int
    letters: int
    documents: int
    tasks: int
    captures: int
    lead_candidates: int
    deals: int


class RetentionEntry(BaseModel):
    id: UUID
    kind: PartyKind
    record_id: UUID
    name: str
    archived: bool
    last_contact_on: date
    marked_at: datetime
    # Set once the deletion is approved; the worker then erases it.
    approved_at: datetime | None
    # Why the last attempt failed; approving again retries it.
    error: str | None
    counts: RetentionCounts
    # Documents with a copy in Paperless-ngx, which stays there.
    paperless_copies: int


class RetentionPending(BaseModel):
    # Entries waiting for the operator: not approved, or failed.
    pending: int


class RetentionApproveAll(BaseModel):
    # The `pending` the operator saw: a different number approves nothing.
    expected: int = Field(ge=0)


class RetentionApproved(BaseModel):
    approved: int
