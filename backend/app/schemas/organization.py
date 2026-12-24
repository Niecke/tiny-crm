from datetime import date, datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, model_validator

from app.schemas.common import VersionedUpdate, reject_explicit_null
from app.schemas.contact import CHANNEL_NOT_NULL, FirstContactBasis


class OrganizationCreate(BaseModel):
    name: str
    domain: str | None = None
    # Company-level contact details: the shared mailbox and the switchboard,
    # e.g. office@acme.example, rather than a person's own address.
    email: str | None = None
    phone: str | None = None
    address: str | None = None
    industry: str | None = None
    notes: str | None = None
    # The shared mailbox is no free target either: §174 TKG covers legal
    # entities. Same four fields as on a contact; see FirstContactBasis.
    first_contact_basis: FirstContactBasis = "postal_or_in_person_only"
    consent_since: date | None = None
    consent_source: str | None = None
    do_not_contact: bool = False
    # Never list this record for deletion (GDPR.md section 3).
    retention_keep: bool = False


# PATCH uses the same fields but all optional — only sent fields are updated
class OrganizationUpdate(VersionedUpdate):
    name: str | None = None
    domain: str | None = None
    email: str | None = None
    phone: str | None = None
    address: str | None = None
    industry: str | None = None
    notes: str | None = None
    first_contact_basis: FirstContactBasis | None = None
    consent_since: date | None = None
    consent_source: str | None = None
    do_not_contact: bool | None = None
    retention_keep: bool | None = None

    @model_validator(mode="after")
    def _channel_fields_are_not_blanked(self) -> Self:
        reject_explicit_null(self, CHANNEL_NOT_NULL)
        return self


class OrganizationRead(OrganizationCreate):
    id: UUID
    # How many contacts point here. Saves the list UI a request per row, and
    # answers "is this company worth keeping?" before a delete.
    contact_count: int
    created_at: datetime
    updated_at: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}
