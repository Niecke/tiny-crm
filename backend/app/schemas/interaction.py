from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import VersionedUpdate

InteractionKind = Literal["call", "meeting", "event", "email", "letter", "note", "other"]

# Outreach that goes out and waits for an answer (#254): logging one can
# schedule its follow-up, and sending one moves a draft deal to lead.
OUTBOUND_KINDS = frozenset({"letter", "email"})


class InteractionLinks(BaseModel):
    """What an interaction was about. All independent, all optional.

    Contacts were the only link an interaction could have, so "every call about
    this deal" had no answer. A kickoff call is with people, about a deal, under
    a project — all three at once.
    """

    contact_ids: list[UUID] = []
    organization_ids: list[UUID] = []
    deal_ids: list[UUID] = []
    project_ids: list[UUID] = []


class InteractionCreate(InteractionLinks):
    kind: InteractionKind = "note"
    subject: str
    notes: str | None = None
    # Future timestamps are planned interactions, past ones the activity log.
    occurred_at: datetime
    duration_minutes: int | None = None
    done: bool = False
    tags: list[str] = []
    # An instruction, not a stored field: for a letter or email, also create a
    # follow-up task due this many days after `occurred_at` (#254).
    follow_up_days: int | None = Field(default=None, ge=1, le=365)

    @model_validator(mode="after")
    def _follow_up_only_for_outreach(self) -> Self:
        # Here rather than in the route, so a staged agent proposal is refused
        # when it is made, not when the operator approves it.
        if self.follow_up_days is not None and self.kind not in OUTBOUND_KINDS:
            raise ValueError("follow_up_days is only for outreach: kind letter or email.")
        return self


class InteractionUpdate(VersionedUpdate):
    kind: InteractionKind | None = None
    subject: str | None = None
    notes: str | None = None
    occurred_at: datetime | None = None
    duration_minutes: int | None = None
    done: bool | None = None
    tags: list[str] | None = None
    # Whole-list replacement; an empty list detaches everything.
    contact_ids: list[UUID] | None = None
    organization_ids: list[UUID] | None = None
    deal_ids: list[UUID] | None = None
    project_ids: list[UUID] | None = None


class InteractionRead(InteractionLinks):
    id: UUID
    kind: InteractionKind
    subject: str
    notes: str | None
    occurred_at: datetime
    duration_minutes: int | None
    done: bool
    tags: list[str]
    created_at: datetime
    updated_at: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}
