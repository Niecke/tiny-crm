from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from app.schemas.common import Currency, Money, UtcDefaultDatetime, VersionedUpdate
from app.schemas.contact import ContactSource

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

# Why a deal was lost, as a closed set so "why do deals die" is a GROUP BY
# (#118). Sits next to the free-text lost_reason, which keeps the detail.
# A String column constrained here rather than a Postgres enum, like `stage`:
# adding a value must never become an ALTER TYPE.
LostCategory = Literal["price", "timing", "scope", "competitor", "no_response", "other"]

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
# puts the deals that have sat longest in their current stage first; open first
# reads as a customer's history, open, then won, then lost (#691).
DealSort = Literal["expected_close_date", "stage_changed_at", "open_first"]

# Currency and Money live in schemas/common.py: a contact's known day rate is
# the same kind of number as a deal's rate, and two definitions would drift.

# Hours or days, so 12 digits is already absurd headroom.
Volume = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]

Probability = Annotated[int, Field(ge=0, le=100)]

# The stages a default probability can be set for: the ones in play
# (IN_PLAY_STAGES). A draft has not been sent, so nobody can win it yet, and a
# decided deal is pinned to 100 or 0.
InPlayStage = Literal["lead", "qualified", "proposal", "negotiation"]

# Where a deal's effective probability came from: typed on the deal itself,
# or the default for its stage.
ProbabilitySource = Literal["typed", "stage_default"]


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
    submission_deadline: UtcDefaultDatetime | None = None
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
    # Same rule as lost_reason: only with stage "lost".
    lost_category: LostCategory | None = None
    # When to look at a lost deal again; the briefing lists it from that day.
    revisit_at: date | None = None
    # Where the deal came from, same set as Contact.source. Left out, it is
    # taken from the contact (see apply_create), so nobody is asked twice.
    source: ContactSource | None = None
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
    lost_category: LostCategory | None = None
    revisit_at: date | None = None
    source: ContactSource | None = None
    notes: str | None = None
    contact_id: UUID | None = None
    organization_id: UUID | None = None
    deal_kind: DealKind | None = None
    cpv_type: CpvType | None = None
    procedure: TenderProcedure | None = None
    submission_deadline: UtcDefaultDatetime | None = None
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
    # left sitting in "negotiation" forever. The same goes for the category
    # and the revisit date.
    lost_reason: str | None = None
    lost_category: LostCategory | None = None
    revisit_at: date | None = None
    # Open tasks of the deal to complete in the same transaction, offered with a
    # move to "won" or "lost" (#696).
    complete_task_ids: list[UUID] | None = Field(default=None, max_length=200)


class StageProbabilityRead(BaseModel):
    """The default probability for one stage in play."""

    stage: InPlayStage
    probability: int
    # True while the operator has not set one: the value recorded in the repo.
    is_default: bool
    # The value recorded in the repo, so a form can show what it started from.
    repo_default: int


class StageProbabilityUpdate(BaseModel):
    """One entry of PUT /deals/stage-probabilities. Stages left out keep theirs."""

    stage: InPlayStage
    probability: Probability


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
    # What was typed on the deal; null when nobody did.
    probability: int | None
    # What a weighted figure uses: the typed value, else the stage's default
    # (#120). Null for a stage without a default — a draft, or an old decided
    # deal from before won and lost were pinned to 100 and 0.
    effective_probability: int | None = None
    probability_source: ProbabilitySource | None = None
    lost_reason: str | None
    lost_category: LostCategory | None
    revisit_at: date | None
    source: ContactSource | None
    closed_at: datetime | None
    # When the deal entered its current stage. Deals that existed before this
    # was recorded carry their creation time — a floor, not the real move.
    stage_changed_at: datetime
    notes: str | None
    # Set once retention removed the personal data; the deal is read-only then.
    anonymized_at: datetime | None

    contact_id: UUID | None
    organization_id: UUID | None
    # Denormalised so a list row shows who the deal is with, without a request
    # per row — same reasoning as ContactRead.organization_name.
    contact_name: str | None
    organization_name: str | None
    # The live (not archived) projects this deal paid for; [] when none.
    project_ids: list[UUID]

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
