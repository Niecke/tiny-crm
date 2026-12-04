from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from app.schemas.common import Currency, Money, VersionedUpdate

DealStage = Literal[
    # Being prepared: researched and written, not sent. Moving it to `lead` is
    # what says the letter is out.
    "draft",
    "lead",
    "qualified",
    "proposal",
    "negotiation",
    # Winning starts the work rather than ending the deal, so there is somewhere
    # for a running engagement to sit instead of dropping off the board.
    "won",
    "running",
    "completed",
    "lost",
]

# How a deal is priced. A fixed-price bid has a contract sum; an engagement
# billed per hour worked has a rate and possibly no end at all.
DealValueType = Literal["fixed", "rate_based", "retainer"]
RateUnit = Literal["hour", "day", "week", "month"]

# A direct deal, or a public tender (#129). The tender fields below are only
# valid on a tender; the router refuses them on a direct deal.
DealKind = Literal["direct", "tender"]
# What is being bought. Labour leasing (Arbeitskräfteüberlassung) is its own
# kind because it changes who may bid at all.
CpvType = Literal["service", "supply", "labour_leasing"]
# The award procedure, as a closed set; `other` keeps an unusual one from being
# refused rather than forced into the wrong name.
TenderProcedure = Literal[
    "open",
    "restricted",
    "negotiated",
    "direct_award",
    "competitive_dialogue",
    "framework_call_off",
    "other",
]
# The bid/no-bid verdict: bid alone, bid only as part of a consortium, or not.
TenderFit = Literal["solo", "consortium_only", "no"]

# Why the verdict went the way it did. "One sentence" in spirit; enforced as
# not blank and not an essay.
FIT_REASON_MAX_LENGTH = 500
FitReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=FIT_REASON_MAX_LENGTH)
]

# What the list is being asked for. Coarser than `stage`, and the questions the
# UI actually asks: what am I competing for, what is on my plate, what came off,
# what is done with.
DealStatus = Literal["open", "active", "won", "finished"]

# How the list is ordered. Expected close date is the working order; stage age
# puts the deals that have sat longest in their current stage first.
DealSort = Literal["expected_close_date", "stage_changed_at"]

# Currency and Money live in schemas/common.py: a contact's known day rate is
# the same kind of number as a deal's rate, and two definitions would drift.

# Hours or days, so 12 digits is already absurd headroom.
Volume = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]

Probability = Annotated[int, Field(ge=0, le=100)]


class DealValueFields(BaseModel):
    """The pricing half of a deal, shared by create and update.

    Which of these may be set depends on `value_type`; the router refuses the
    combinations that contradict each other, so a row can never claim to be
    both a fixed bid and a day rate.
    """

    value_type: DealValueType = "fixed"
    # value_type == "fixed": the contract sum.
    fixed_value: Money | None = None
    # value_type == "rate_based" or "retainer".
    rate: Money | None = None
    rate_unit: RateUnit | None = None
    # A planning figure, not a cap. None means genuinely open-ended, which is
    # why `expected_value` comes back null rather than zero.
    estimated_volume: Volume | None = None
    volume_unit: RateUnit | None = None


class DealTenderFields(BaseModel):
    """The public-tender half of a deal, shared by create and update.

    Everything but `deal_kind` must stay null on a direct deal, and `fit` and
    `fit_reason` come as a pair; the router checks both against the row as it
    will be saved, as it does for the pricing fields.
    """

    deal_kind: DealKind = "direct"
    cpv_type: CpvType | None = None
    procedure: TenderProcedure | None = None
    # When the bid has to be in — a moment, with its time of day.
    submission_deadline: datetime | None = None
    # None is "not known yet", not "no".
    sme_suitable: bool | None = None
    # Whether a consortium (ARGE) may bid.
    consortium_allowed: bool | None = None
    multi_role: bool | None = None
    fit: TenderFit | None = None
    # Required whenever `fit` is set.
    fit_reason: FitReason | None = None


