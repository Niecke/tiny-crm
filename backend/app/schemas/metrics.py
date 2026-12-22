"""GET /metrics/dashboard — the dashboard's numbers, one model per group.

The groups follow DASHBOARD.md. A group that cannot be computed yet is not a
field here at all, rather than an empty one: an empty `outcomes` would read as
"nothing came off", which is a different and much worse claim than "not
measured". `delivery` (F) arrives with the work it needs.

Money is `Decimal` and serialises as a string, as on `DealRead`. Every money
figure carries `open_ended`, the deals with no derivable amount, beside it.
"""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel

from app.schemas.deal import DealStage
from app.schemas.interaction import InteractionKind


class PeriodRead(BaseModel):
    """The window the period figures cover, resolved: the client asked for
    "quarter", this says which one and in which timezone."""

    kind: str
    # First day of the period.
    start: date
    # First day *after* it — half-open, like every window in the app.
    end: date
    timezone: str
    # The day the "now" figures are for.
    today: date


# --- A · What is in play -----------------------------------------------------


class MoneyByCurrency(BaseModel):
    currency: str
    count: int
    # Sum of the amounts that can be derived. Never includes `open_ended`.
    value: Decimal
    # Deals with no derivable amount (`expected_value` is null): priced by rate
    # with no volume estimate, or not priced yet. Counted, never summed as 0.
    open_ended: int


class StageMoney(MoneyByCurrency):
    stage: DealStage


class WeightedMoney(MoneyByCurrency):
    """`value` is each deal's expected value times its effective probability:
    typed on the deal, else its stage's default (#120)."""

    # Deals weighted with a probability typed on the deal.
    typed: int
    # Deals weighted with their stage's default. typed + defaulted == count.
    defaulted: int


class PipelineMetrics(BaseModel):
    """Now."""

    # Stages in play — `lead` onwards, never `draft` — in pipeline order, one
    # row per stage and currency. A stage with no deals has no row.
    by_stage: list[StageMoney]
    # Won and running: agreed and not yet delivered. One row per currency.
    committed: list[MoneyByCurrency]
    # Stages in play, every deal weighted by its probability — the typed one,
    # else the stage default, so the sum covers every open deal. One row per
    # currency.
    weighted: list[WeightedMoney]


# --- B · Is it moving --------------------------------------------------------


class OldestDeal(BaseModel):
    id: UUID
    title: str
    stage_changed_at: datetime
    days_in_stage: int


class StageVelocity(BaseModel):
    """Now, one stage in play."""

    stage: DealStage
    # Deals currently in the stage.
    count: int
    # Calendar days since each entered the stage, in the operator's timezone.
    # A median, not a mean: one deal parked for a year would drag a mean.
    median_days_in_stage: float | None
    oldest: OldestDeal


class StageEntered(BaseModel):
    """In the period: distinct deals that entered `stage`."""

    stage: DealStage
    count: int


class StageConversion(BaseModel):
    """All-time: of the deals that ever entered `stage`, how many later
    entered a stage further along the pipeline (lost does not count)."""

    stage: DealStage
    entered: int
    advanced: int


class SalesCycle(BaseModel):
    """Deals first won in the period, and the median calendar days from
    opening each to winning it. Null median when none were won."""

    deals: int
    median_days: float | None


class VelocityMetrics(BaseModel):
    # Stages in play that hold a deal, pipeline order.
    by_stage: list[StageVelocity]
    # Stages entered in the period, `draft` included — this one is the raw log.
    # A stage nobody entered has no row.
    entered: list[StageEntered]
    # Every stage in play, pipeline order, zeros included.
    conversion: list[StageConversion]
    sales_cycle: SalesCycle


# --- C · Did it come off -----------------------------------------------------


class WinRateByValue(BaseModel):
    currency: str
    # Won value over won plus lost value, 0 to 1. Open-ended deals have no
    # amount and are on neither side. Null when no decided deal has one.
    rate: float | None


class OutcomeMetrics(BaseModel):
    """In the period: deals that were decided — moved into won or into lost —
    as they stand now, with the value they have now.

    A deal decided twice counts once, by where it ended up; one reopened since
    is undecided again and in neither list. A draft that was dropped was never
    sent, so it was not lost (#255). Lost reasons and the split by source wait
    for #118.
    """

    # One row per currency; a currency with no deal on that side has no row.
    won: list[MoneyByCurrency]
    lost: list[MoneyByCurrency]
    # Won deals over won plus lost, 0 to 1, across currencies: deals can be
    # counted together where their amounts cannot be added. Null when nothing
    # was decided — no rate is not a bad rate.
    win_rate_by_count: float | None
    # One row per currency that has a decided deal.
    win_rate_by_value: list[WinRateByValue]


# --- D · What is rotting -----------------------------------------------------


class ListQuery(BaseModel):
    """The request that lists what a count counted, so a client links to it
    without re-deriving the filter.

    `field` names the list inside the response when the endpoint returns
    several, as /briefing/ does.
    """

    path: str
    params: dict[str, str] = {}
    field: str | None = None


