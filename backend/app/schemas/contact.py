from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.schemas.common import Currency, Money, VersionedUpdate, reject_explicit_null

# How far along we are with this party.
LifecycleStatus = Literal["lead", "prospect", "customer", "former"]

# What this party is to me. Deliberately a second field rather than more values
# on LifecycleStatus: "partner we have not approached yet" needs both halves.
RelationType = Literal[
    "customer",
    "partner",
    "subcontracting_target",
    "contracting_authority",
    "former_colleague",
    "network",
]

# The longest keep-in-touch interval: two years. Beyond that "off" is the
# honest answer.
KEEP_IN_TOUCH_MAX_DAYS = 730
KeepInTouchDays = Annotated[int, Field(ge=1, le=KEEP_IN_TOUCH_MAX_DAYS)]

# Where they came from.
ContactSource = Literal[
    "referral",
    "inbound",
    "outbound",
    "event",
    "job_board",
    "tender_portal",
    "other",
]

# On what grounds an unsolicited electronic first approach is lawful (§174 TKG
# 2021 in Austria, which covers legal entities too). The default,
# postal_or_in_person_only, is the safe assumption: nothing recorded means no
# basis. This records a judgement the operator made; the app makes none.
FirstContactBasis = Literal[
    "postal_or_in_person_only",
    "public_tender",
    "consent_given",
    "existing_relationship",
]

# The channel fields and the keep flag are stored NOT NULL: a PATCH may change them, not blank them.
CHANNEL_NOT_NULL = ("first_contact_basis", "do_not_contact", "retention_keep")

# ISO 3166-1 alpha-2, upper-cased so "at" and "AT" are one country.
CountryCode = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{2}$")]
# ISO 639-1, lower-cased. A language to write in, not a locale.
LanguageCode = Annotated[str, StringConstraints(to_lower=True, pattern=r"^[A-Za-z]{2}$")]

# The tri-state filter for `works_with_freelancers`. A plain bool query
# parameter could only ask two of the three questions, and "never asked" is the
# one that produces the next approach.
FreelancerAnswer = Literal["yes", "no", "unknown"]

# How the list is ordered. Name is the address book; last contact puts the
# people most recently spoken to first and the never-contacted last (#15).
ContactSort = Literal["name", "last_contact"]

# The contacts that need attention, as the dashboard counts them (#271): see
# app/models/attention.py.
ContactAttention = Literal["awaiting_reply", "untouched"]


class ContactCreate(BaseModel):
    name: str
    job_title: str | None = None
    organization_id: UUID | None = None
    email: str | None = None
    email_secondary: str | None = None
    phone: str | None = None
    phone_secondary: str | None = None
    website: str | None = None

    # The postal address in parts, so it can feed a letter, an invoice or a
    # vCard. Nothing can split a free-text blob back out afterwards.
    street: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country: CountryCode | None = None

    lifecycle_status: LifecycleStatus | None = None
    relation_type: RelationType | None = None
    source: ContactSource | None = None
    preferred_language: LanguageCode | None = None
    birthday: date | None = None

    # The rate as heard. Refused without its currency by the router — the same
    # rule that refuses a deal's volume with no unit.
    known_day_rate: Money | None = None
    rate_currency: Currency | None = None
    # None means never asked, which is not the same answer as False.
    works_with_freelancers: bool | None = None

    # May I write to this party at all? See FirstContactBasis. Consent without
    # its date and source is not a defence, so both are kept next to it.
    first_contact_basis: FirstContactBasis = "postal_or_in_person_only"
    consent_since: date | None = None
    consent_source: str | None = None
    # Overrides every basis.
    do_not_contact: bool = False
    # Never list this record for deletion (GDPR.md section 3).
    retention_keep: bool = False

    # Days of silence after which the contact is due on /keep-in-touch; None is off.
    keep_in_touch_days: KeepInTouchDays | None = None

    tags: list[str] = []
    notes: str | None = None


# PATCH uses the same fields but all optional — only sent fields are updated
class ContactUpdate(VersionedUpdate):
    name: str | None = None
    job_title: str | None = None
    organization_id: UUID | None = None
    email: str | None = None
    email_secondary: str | None = None
    phone: str | None = None
    phone_secondary: str | None = None
    website: str | None = None

    street: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country: CountryCode | None = None

    lifecycle_status: LifecycleStatus | None = None
    relation_type: RelationType | None = None
    source: ContactSource | None = None
    preferred_language: LanguageCode | None = None
    birthday: date | None = None

    known_day_rate: Money | None = None
    rate_currency: Currency | None = None
    works_with_freelancers: bool | None = None

    first_contact_basis: FirstContactBasis | None = None
    consent_since: date | None = None
    consent_source: str | None = None
    do_not_contact: bool | None = None
    retention_keep: bool | None = None

    keep_in_touch_days: KeepInTouchDays | None = None

    tags: list[str] | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _channel_fields_are_not_blanked(self) -> Self:
        reject_explicit_null(self, CHANNEL_NOT_NULL)
        return self


# ContactRead is what the API returns — includes server-generated fields
class ContactRead(ContactCreate):
    id: UUID
    # Read-only mirror of the linked organization's name, so a contact list can
    # show the company without a second request. Writes go through
    # organization_id.
    organization_name: str | None = None
    # Serialised as a string, like every other amount in the API: a binary
    # double cannot hold 0.10. See formatMoney in frontend-next/src/deals.ts.
    known_day_rate: Decimal | None = None
    # Set by the keep-in-touch list's snooze and stop; a PATCH cannot change them.
    keep_in_touch_snoozed_until: date | None = None
    keep_in_touch_stopped_on: date | None = None
    created_at: datetime
    updated_at: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}  # lets Pydantic read SQLAlchemy model instances


class ContactMerge(BaseModel):
    """Which contact to fold into the one named in the path (#141).

    The path names the survivor, the body the duplicate: the contact page a
    merge is started from is the one being kept.
    """

    duplicate_id: UUID