class DealCreate(DealValueFields, DealTenderFields):
    title: str
    currency: Currency = "EUR"
    stage: DealStage = "lead"
    expected_close_date: date | None = None
    probability: Probability | None = None
    # Rejected unless the deal is actually lost — see apply_stage in the router.
    lost_reason: str | None = None
    notes: str | None = None
    # Both optional: an inbound enquiry is a deal before it is a person, and a
    # tender is a deal with a contracting authority and no named contact yet.
    contact_id: UUID | None = None
    organization_id: UUID | None = None


# PATCH uses the same fields but all optional — only sent fields are updated
class DealUpdate(VersionedUpdate):
    title: str | None = None
    value_type: DealValueType | None = None
    fixed_value: Money | None = None
    rate: Money | None = None
    rate_unit: RateUnit | None = None
    estimated_volume: Volume | None = None
    volume_unit: RateUnit | None = None
    currency: Currency | None = None
    stage: DealStage | None = None
    expected_close_date: date | None = None
    probability: Probability | None = None
    lost_reason: str | None = None
    notes: str | None = None
    contact_id: UUID | None = None
    organization_id: UUID | None = None
    deal_kind: DealKind | None = None
    cpv_type: CpvType | None = None
    procedure: TenderProcedure | None = None
    submission_deadline: datetime | None = None
    sme_suitable: bool | None = None
    consortium_allowed: bool | None = None
    multi_role: bool | None = None
    fit: TenderFit | None = None
    fit_reason: FitReason | None = None


class DealStageChange(BaseModel):
    """Body of POST /deals/{id}/stage — the one move the pipeline is made of."""

    stage: DealStage
    # Sent with a move to "lost". Optional on purpose: requiring it would stall
    # a kanban drag behind a dialog, and an unexplained loss still beats a deal
    # left sitting in "negotiation" forever.
    lost_reason: str | None = None


class DealRead(BaseModel):
    id: UUID
    title: str

    value_type: DealValueType
    fixed_value: Decimal | None
    rate: Decimal | None
    rate_unit: RateUnit | None
    estimated_volume: Decimal | None
    volume_unit: RateUnit | None
    # Generated by the database: fixed_value, or rate × estimated_volume when
    # the two units agree. Null means no total can be derived — never zero.
    expected_value: Decimal | None
    # True when it is rate-priced with no volume estimate. A pipeline total has
    # to count these separately rather than adding them as nothing.
    is_open_ended: bool
    currency: str

    stage: DealStage
    expected_close_date: date | None
    probability: int | None
    lost_reason: str | None
    closed_at: datetime | None
    # When the deal entered its current stage. Deals that existed before this
    # was recorded carry their creation time — a floor, not the real move.
    stage_changed_at: datetime
    notes: str | None

    contact_id: UUID | None
    organization_id: UUID | None
    # Denormalised so a list row shows who the deal is with, without a request
    # per row — same reasoning as ContactRead.organization_name.
    contact_name: str | None
    organization_name: str | None

    # `direct`, or `tender` — then organization is the contracting authority.
    deal_kind: DealKind
    cpv_type: CpvType | None
    procedure: TenderProcedure | None
    submission_deadline: datetime | None
    sme_suitable: bool | None
    consortium_allowed: bool | None
    multi_role: bool | None
    fit: TenderFit | None
    fit_reason: str | None

    # All derived from the stage rather than stored, so none of them can
    # disagree with it.
    is_open: bool
    is_won: bool
    is_active: bool
    # An open task, or an interaction planned from now on, linked to this deal.
    # Computed on every read, never stored, so completing a task elsewhere can
    # never leave it saying yes. False on an open deal is the one to look at.
    has_next_step: bool

    created_at: datetime
    updated_at: datetime
    # Set once the record has been archived: out of every list, read-only, and
    # still reachable by its id. NULL for everything in use.
    archived_at: datetime | None = None
    # Goes up by one on every save. Send it back on PATCH to have the save
    # refused if someone else saved first; see VersionedUpdate.
    version: int

    model_config = {"from_attributes": True}