class AttentionRow(BaseModel):
    count: int
    list: ListQuery
    # Calendar days the oldest one has waited; only where age is the point.
    oldest_days: int | None = None


class AttentionMetrics(BaseModel):
    """Now. Rows that need later work are not fields yet: lost deals due for
    a revisit (#118) and contacts awaiting a reply (#135)."""

    # In play, nothing planned, no open task. The briefing's definition.
    stalled_deals: AttentionRow
    # In play, expected close date before today.
    overdue_deals: AttentionRow
    overdue_tasks: AttentionRow
    # Planned before today, never marked as happened.
    unconfirmed_interactions: AttentionRow
    captures_waiting: AttentionRow


# --- E · Am I doing the work -------------------------------------------------


class InteractionKindCount(BaseModel):
    kind: InteractionKind
    count: int


class ActivityMetrics(BaseModel):
    """In the period. Outbound vs inbound waits for #135."""

    # Interactions that happened in the period, every kind, zeros included.
    interactions_by_kind: list[InteractionKindCount]
    deals_opened: int
    # Captures triaged in the period, by outcome.
    captures_converted: int
    captures_dismissed: int
    tasks_created: int
    # Ticked off in the period and still done. Beside `tasks_created`, so a
    # backlog that grows shows as the gap between the two.
    tasks_completed: int


# --- Trends -------------------------------------------------------------------


class WeekCount(BaseModel):
    # Monday of the ISO week, in the operator's timezone.
    start: date
    count: int
    # False for the week still running: its count is so far, not final.
    complete: bool


class TrendMetrics(BaseModel):
    """A fixed window, independent of `period`: the last ten calendar weeks (WEEKS),
    oldest first, ending with the current one. Weeks with nothing are zeros,
    so the series has no gaps a chart would have to guess about."""

    deals_opened_weekly: list[WeekCount]


# --- Outreach -----------------------------------------------------------------


class SourceCount(BaseModel):
    source: str | None
    count: int


class OutreachCounts(BaseModel):
    """What was done in one window. Planned and archived rows are not counted."""

    # First day, and the day after the last: both dates in the operator's timezone.
    start: date
    end: date
    # Letters sent: kind `letter`, outbound, done.
    letters_sent: int
    # Anything that came in, of any kind.
    inbound: int
    # Meetings and calls, not internal ones.
    conversations: int
    # Distinct deals that moved to a later pipeline stage; creating a deal and
    # losing it do not count.
    deals_moved_forward: int
    # Contacts whose first ever conversation is in the window, by the source
    # on the contact. `source` is None for those with none recorded.
    new_conversations_by_source: list[SourceCount]
    # Sequences that ended because the other side answered (#548), by the day
    # they ended.
    sequences_replied: int = 0


class Rate(BaseModel):
    """A rate with both of its counts: "25% · 3 of 12" is honest where 25% is
    not, because the counts here are small. `rate` is None, not 0, when there is
    nothing to divide by."""

    rate: float | None
    advanced: int
    out_of: int


class OutreachRates(BaseModel):
    """How far the work gets, over `start` to `end` (the last 180 days)."""

    start: date
    end: date
    # Of the letters sent, how many were answered: a later inbound interaction
    # shares a contact, organization or deal.
    letter_to_reply: Rate
    # Of the contacts who first wrote back, how many then had a conversation.
    reply_to_meeting: Rate
    # Of the contacts first spoken to, how many got an offer on a deal.
    meeting_to_offer: Rate
    # Of the deals that first reached an offer, how many were then won.
    offer_to_won: Rate


class PartnershipMetrics(BaseModel):
    """Partners as parties, not as people: the organizations of the contacts
    whose type is `partner`, a partner with no organization counting as one."""

    # Those with a conversation (not an internal note) in the last 90 days.
    active: int
    total: int


class OutreachMetrics(BaseModel):
    """Is the outreach working. Always the same fixed windows, whatever
    `period` was asked for: a week is too small a sample for a rate.

    What cannot be computed yet (LinkedIn) is not a field here, as with the
    other groups."""

    # The last complete ISO week, and the 90 days before today.
    last_week: OutreachCounts
    last_90_days: OutreachCounts
    # Proposal and negotiation as of now, per currency; never added across.
    open_offers: list[MoneyByCurrency]
    # Open tasks due before today (the briefing's "Overdue").
    overdue_tasks: int
    # Contacts due on /keep-in-touch now: the same count as that list's total.
    keep_in_touch_due: int
    # The goal is one or two active agency partnerships.
    partnerships: PartnershipMetrics
    # Sequence steps whose task is due before next Monday, overdue ones
    # included (#548).
    sequence_steps_due: int = 0
    rates: OutreachRates


class DashboardMetrics(BaseModel):
    period: PeriodRead
    pipeline: PipelineMetrics
    velocity: VelocityMetrics
    outcomes: OutcomeMetrics
    attention: AttentionMetrics
    activity: ActivityMetrics
    trends: TrendMetrics
    outreach: OutreachMetrics
