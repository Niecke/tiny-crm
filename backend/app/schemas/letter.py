from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.schemas.common import VersionedUpdate, reject_explicit_null

LetterLanguage = Literal["de", "en"]

# Stored in the frontmatter of a file, one line each: a line break would end the
# value and turn the rest into a line the generator reads as another key.
LINE_MAX = 300
BODY_MAX = 20_000
NOT_NULL = ("recipient_company", "subject", "qr_code", "body")


def _single_line(value: str) -> str:
    # splitlines() also breaks at \x0b, \x0c, \x1c-\x1e, \x85, U+2028 and U+2029.
    if len(value.splitlines()) > 1 or value.endswith(("\n", "\r")):
        raise ValueError("must be a single line")
    return value.strip()


Line = Annotated[str, Field(max_length=LINE_MAX), AfterValidator(_single_line)]


def _link(value: str | None) -> str | None:
    value = value.strip() if value else None
    if value and not value.startswith(("http://", "https://")):
        raise ValueError("must start with http:// or https://")
    return value or None


def _blank_is_none(value: str | None) -> str | None:
    return value or None


OptionalLine = Annotated[Line | None, AfterValidator(_blank_is_none)]
Link = Annotated[Line | None, AfterValidator(_link)]
Body = Annotated[str, Field(max_length=BODY_MAX)]


class LetterCreate(BaseModel):
    deal_id: UUID


class LetterUpdate(VersionedUpdate):
    recipient_company: Line | None = None
    recipient_contact: OptionalLine = None
    recipient_address: OptionalLine = None
    recipient_city: OptionalLine = None
    subject: Line | None = None
    letter_date: date | None = None
    language: LetterLanguage | None = None
    qr_code: bool | None = None
    qr_url: Link = None
    created_by: OptionalLine = None
    body: Body | None = None

    @model_validator(mode="after")
    def _not_blanked(self) -> Self:
        reject_explicit_null(self, NOT_NULL)
        return self


class LetterSend(VersionedUpdate):
    # Left out: today in the operator's time zone.
    sent_on: date | None = None
    # An instruction, not a stored field: also create a follow-up task this many
    # days after the sending, as when logging an outbound letter by hand.
    follow_up_days: int | None = Field(default=None, ge=1, le=365)


class LetterRead(BaseModel):
    id: UUID
    deal_id: UUID
    # Denormalised so a list or a letter page names its deal without a request.
    deal_title: str
    recipient_company: str
    recipient_contact: str | None
    recipient_address: str | None
    recipient_city: str | None
    subject: str
    letter_date: date | None
    language: LetterLanguage | None
    qr_code: bool
    qr_url: str | None
    created_by: str | None
    body: str
    # Set once the letter was marked as sent: from then on it is read-only.
    sent_on: date | None
    interaction_id: UUID | None
    source_file: str | None
    created_at: datetime
    updated_at: datetime
    # Send it back on PATCH to have the save refused if someone else saved first.
    version: int

    model_config = ConfigDict(from_attributes=True)
