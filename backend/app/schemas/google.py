from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class GoogleMailStatus(BaseModel):
    """Gmail reading (#622), off until the user turns it on."""

    enabled: bool = False
    last_synced_at: datetime | None = None
    last_error: str | None = None
    # Contact addresses whose earlier mail is still to be filed.
    backfill_pending: int = 0
    # Whether an AI service reads newly filed mails (#549), set by the operator.
    ai_evaluation: bool = False


class GoogleStatus(BaseModel):
    """The account page's Google card."""

    # Whether the server has the Google settings at all. Without them nothing
    # else here can change, and the card says so instead of offering a button.
    configured: bool
    connected: bool
    email: str | None = None
    label: str
    last_synced_at: datetime | None = None
    last_error: str | None = None
    conflict_count: int = 0
    # False until a dry run has been confirmed; no sync writes anything before.
    matching_confirmed: bool = False
    mail: GoogleMailStatus = GoogleMailStatus()
    # Sending mail (#625), off until the user turns it on.
    mail_sending: bool = False


class GoogleConnect(BaseModel):
    """Where to send the browser to grant access. A URL rather than a redirect:
    the API is called with a bearer token, which a plain navigation cannot carry."""

    authorization_url: str


class SyncContactRef(BaseModel):
    id: UUID
    name: str


class SyncGoogleRef(BaseModel):
    resource_name: str
    name: str | None = None


class SyncMatch(BaseModel):
    contact: SyncContactRef
    google: SyncGoogleRef
    matched_on: Literal["email", "phone"]


class SyncAmbiguous(BaseModel):
    """A CRM contact that matches more than one Google contact, or shares its
    one match with another CRM contact. Left unlinked and not pushed until the
    duplicates are cleaned up on either side."""

    contact: SyncContactRef
    candidates: list[SyncGoogleRef]


class SyncReport(BaseModel):
    """What a sync did — or, for a dry run, would do."""

    dry_run: bool
    matches: list[SyncMatch] = []
    ambiguous: list[SyncAmbiguous] = []
    create_in_google: list[SyncContactRef] = []
    create_in_crm: list[SyncGoogleRef] = []
    updated_in_crm: int = 0
    updated_in_google: int = 0
    # Deleted in Google or lost the label: unlinked and tagged google-deleted.
    unlinked: int = 0
    # Erased in the CRM, so deleted in Google.
    deleted_in_google: int = 0
    conflicts: int = 0
