from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    field_validator,
)

from app.lead_privacy import redact_person_names
from app.leads import block_expires_on, normalize_fn
from app.schemas.deal import DealRead

LeadVerdict = Literal["hot", "warm", "watch", "not_a_fit"]
LeadCategory = Literal["client", "partner"]
LeadStatus = Literal["checked", "contacted", "dnc"]
LeadBlockReason = Literal["objection", "deleted", "other"]


class LeadCandidateRead(BaseModel):
    id: UUID
    company_name: str
    address: str | None
    postal_code: str | None
    city: str | None
    industry: str | None
    firmenbuch_number: str | None
    domain: str | None
    source: str
    source_url: str | None
    collected_on: date
    score: int | None = Field(ge=0, le=10)
    verdict: LeadVerdict | None
    category: LeadCategory | None
    entry_angle: str | None
    status: LeadStatus
    contacted_at: datetime | None
    dnc_at: datetime | None
    dnc_note: str | None
    promoted_organization_id: UUID | None
    # Denormalised so a list row shows the company without a request per row.
    organization_name: str | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LeadDeal(BaseModel):
    """The deal a linked lead is being worked on in."""

    id: UUID
    title: str
    stage: str


class LeadRead(LeadCandidateRead):
    """A lead as the lists and the lead page show it: with the current deal of
    its organization and the day of the last activity there."""

    open_deal: LeadDeal | None = None
    last_activity_on: date | None = None


class LeadBlockRead(BaseModel):
    id: UUID
    name_key: str
    company_name: str
    reason: LeadBlockReason
    blocked_at: datetime
    note: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def expires_on(self) -> date:
        """The day the block, and the record of the company, is deleted."""
        return block_expires_on(self.blocked_at)


class LeadBlockCreate(BaseModel):
    company_name: str = Field(max_length=300)
    reason: LeadBlockReason = "objection"
    blocked_on: date = Field(default_factory=date.today)
    note: str | None = Field(default=None, max_length=2000)

    @field_validator("company_name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("company_name must not be empty")
        return value

    @field_validator("blocked_on")
    @classmethod
    def _not_in_the_future(cls, value: date) -> date:
        if value > date.today():
            raise ValueError("blocked_on must not be in the future")
        return value

    @field_validator("note")
    @classmethod
    def _note_blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class LeadCandidateCreate(BaseModel):
    """A lead candidate as an agent proposes it (#533).

    No status, contact or promotion fields: an approved candidate always starts
    as `checked`. Source and collection date are required (GDPR Art. 14).
    """

    company_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
    ]
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    collected_on: date
    address: str | None = Field(default=None, max_length=300)
    postal_code: str | None = Field(default=None, max_length=20)
    city: str | None = Field(default=None, max_length=200)
    industry: str | None = Field(default=None, max_length=200)
    firmenbuch_number: str | None = Field(default=None, max_length=50)
    domain: str | None = Field(default=None, max_length=300)
    source_url: str | None = Field(default=None, max_length=2000)
    score: int | None = Field(default=None, ge=0, le=10)
    verdict: LeadVerdict | None = None
    category: LeadCategory | None = None
    entry_angle: str | None = Field(default=None, max_length=50000)

    @field_validator("collected_on")
    @classmethod
    def _not_in_the_future(cls, value: date) -> date:
        # Tomorrow in UTC is today somewhere east of it.
        if value > datetime.now(UTC).date() + timedelta(days=1):
            raise ValueError("collected_on must not be in the future")
        return value

    @field_validator("source_url")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is not None and not value.lower().startswith(("http://", "https://")):
            raise ValueError("source_url must start with http:// or https://")
        return value

    @field_validator("firmenbuch_number")
    @classmethod
    def _firmenbuch(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = normalize_fn(value)
        if normalized is None:
            raise ValueError("firmenbuch_number is not a Firmenbuch number (e.g. FN 299732 h)")
        return normalized

    @field_validator("entry_angle")
    @classmethod
    def _no_person_names(cls, value: str | None) -> str | None:
        # Until a letter goes out the people behind a company have not been
        # informed (GDPR.md), so the report is stored without their names.
        value = (value or "").strip() or None
        return redact_person_names(value)[0] if value else None

    @field_validator("address", "postal_code", "city", "industry", "domain")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class LeadPromote(BaseModel):
    # Left out, the deal is named after the company.
    deal_title: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
        | None
    ) = None
    # Left out, a new organization is created from the candidate.
    organization_id: UUID | None = None
    # Left out, no sequence starts on the new deal (#548).
    sequence_template_id: UUID | None = None


class LeadLink(BaseModel):
    organization_id: UUID


class LeadPromoteResult(BaseModel):
    lead: LeadCandidateRead
    deal: DealRead


class LeadOrganizationMatch(BaseModel):
    id: UUID
    name: str
    domain: str | None
    do_not_contact: bool
    matched_by: list[Literal["firmenbuch", "name", "domain"]]

    model_config = ConfigDict(from_attributes=True)
