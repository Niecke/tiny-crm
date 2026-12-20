from datetime import date, datetime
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

from app.leads import block_expires_on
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


class LeadPromote(BaseModel):
    # Left out, the deal is named after the company.
    deal_title: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
        | None
    ) = None
    # Left out, a new organization is created from the candidate.
    organization_id: UUID | None = None


class LeadPromoteResult(BaseModel):
    lead: LeadCandidateRead
    deal: DealRead


class LeadOrganizationMatch(BaseModel):
    id: UUID
    name: str
    domain: str | None
    do_not_contact: bool

    model_config = ConfigDict(from_attributes=True)
