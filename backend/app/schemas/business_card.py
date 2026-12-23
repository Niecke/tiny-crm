from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Base64Bytes, BaseModel, Field

from app.business_cards import CardReadUsage
from app.schemas.contact import ContactCreate
from app.schemas.organization import OrganizationCreate


class CardContactDraft(BaseModel):
    """The person on the card, as read. Unchecked: the operator corrects it
    before anything is filed."""

    name: str | None = None
    job_title: str | None = None
    email: str | None = None
    email_secondary: str | None = None
    phone: str | None = None
    phone_secondary: str | None = None
    website: str | None = None
    street: str | None = None
    postal_code: str | None = None
    city: str | None = None
    # Only ever two upper-case letters; anything else the model returned is
    # dropped rather than handed on to fail validation later.
    country: str | None = None
    notes: str | None = None


class CardOrganizationDraft(BaseModel):
    """The company on the card, as read."""

    name: str
    domain: str | None = None
    email: str | None = None
    phone: str | None = None
    address: str | None = None


class OrganizationMatch(BaseModel):
    """A company already on file that the card most likely belongs to."""

    id: UUID
    name: str
    # What it was matched on: the same domain is near-certain, the same name
    # only likely.
    matched_on: str


class BusinessCardScan(BaseModel):
    contact: CardContactDraft
    # None when the card names no company.
    organization: CardOrganizationDraft | None = None
    match: OrganizationMatch | None = None
    usage: CardReadUsage
    # Where the card sits in each photo, as [left, top, right, bottom] in the
    # pixels of the photo as the model saw it. Those are the upload's own
    # unless the model downscaled it (ClaudeCardReader.read). None when no
    # usable box was found.
    front_box: list[int] | None = None
    back_box: list[int] | None = None


CardScanStatus = Literal["pending", "reading", "ready", "failed"]


class CardScanRead(BaseModel):
    """One scan: where it stands and, once ready, the draft to correct."""

    id: UUID
    status: CardScanStatus
    # Why it failed.
    error: str | None = None
    created_at: datetime
    # Set when ready.
    scan: BusinessCardScan | None = None


class CardScanListItem(BaseModel):
    """One line of the list of open scans."""

    id: UUID
    status: CardScanStatus
    error: str | None = None
    created_at: datetime
    contact_name: str | None = None
    organization_name: str | None = None


class BusinessCardImport(BaseModel):
    """The corrected card, filed in one go.

    Either `organization` — a company to create and file the contact under —
    or `contact.organization_id` for one already on file, or neither. Never
    both: that would be two answers to which company this is.
    """

    contact: ContactCreate
    organization: OrganizationCreate | None = None
    # The card's sides as base64 JPEGs, front first, kept as one PDF on the
    # contact. Without any, no document is made.
    photos: list[Base64Bytes] = Field(default=[], max_length=2)
    # The scan this card came from, closed by the import.
    scan_id: UUID | None = None
