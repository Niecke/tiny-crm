from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, StringConstraints, model_validator

from app.schemas.common import VersionedUpdate, reject_explicit_null

NOTE_MAX_LENGTH = 20_000


def _unix_newlines(value: object) -> object:
    return value.replace("\r\n", "\n") if isinstance(value, str) else value


# Stripped at both ends, line breaks inside kept. Normalised first, so a Windows
# line break counts as the one character it is stored as.
NoteBody = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=NOTE_MAX_LENGTH),
    # Last, so that it runs first and the constraints stay part of the string's
    # own schema: stripped before the length is judged.
    BeforeValidator(_unix_newlines),
]


class NoteLinks(BaseModel):
    """What a note is about. All independent, all optional."""

    contact_id: UUID | None = None
    organization_id: UUID | None = None
    deal_id: UUID | None = None


class NoteCreate(NoteLinks):
    body: NoteBody


class NoteUpdate(VersionedUpdate, NoteLinks):
    body: NoteBody | None = None

    @model_validator(mode="after")
    def _body_is_required(self) -> Self:
        reject_explicit_null(self, ("body",))
        return self


class NoteRead(NoteLinks):
    id: UUID
    body: str
    # The first line of `body`.
    title: str
    # Denormalised so a list can say what each note is about without a request
    # per row.
    contact_name: str | None = None
    organization_name: str | None = None
    deal_title: str | None = None
    created_at: datetime
    updated_at: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}
