from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
