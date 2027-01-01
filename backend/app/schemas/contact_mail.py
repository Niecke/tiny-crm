import unicodedata
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

# As MAX_NOTES of a filed mail (app/mail_filing.py).
MAX_TEXT = 50_000


class ContactMailCreate(BaseModel):
    """A plain-text mail to one of a contact's own addresses (#625)."""

    to: str
    subject: str = Field(max_length=255)
    text: str = Field(max_length=MAX_TEXT)
    # The deal it is about, which it is filed on as well.
    deal_id: UUID | None = None
    follow_up_days: int | None = Field(default=None, ge=1, le=365)

    @field_validator("subject")
    @classmethod
    def _one_line(cls, value: str) -> str:
        # A tab comes along with text pasted from a spreadsheet.
        value = value.replace("\t", " ").strip()
        if not value:
            raise ValueError("The subject is empty.")
        # Line and paragraph separators break a header as a line feed does.
        if any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in value):
            raise ValueError("The subject cannot hold line breaks or control characters.")
        return value

    @field_validator("text")
    @classmethod
    def _readable(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("The text is empty.")
        if "\x00" in value:
            raise ValueError("The text cannot hold NUL characters.")
        return value
