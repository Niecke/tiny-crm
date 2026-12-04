from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel

from app.schemas.common import VersionedUpdate


class ProjectCreate(BaseModel):
    name: str
    description: str | None = None
    start_date: date
    end_date: date | None = None
    # The deal that paid for this project, if any.
    deal_id: UUID | None = None
    contact_ids: list[UUID] = []
    task_ids: list[UUID] = []
    document_ids: list[UUID] = []


class ProjectUpdate(VersionedUpdate):
    name: str | None = None
    description: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    # null unlinks the deal.
    deal_id: UUID | None = None
    contact_ids: list[UUID] | None = None
    task_ids: list[UUID] | None = None
    document_ids: list[UUID] | None = None


class ProjectRead(BaseModel):
    id: UUID
    name: str
    description: str | None
    start_date: date
    end_date: date | None
    deal_id: UUID | None
    contact_ids: list[UUID]
    task_ids: list[UUID]
    document_ids: list[UUID]
    created_at: datetime
    updated_at: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}
