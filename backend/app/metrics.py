"""The dashboard's numbers (#138, DASHBOARD.md): one grouped query per metric.

Everything here aggregates in SQL — no metric loads rows into Python to count
them. Each function takes the user's id and returns plain response models, so
the router only resolves the period and assembles the groups.

The rules from DASHBOARD.md that shape every function:

1. *Open-ended deals are not zero.* A money figure is always a pair: the sum of
   the amounts that can be derived, and how many deals have none
   (`expected_value IS NULL`).
2. *Currencies are never added.* Every money aggregate groups by currency.
3. *Decimal all the way.* Sums come back as `Decimal` and serialise as strings.
4. *"This week" is local.* Periods are built from the briefing's `DayWindow`.

Plus `user_id` on every query. There is one operator, so a missing filter
would never be noticed in use; tests/test_metrics.py proves it with a second
user's rows.

A draft is not in play (#255): the pipeline, its velocity and what needs
attention all start counting at `lead`, when the letter has gone out. Only the
activity group counts a draft, because preparing one is work done.

A weighted figure uses each deal's effective probability: the one typed on
it, else its stage's default (#120), so it covers every deal in play.

And nothing archived is counted, in any number (#140). Every figure links to
the list behind it, and no list shows an archived row; a won deal that was
archived leaves the conversion rate until it is restored.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal, get_args
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import (
    ColumnElement,
    Date,
    Integer,
    and_,
    case,
    cast,
    distinct,
    exists,
    func,
    literal,
    or_,
    select,
    type_coerce,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.archive import live
from app.briefing import DayWindow, briefing_queries
from app.db import count_rows
from app.keep_in_touch import due_contacts, happened
from app.models import Contact, Deal, DealStageEvent, Interaction, Project, Task
from app.models.attention import (
    QUIET_DAYS,
    REPLY_DAYS,
    UNTOUCHED_DAYS,
    awaiting_reply,
    quiet_project,
    running_on,
    untouched,
    window_start,
)
from app.models.deal import (
    DECIDED_STAGES,
    IN_PLAY_STAGES,
    OPEN_STAGES,
    WON_STAGES,
    overdue_on,
)
from app.models.interaction import (
    interaction_contacts,
    interaction_deals,
    interaction_organizations,
)
from app.models.sequence import SequenceEnrollment, SequenceEnrollmentStep
from app.schemas.interaction import InteractionDirection, InteractionKind
from app.schemas.metrics import (
    ActivityMetrics,
    AttentionMetrics,
    AttentionRow,
    CurrencyForecast,
    DeliveryMetrics,
    ForecastBucket,
    InteractionDirectionCount,
    InteractionKindCount,
    ListQuery,
    LostReasonCount,
    MoneyByCurrency,
    OldestDeal,
    OutcomeMetrics,
    OutreachCounts,
    OutreachMetrics,
    OutreachRates,
    PartnershipMetrics,
    PipelineMetrics,
    ProjectMoney,
    Rate,
    SalesCycle,
    SourceCount,
    SourceOutcome,
    StageConversion,
    StageEntered,
    StageMoney,
    StageVelocity,
    TrendMetrics,
    VelocityMetrics,
    WeekCount,
    WeightedMoney,
    WinRateByValue,
)
from app.stage_probabilities import effective_probability_sql

PeriodKind = Literal["week", "month", "quarter", "year"]

# The order deals move through when things go well. `lost` is not on it: a
# deal that went from proposal to lost did not advance.
PIPELINE = OPEN_STAGES + WON_STAGES

# Committed but not delivered: agreed, and the work not finished.
COMMITTED_STAGES = ("won", "running")

CENT = Decimal("0.01")

# The forecast's month buckets: the current calendar month and the five after it.
FORECAST_MONTHS = 6


def _first_of_month(day: date, months_ahead: int = 0) -> date:
    index = day.year * 12 + (day.month - 1) + months_ahead
    return date(index // 12, index % 12 + 1, 1)


@dataclass(frozen=True)
class Period:
    """A calendar week, month, quarter or year in the operator's timezone.

    The one containing today, half-open like `DayWindow`: `start` is local
    midnight on the first day, `end` local midnight on the first day after.
    Both come from `DayWindow`, so a period starts exactly where the briefing
    says that day starts — across a DST switch included.
    """

    kind: PeriodKind
    first: date
    # The first day *after* the period; `end` is its local midnight.
    after: date
    start: datetime
    end: datetime
    # Today, for the "now" metrics that sit beside the period ones.
    day: DayWindow

    @classmethod
    def containing(cls, kind: PeriodKind, now: datetime, tz: ZoneInfo) -> Period:
        day = DayWindow.containing(now, tz)
        today = day.today
        if kind == "week":
            # ISO weeks: Monday first, as a European calendar has it.
            first = today - timedelta(days=today.weekday())
            after = first + timedelta(days=7)
        elif kind == "month":
            first = _first_of_month(today)
            after = _first_of_month(today, 1)
        elif kind == "quarter":
            first = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
            after = _first_of_month(first, 3)
        else:
            first = date(today.year, 1, 1)
            after = date(today.year + 1, 1, 1)
        return cls(
            kind=kind,
            first=first,
            after=after,
            start=_day(first, tz).start,
            end=_day(after, tz).start,
            day=day,
        )

    @property
    def tz(self) -> ZoneInfo:
        return self.day.tz

    def contains(self, column: Any) -> ColumnElement[bool]:
        return and_(column >= self.start, column < self.end)


def _day(on: date, tz: ZoneInfo) -> DayWindow:
    # Noon is inside the day on every calendar, DST switches included, so the
    # window built around it is that day's.
    return DayWindow.containing(datetime.combine(on, time(12), tzinfo=tz), tz)


def _local_date(column: Any, tz: ZoneInfo) -> ColumnElement[date]:
    """The calendar day `column` falls on in `tz` — what `DayWindow.days_late`
    compares, done in SQL."""
    return cast(func.timezone(tz.key, column), Date)


def _days_since(column: Any, day: DayWindow) -> ColumnElement[int]:
    """Whole calendar days from `column` to today, as `DayWindow.days_late`."""
    # date - date is an integer in Postgres; SQLAlchemy types it as a date.
    return type_coerce(literal(day.today, Date) - _local_date(column, day.tz), Integer)


def _money(value: Decimal | None) -> Decimal:
    # SUM over nothing but open-ended deals is NULL; the pair then reads
    # "0.00, n open-ended", which is the honest version of that.
    return (value or Decimal(0)).quantize(CENT)


def _median(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _stage_rank(column: Any) -> ColumnElement[int]:
    """Position in PIPELINE; NULL for `lost`, so it never counts as ahead."""
    return case({stage: i for i, stage in enumerate(PIPELINE)}, value=column)


# --- A · What is in play -----------------------------------------------------


async def pipeline_metrics(session: AsyncSession, user_id: UUID, day: DayWindow) -> PipelineMetrics:
    def money_query(*group: Any) -> Any:
        return (
            select(
                *group,
                Deal.currency,
                func.count(),
                func.sum(Deal.expected_value),
                func.count().filter(Deal.expected_value.is_(None)),
            )
            .where(Deal.user_id == user_id, live(Deal))
            .group_by(*group, Deal.currency)
        )

    by_stage = await session.execute(money_query(Deal.stage).where(Deal.stage.in_(IN_PLAY_STAGES)))
    committed = await session.execute(money_query().where(Deal.stage.in_(COMMITTED_STAGES)))

    # Every deal in play has an effective probability, so this covers them
    # all; `typed` and `defaulted` say which ones carry an estimate of their own.
    effective = effective_probability_sql(user_id)
    weighted = await session.execute(
        select(
            Deal.currency,
            func.count(),
            func.sum(Deal.expected_value * effective / 100),
            func.count().filter(Deal.expected_value.is_(None)),
            func.count().filter(Deal.probability.is_not(None)),
            func.count().filter(Deal.probability.is_(None)),
        )
        .where(Deal.user_id == user_id, live(Deal), Deal.stage.in_(IN_PLAY_STAGES))
        .group_by(Deal.currency)
        .order_by(Deal.currency)
    )

    stages = [
        StageMoney(stage=stage, currency=currency, count=n, value=_money(total), open_ended=oe)
        for stage, currency, n, total, oe in by_stage
    ]
    stages.sort(key=lambda s: (IN_PLAY_STAGES.index(s.stage), s.currency))
    return PipelineMetrics(
        by_stage=stages,
        committed=sorted(
            (
                MoneyByCurrency(currency=currency, count=n, value=_money(total), open_ended=oe)
                for currency, n, total, oe in committed
            ),
            key=lambda m: m.currency,
        ),
        weighted=[
            WeightedMoney(
                currency=currency,
                count=n,
                value=_money(total),
                open_ended=oe,
                typed=typed,
                defaulted=defaulted,
            )
            for currency, n, total, oe, typed, defaulted in weighted
        ],
        forecast=await _forecast(session, user_id, day),
    )


async def _forecast(session: AsyncSession, user_id: UUID, day: DayWindow) -> list[CurrencyForecast]:
    """The deals in play by when they are expected to close, per currency.

    Every deal is in exactly one bucket, so the buckets add up to `by_stage`.
    """
    closes = Deal.expected_close_date
    # The order matters: each branch only sees what the ones above let through.
    kind = case(
        (closes.is_(None), "no_date"),
        (overdue_on(day.today), "overdue"),
        (closes >= _first_of_month(day.today, FORECAST_MONTHS), "later"),
        else_="month",
    )
    month = case((kind == "month", cast(func.date_trunc("month", closes), Date)))
    rows = await session.execute(
        select(
            kind,
            month,
            Deal.currency,
            func.count(),
            func.sum(Deal.expected_value),
            func.count().filter(Deal.expected_value.is_(None)),
            func.sum(Deal.expected_value * effective_probability_sql(user_id) / 100),
        )
        .where(Deal.user_id == user_id, live(Deal), Deal.stage.in_(IN_PLAY_STAGES))
        .group_by(kind, month, Deal.currency)
    )
    found = {
        (currency, bucket, first): (n, total, oe, weighted)
        for bucket, first, currency, n, total, oe, weighted in rows
    }

    slots: list[tuple[Literal["overdue", "month", "later", "no_date"], date | None]] = [
        ("overdue", None),
        *(("month", _first_of_month(day.today, n)) for n in range(FORECAST_MONTHS)),
        ("later", None),
        ("no_date", None),
    ]

    def bucket(currency: str, kind: Any, first: date | None) -> ForecastBucket:
        n, total, oe, weighted = found.get((currency, kind, first), (0, None, 0, None))
        return ForecastBucket(
            kind=kind,
            month=first,
            count=n,
            value=_money(total),
            open_ended=oe,
            weighted=_money(weighted),
        )

    return [
        CurrencyForecast(currency=currency, buckets=[bucket(currency, *slot) for slot in slots])
        for currency in sorted({currency for currency, _, _ in found})
    ]


# --- B · Is it moving --------------------------------------------------------


async def velocity_metrics(session: AsyncSession, user_id: UUID, period: Period) -> VelocityMetrics:
    day = period.day
    open_deals = Deal.user_id == user_id, Deal.stage.in_(IN_PLAY_STAGES), live(Deal)

    in_stage = _days_since(Deal.stage_changed_at, day)
    medians = await session.execute(
        select(
            Deal.stage,
            func.count(),
            func.percentile_cont(0.5).within_group(in_stage),
        )
        .where(*open_deals)
        .group_by(Deal.stage)
    )
    # One row per stage: the deal that has sat in it longest.
    oldest = await session.execute(
        select(Deal.stage, Deal.id, Deal.title, Deal.stage_changed_at, in_stage)
        .where(*open_deals)
        .distinct(Deal.stage)
        .order_by(Deal.stage, Deal.stage_changed_at.asc(), Deal.id.asc())
    )
    oldest_by_stage = {
        stage: OldestDeal(id=id_, title=title, stage_changed_at=at, days_in_stage=days)
        for stage, id_, title, at, days in oldest
    }
    by_stage = [
        StageVelocity(
            stage=stage,
            count=n,
            median_days_in_stage=_median(median),
            oldest=oldest_by_stage[stage],
        )
        for stage, n, median in medians
    ]
    by_stage.sort(key=lambda s: IN_PLAY_STAGES.index(s.stage))

    # Distinct deals, not events: a deal moved back into proposal and forward
    # again entered proposal once as far as throughput is concerned.
    entered = await session.execute(
        select(DealStageEvent.to_stage, func.count(distinct(DealStageEvent.deal_id)))
        .join(Deal, Deal.id == DealStageEvent.deal_id)
        .where(Deal.user_id == user_id, live(Deal), period.contains(DealStageEvent.changed_at))
        .group_by(DealStageEvent.to_stage)
    )
    entered_rows = [StageEntered(stage=stage, count=n) for stage, n in entered]
    stage_order = (*PIPELINE, "lost")
    entered_rows.sort(key=lambda s: stage_order.index(s.stage))

    return VelocityMetrics(
        by_stage=by_stage,
        entered=entered_rows,
        conversion=await _conversion(session, user_id),
        sales_cycle=await _sales_cycle(session, user_id, period),
    )


async def _conversion(session: AsyncSession, user_id: UUID) -> list[StageConversion]:
    """Of the deals that ever entered each stage in play, how many went further.

    "Further" is any later stage on PIPELINE entered after it, so a deal that
    skipped from qualified straight to negotiation still advanced out of
    qualified. Moving to `lost` is not advancing.

    All-time rather than per period: a deal that entered proposal last week has
    not had the chance to move on, and a weekly rate would mostly measure that.
    It does count from when the stage log started (#115) — deals older than
    the log enter it at their first move.
    """
    firsts = (
        select(
            DealStageEvent.deal_id.label("deal_id"),
            DealStageEvent.to_stage.label("stage"),
            func.min(DealStageEvent.changed_at).label("at"),
        )
        .join(Deal, Deal.id == DealStageEvent.deal_id)
        .where(Deal.user_id == user_id, live(Deal))
        .group_by(DealStageEvent.deal_id, DealStageEvent.to_stage)
        .subquery()
    )
    entry = firsts.alias("entry")
    later = firsts.alias("later")
    rows = await session.execute(
        select(
            entry.c.stage,
            func.count(distinct(entry.c.deal_id)),
            func.count(distinct(later.c.deal_id)),
        )
        .select_from(entry)
        .outerjoin(
            later,
            and_(
                later.c.deal_id == entry.c.deal_id,
                _stage_rank(later.c.stage) > _stage_rank(entry.c.stage),
                later.c.at > entry.c.at,
            ),
        )
        .where(entry.c.stage.in_(IN_PLAY_STAGES))
        .group_by(entry.c.stage)
    )
    found = {stage: (n, advanced) for stage, n, advanced in rows}
    return [
        StageConversion(
            stage=stage,
            entered=found.get(stage, (0, 0))[0],
            advanced=found.get(stage, (0, 0))[1],
        )
        for stage in IN_PLAY_STAGES
    ]


async def _sales_cycle(session: AsyncSession, user_id: UUID, period: Period) -> SalesCycle:
    """Calendar days from opening a deal to first winning it, for the deals
    first won in this period.

    Opened is `Deal.created_at`, not the first logged event: deals older than
    the stage log have no creation event, and counting from their first move
    would make every one of them look fast.
    """
    won_at = func.min(DealStageEvent.changed_at).filter(DealStageEvent.to_stage.in_(WON_STAGES))
    per_deal = (
        select(Deal.created_at.label("opened"), won_at.label("won"))
        .join(DealStageEvent, DealStageEvent.deal_id == Deal.id)
        .where(Deal.user_id == user_id, live(Deal))
        .group_by(Deal.id, Deal.created_at)
        .subquery()
    )
    days = _local_date(per_deal.c.won, period.tz) - _local_date(per_deal.c.opened, period.tz)
    n, median = (
        await session.execute(
            select(func.count(), func.percentile_cont(0.5).within_group(days)).where(
                period.contains(per_deal.c.won)
            )
        )
    ).one()
    return SalesCycle(deals=n, median_days=_median(median))


# --- C · Did it come off -----------------------------------------------------


def _rate(won: Decimal | int, lost: Decimal | int) -> float | None:
    """Won over won plus lost. None, not 0, when there is nothing to divide by."""
    total = won + lost
    return round(float(won / total), 3) if total else None


async def outcome_metrics(session: AsyncSession, user_id: UUID, period: Period) -> OutcomeMetrics:
    """Deals decided in the period, by how they stand now.

    Decided is read from the stage log, not from `closed_at`, which moves when
    a lost deal is won after all. A deal was decided when it crossed into the
    won stages from outside them — won to running is the same decision, not a
    second one — or moved to lost. Dropping a draft is not losing: the letter
    was never sent, so nobody turned it down (#255).

    Which side a deal is on is its stage today. One lost in March and won in
    May is a win for the year and for May; one that was reopened and is back
    in the pipeline is on neither side, until it is decided again.
    """
    won = and_(
        DealStageEvent.to_stage.in_(WON_STAGES),
        or_(DealStageEvent.from_stage.is_(None), DealStageEvent.from_stage.not_in(WON_STAGES)),
    )
    lost = and_(
        DealStageEvent.to_stage == "lost",
        DealStageEvent.from_stage.is_distinct_from("draft"),
    )
    decided = select(DealStageEvent.deal_id).where(
        period.contains(DealStageEvent.changed_at), or_(won, lost)
    )
    is_won = Deal.stage.in_(WON_STAGES)
    # Shared by the three queries below, so they all cover the same deals.
    in_period = (
        Deal.user_id == user_id,
        live(Deal),
        Deal.stage.in_(DECIDED_STAGES),
        Deal.id.in_(decided),
    )
    rows = (
        await session.execute(
            select(
                is_won,
                Deal.currency,
                func.count(),
                func.sum(Deal.expected_value),
                func.count().filter(Deal.expected_value.is_(None)),
            )
            .where(*in_period)
            .group_by(is_won, Deal.currency)
            .order_by(Deal.currency)
        )
    ).all()

    def side(won_side: bool) -> list[MoneyByCurrency]:
        return [
            MoneyByCurrency(currency=currency, count=n, value=_money(total), open_ended=oe)
            for deal_won, currency, n, total, oe in rows
            if deal_won is won_side
        ]

    won_rows, lost_rows = side(True), side(False)
    won_value = {m.currency: m.value for m in won_rows}
    lost_value = {m.currency: m.value for m in lost_rows}
    return OutcomeMetrics(
        won=won_rows,
        lost=lost_rows,
        win_rate_by_count=_rate(sum(m.count for m in won_rows), sum(m.count for m in lost_rows)),
        win_rate_by_value=[
            WinRateByValue(
                currency=currency,
                rate=_rate(
                    won_value.get(currency, Decimal(0)), lost_value.get(currency, Decimal(0))
                ),
            )
            for currency in sorted(won_value.keys() | lost_value.keys())
        ],
        lost_reasons=await _lost_reasons(session, *in_period),
        by_source=await _by_source(session, *in_period),
    )


async def _lost_reasons(
    session: AsyncSession, *decided: ColumnElement[bool]
) -> list[LostReasonCount]:
    rows = await session.execute(
        select(Deal.lost_category, func.count())
        .where(*decided, Deal.stage == "lost")
        .group_by(Deal.lost_category)
        .order_by(Deal.lost_category.is_(None), func.count().desc(), Deal.lost_category)
    )
    return [LostReasonCount(category=category, count=n) for category, n in rows]


async def _by_source(session: AsyncSession, *decided: ColumnElement[bool]) -> list[SourceOutcome]:
    is_won = Deal.stage.in_(WON_STAGES)
    rows = await session.execute(
        select(
            Deal.source,
            is_won,
            Deal.currency,
            func.count(),
            func.sum(Deal.expected_value),
            func.count().filter(Deal.expected_value.is_(None)),
        )
        .where(*decided)
        .group_by(Deal.source, is_won, Deal.currency)
        .order_by(Deal.currency)
    )
    won: dict[str | None, int] = {}
    lost: dict[str | None, int] = {}
    value: dict[str | None, list[MoneyByCurrency]] = {}
    for source, deal_won, currency, n, total, oe in rows:
        side = won if deal_won else lost
        side[source] = side.get(source, 0) + n
        if deal_won:
            value.setdefault(source, []).append(
                MoneyByCurrency(currency=currency, count=n, value=_money(total), open_ended=oe)
            )
    # Most wins first, then by name; the deals with no source last.
    sources = sorted(
        won.keys() | lost.keys(),
        key=lambda s: (s is None, -won.get(s, 0), s or ""),
    )
    return [
        SourceOutcome(
            source=source,
            won=won.get(source, 0),
            lost=lost.get(source, 0),
            win_rate=_rate(won.get(source, 0), lost.get(source, 0)),
            won_value=value.get(source, []),
        )
        for source in sources
    ]


# --- D · What is rotting -----------------------------------------------------


async def attention_metrics(
    session: AsyncSession, user_id: UUID, period: Period, now: datetime
) -> AttentionMetrics:
    """Counts of what needs attention today, each with the list behind it.

    The briefing's own queries (`briefing_queries`), counted: the dashboard and
    the 07:00 message must never disagree about what is late. The two contact
    counts use the expressions `?attention=` filters on (app/models/attention.py).
    """
    day = period.day
    briefing = briefing_queries(user_id, day)

    contacts = select(Contact).where(Contact.user_id == user_id, live(Contact))

    return AttentionMetrics(
        stalled_deals=AttentionRow(
            count=await count_rows(session, briefing.stalled_deals),
            list=ListQuery(path="/deals/", params={"stalled": "true"}),
        ),
        overdue_deals=AttentionRow(
            count=await count_rows(session, briefing.overdue_deals),
            list=ListQuery(path="/deals/", params={"overdue": "true"}),
        ),
        overdue_tasks=AttentionRow(
            count=await count_rows(session, briefing.overdue_tasks),
            list=ListQuery(path="/briefing/", field="overdue_tasks"),
        ),
        unconfirmed_interactions=AttentionRow(
            count=await count_rows(session, briefing.unconfirmed_interactions),
            list=ListQuery(path="/briefing/", field="unconfirmed_interactions"),
        ),
        revisit_deals=AttentionRow(
            count=await count_rows(session, briefing.revisit_deals),
            list=ListQuery(path="/deals/", params={"revisit": "true"}),
        ),
        awaiting_reply=AttentionRow(
            count=await count_rows(
                session, contacts.where(awaiting_reply(window_start(day, REPLY_DAYS), now))
            ),
            list=ListQuery(path="/contacts/", params={"attention": "awaiting_reply"}),
        ),
        untouched_contacts=AttentionRow(
            count=await count_rows(
                session, contacts.where(untouched(window_start(day, UNTOUCHED_DAYS), now))
            ),
            list=ListQuery(path="/contacts/", params={"attention": "untouched"}),
        ),
    )


# --- E · Am I doing the work -------------------------------------------------


async def activity_metrics(session: AsyncSession, user_id: UUID, period: Period) -> ActivityMetrics:
    # Logged means it happened: a planned call next week is not work done yet,
    # and one planned and never confirmed is the briefing's problem, not this.
    logged = (*_done(user_id), period.contains(Interaction.occurred_at))
    kind_rows = await session.execute(
        select(Interaction.kind, func.count()).where(*logged).group_by(Interaction.kind)
    )
    kinds: dict[str, int] = {kind: n for kind, n in kind_rows}
    direction_rows = await session.execute(
        select(Interaction.direction, func.count()).where(*logged).group_by(Interaction.direction)
    )
    directions: dict[str, int] = {direction: n for direction, n in direction_rows}
    deals_opened = await session.scalar(
        select(func.count()).where(
            Deal.user_id == user_id, period.contains(Deal.created_at), live(Deal)
        )
    )
    tasks_created = await session.scalar(
        select(func.count()).where(
            Task.user_id == user_id, period.contains(Task.created), live(Task)
        )
    )
    # `done` beside the timestamp: a task reopened by a release that did not
    # know the column yet would still carry one.
    tasks_completed = await session.scalar(
        select(func.count()).where(
            Task.user_id == user_id,
            Task.done.is_(True),
            period.contains(Task.completed_at),
            live(Task),
        )
    )
    return ActivityMetrics(
        # Every kind, zeros included, so the shape does not change with the data.
        interactions_by_kind=[
            InteractionKindCount(kind=kind, count=kinds.get(kind, 0))
            for kind in get_args(InteractionKind)
        ],
        interactions_by_direction=[
            InteractionDirectionCount(direction=direction, count=directions.get(direction, 0))
            for direction in get_args(InteractionDirection)
        ],
        deals_opened=deals_opened or 0,
        tasks_created=tasks_created or 0,
        tasks_completed=tasks_completed or 0,
    )


# --- F · How delivery is going -----------------------------------------------


async def _project_money(
    session: AsyncSession, user_id: UUID, *conditions: ColumnElement[bool]
) -> ProjectMoney:
    mine = (Project.user_id == user_id, live(Project), *conditions)
    # An archived deal is in no number, so its project has none to show.
    paid_by = and_(Deal.id == Project.deal_id, Deal.user_id == user_id, live(Deal))
    projects, without_deal = (
        await session.execute(
            select(func.count(), func.count().filter(Deal.id.is_(None)))
            .select_from(Project)
            .outerjoin(Deal, paid_by)
            .where(*mine)
        )
    ).one()
    # From the deals' side, so two projects on one deal add its value once.
    rows = await session.execute(
        select(
            Deal.currency,
            func.count(),
            func.sum(Deal.expected_value),
            func.count().filter(Deal.expected_value.is_(None)),
        )
        .where(
            Deal.user_id == user_id,
            live(Deal),
            Deal.id.in_(select(Project.deal_id).where(*mine)),
        )
        .group_by(Deal.currency)
        .order_by(Deal.currency)
    )
    return ProjectMoney(
        projects=projects,
        without_deal=without_deal,
        value=[
            MoneyByCurrency(currency=currency, count=n, value=_money(total), open_ended=oe)
            for currency, n, total, oe in rows
        ],
    )


async def delivery_metrics(
    session: AsyncSession, user_id: UUID, period: Period, now: datetime
) -> DeliveryMetrics:
    """Running and quiet projects as of today; completed ones in the period."""
    day = period.day
    quiet = select(Project).where(
        Project.user_id == user_id,
        live(Project),
        quiet_project(day.today, window_start(day, QUIET_DAYS), now),
    )
    return DeliveryMetrics(
        running=await _project_money(session, user_id, running_on(day.today)),
        completed=await _project_money(
            session,
            user_id,
            Project.end_date >= period.first,
            Project.end_date < period.after,
            # An end date still ahead, or today, is running, not completed.
            Project.end_date < day.today,
        ),
        quiet_projects=AttentionRow(
            count=await count_rows(session, quiet),
            list=ListQuery(path="/projects/", params={"quiet": "true"}),
        ),
    )


# --- Trends -------------------------------------------------------------------

# How many calendar weeks a weekly series covers: enough to tell a slow week
# from a slowing trend, few enough to read at a glance.
WEEKS = 10


async def trend_metrics(
    session: AsyncSession, user_id: UUID, now: datetime, tz: ZoneInfo
) -> TrendMetrics:
    """Deals opened per ISO week, the last WEEKS weeks in the operator's
    timezone. The week boundaries are Period's, so "this week" here is the
    same week the dashboard's `period=week` reports."""
    this_week = Period.containing("week", now, tz)
    weeks = [this_week.first - timedelta(weeks=n) for n in range(WEEKS - 1, -1, -1)]
    since = _day(weeks[0], tz).start
    # date_trunc('week') is ISO: Monday. Truncated in local time, so a deal
    # opened at 00:30 on a Monday in Berlin is that week's, not the last.
    week_of = cast(func.date_trunc("week", func.timezone(tz.key, Deal.created_at)), Date)
    rows = await session.execute(
        select(week_of, func.count())
        .where(
            Deal.user_id == user_id,
            live(Deal),
            Deal.created_at >= since,
            Deal.created_at < this_week.end,
        )
        .group_by(week_of)
    )
    counts: dict[date, int] = {start: n for start, n in rows}
    return TrendMetrics(
        deals_opened_weekly=[
            WeekCount(start=start, count=counts.get(start, 0), complete=start != this_week.first)
            for start in weeks
        ]
    )


# --- G · Is the outreach working ----------------------------------------------

# The window of the rates: the top of the issue's 3 to 6 months, because the
# counts are small and a shorter window would be mostly noise.
RATE_DAYS = 180
# The window of the longer counts.
LONG_DAYS = 90

# Where a deal has an offer out.
OFFER_STAGES = ("proposal", "negotiation")


def _done(user_id: UUID) -> tuple[ColumnElement[bool], ...]:
    """Interactions that happened: planned ones are not work done yet."""
    return (Interaction.user_id == user_id, Interaction.done.is_(True), live(Interaction))


def _conversation() -> ColumnElement[bool]:
    """A meeting or a call with somebody else, not a note to oneself."""
    return and_(Interaction.kind.in_(("meeting", "call")), Interaction.direction != "internal")


def _between(column: Any, start: datetime, end: datetime) -> ColumnElement[bool]:
    return and_(column >= start, column < end)


def _first_per_contact(
    user_id: UUID, condition: ColumnElement[bool], start: datetime, end: datetime
) -> Any:
    """Each contact's first interaction of a kind, for those whose first falls
    in the window. A contact who was spoken to last year is not a new one."""
    return (
        select(
            interaction_contacts.c.contact_id.label("contact_id"),
            func.min(Interaction.occurred_at).label("at"),
        )
        .join(Interaction, Interaction.id == interaction_contacts.c.interaction_id)
        .join(Contact, Contact.id == interaction_contacts.c.contact_id)
        .where(*_done(user_id), condition, Contact.user_id == user_id, live(Contact))
        .group_by(interaction_contacts.c.contact_id)
        .having(_between(func.min(Interaction.occurred_at), start, end))
        .subquery()
    )


async def _outreach_counts(
    session: AsyncSession, user_id: UUID, first: date, after: date, tz: ZoneInfo
) -> OutreachCounts:
    start, end = _day(first, tz).start, _day(after, tz).start
    in_window = _between(Interaction.occurred_at, start, end)

    async def interactions(*conditions: ColumnElement[bool]) -> int:
        return (
            await session.scalar(
                select(func.count()).where(*_done(user_id), in_window, *conditions)
            )
            or 0
        )

    # Distinct deals, not events: a deal moved forward twice moved once as far
    # as "how many deals are going somewhere" is concerned.
    to_rank, from_rank = (
        _stage_rank(DealStageEvent.to_stage),
        _stage_rank(DealStageEvent.from_stage),
    )
    moved = await session.scalar(
        select(func.count(distinct(DealStageEvent.deal_id)))
        .join(Deal, Deal.id == DealStageEvent.deal_id)
        .where(
            Deal.user_id == user_id,
            live(Deal),
            _between(DealStageEvent.changed_at, start, end),
            DealStageEvent.from_stage.is_not(None),
            to_rank > from_rank,
        )
    )

    new = _first_per_contact(user_id, _conversation(), start, end)
    sources = await session.execute(
        select(Contact.source, func.count())
        .select_from(new)
        .join(Contact, Contact.id == new.c.contact_id)
        .group_by(Contact.source)
    )
    by_source = [SourceCount(source=source, count=n) for source, n in sources]
    # Recorded sources by name, then the contacts with none.
    by_source.sort(key=lambda s: (s.source is None, s.source or ""))

    return OutreachCounts(
        start=first,
        end=after,
        letters_sent=await interactions(
            Interaction.kind == "letter", Interaction.direction == "outbound"
        ),
        inbound=await interactions(Interaction.direction == "inbound"),
        conversations=await interactions(_conversation()),
        deals_moved_forward=moved or 0,
        new_conversations_by_source=by_source,
        sequences_replied=await session.scalar(
            select(func.count())
            .select_from(SequenceEnrollment)
            .join(Deal, Deal.id == SequenceEnrollment.deal_id)
            .where(
                SequenceEnrollment.user_id == user_id,
                SequenceEnrollment.status == "replied",
                live(Deal),
                _between(SequenceEnrollment.ended_at, start, end),
            )
        )
        or 0,
    )


def _outreach_rate(advanced: int, out_of: int) -> Rate:
    return Rate(
        rate=round(advanced / out_of, 3) if out_of else None, advanced=advanced, out_of=out_of
    )


async def _outreach_rates(
    session: AsyncSession, user_id: UUID, first: date, after: date, tz: ZoneInfo
) -> OutreachRates:
    start, end = _day(first, tz).start, _day(after, tz).start

    # 1. Letter -> reply. A reply is a later inbound interaction that shares a
    # contact, an organization or a deal with the letter: people answer from
    # their own address, or in the company's name, or about the deal.
    letter = aliased(Interaction)
    reply = aliased(Interaction)

    def shares(link: Any, column: str) -> ColumnElement[bool]:
        mine, theirs = link.alias(), link.alias()
        # Correlated to both, or the subquery grows a FROM of its own for the
        # letter and matches any letter in the table.
        return (
            exists()
            .where(
                mine.c.interaction_id == letter.id,
                theirs.c[column] == mine.c[column],
                theirs.c.interaction_id == reply.id,
            )
            .correlate(letter, reply)
        )

    answered = (
        exists()
        .where(
            reply.user_id == user_id,
            reply.done.is_(True),
            live(reply),
            reply.direction == "inbound",
            reply.occurred_at > letter.occurred_at,
            or_(
                shares(interaction_contacts, "contact_id"),
                shares(interaction_organizations, "organization_id"),
                shares(interaction_deals, "deal_id"),
            ),
        )
        .correlate(letter)
    )
    letters, answered_letters = (
        await session.execute(
            select(func.count(), func.count().filter(answered)).where(
                letter.user_id == user_id,
                letter.done.is_(True),
                live(letter),
                letter.kind == "letter",
                letter.direction == "outbound",
                _between(letter.occurred_at, start, end),
            )
        )
    ).one()

    # 2. Reply -> meeting: of the contacts who first wrote back in the window,
    # those with a conversation after that. Strictly after: the reply itself
    # (an inbound call or meeting) is not also the meeting.
    wrote = _first_per_contact(user_id, Interaction.direction == "inbound", start, end)
    talked = (
        select(Interaction.id)
        .join(interaction_contacts, interaction_contacts.c.interaction_id == Interaction.id)
        .where(
            *_done(user_id),
            _conversation(),
            interaction_contacts.c.contact_id == wrote.c.contact_id,
            Interaction.occurred_at > wrote.c.at,
        )
    )
    replied, met = (
        await session.execute(
            select(func.count(), func.count().filter(exists(talked))).select_from(wrote)
        )
    ).one()

    # 3. Meeting -> offer: of the contacts first spoken to in the window, those
    # with a deal that entered an offer stage at or after that.
    spoke = _first_per_contact(user_id, _conversation(), start, end)
    offered = (
        select(Deal.id)
        .join(DealStageEvent, DealStageEvent.deal_id == Deal.id)
        .where(
            Deal.user_id == user_id,
            live(Deal),
            Deal.contact_id == spoke.c.contact_id,
            DealStageEvent.to_stage.in_(OFFER_STAGES),
            DealStageEvent.changed_at >= spoke.c.at,
        )
    )
    spoken, got_offer = (
        await session.execute(
            select(func.count(), func.count().filter(exists(offered))).select_from(spoke)
        )
    ).one()

    # 4. Offer -> won: of the deals that first reached an offer stage in the
    # window, those that later entered a won stage.
    first_offer = (
        select(
            DealStageEvent.deal_id.label("deal_id"),
            func.min(DealStageEvent.changed_at).label("at"),
        )
        .join(Deal, Deal.id == DealStageEvent.deal_id)
        .where(Deal.user_id == user_id, live(Deal), DealStageEvent.to_stage.in_(OFFER_STAGES))
        .group_by(DealStageEvent.deal_id)
        .having(_between(func.min(DealStageEvent.changed_at), start, end))
        .subquery()
    )
    later = aliased(DealStageEvent)
    won_after = select(later.id).where(
        later.deal_id == first_offer.c.deal_id,
        later.to_stage.in_(WON_STAGES),
        later.changed_at > first_offer.c.at,
    )
    offers, won = (
        await session.execute(
            select(func.count(), func.count().filter(exists(won_after))).select_from(first_offer)
        )
    ).one()

    return OutreachRates(
        start=first,
        end=after,
        letter_to_reply=_outreach_rate(answered_letters, letters),
        reply_to_meeting=_outreach_rate(met, replied),
        meeting_to_offer=_outreach_rate(got_offer, spoken),
        offer_to_won=_outreach_rate(won, offers),
    )


async def _partnerships(session: AsyncSession, user_id: UUID, day: DayWindow) -> PartnershipMetrics:
    """How many partner parties there are and how many of them are alive.

    A party is the organization of a partner contact, or the contact itself
    when there is no organization. Active: someone from it was in touch (not an
    internal note) in the last 90 days, by the same rule as the keep-in-touch
    list's last contact.
    """
    partners = (
        await session.execute(
            select(Contact.id, Contact.organization_id).where(
                Contact.user_id == user_id, live(Contact), Contact.relation_type == "partner"
            )
        )
    ).all()
    since = datetime.combine(day.today - timedelta(days=LONG_DAYS), time.min, tzinfo=day.tz)
    recent = set(
        await session.scalars(
            select(interaction_contacts.c.contact_id)
            .join(Interaction, Interaction.id == interaction_contacts.c.interaction_id)
            .where(
                *happened(user_id, day),
                Interaction.occurred_at >= since,
                interaction_contacts.c.contact_id.in_([p.id for p in partners]),
            )
            .distinct()
        )
    )
    parties: dict[object, bool] = {}
    for contact_id, organization_id in partners:
        party = organization_id if organization_id is not None else contact_id
        parties[party] = parties.get(party, False) or contact_id in recent
    return PartnershipMetrics(active=sum(parties.values()), total=len(parties))


async def outreach_metrics(
    session: AsyncSession, user_id: UUID, now: datetime, tz: ZoneInfo
) -> OutreachMetrics:
    """The outreach numbers: what was done last week and in the last 90 days,
    what is out and what is late now, and how far the work gets.

    Fixed windows, whatever period the dashboard shows, like `trend_metrics`.
    The weekly digest (app/digest.py) is rendered from this same result, so the
    mail and `/numbers` agree.

    Last week is the last complete ISO week; the 90 days and the 180 days end
    at the start of today, so a day still running is in neither.
    """
    day = DayWindow.containing(now, tz)
    this_monday = day.today - timedelta(days=day.today.weekday())
    last_monday = this_monday - timedelta(days=7)

    offers = await session.execute(
        select(
            Deal.currency,
            func.count(),
            func.sum(Deal.expected_value),
            func.count().filter(Deal.expected_value.is_(None)),
        )
        .where(Deal.user_id == user_id, live(Deal), Deal.stage.in_(OFFER_STAGES))
        .group_by(Deal.currency)
        .order_by(Deal.currency)
    )
    return OutreachMetrics(
        last_week=await _outreach_counts(session, user_id, last_monday, this_monday, tz),
        last_90_days=await _outreach_counts(
            session, user_id, day.today - timedelta(days=LONG_DAYS), day.today, tz
        ),
        open_offers=[
            MoneyByCurrency(currency=currency, count=n, value=_money(total), open_ended=oe)
            for currency, n, total, oe in offers
        ],
        overdue_tasks=await count_rows(session, briefing_queries(user_id, day).overdue_tasks),
        keep_in_touch_due=await count_rows(session, due_contacts(user_id, day)),
        partnerships=await _partnerships(session, user_id, day),
        sequence_steps_due=await session.scalar(
            select(func.count())
            .select_from(SequenceEnrollmentStep)
            .join(Task, Task.id == SequenceEnrollmentStep.task_id)
            .join(SequenceEnrollment, SequenceEnrollment.id == SequenceEnrollmentStep.enrollment_id)
            .where(
                SequenceEnrollment.user_id == user_id,
                SequenceEnrollmentStep.status == "open",
                Task.done.is_(False),
                live(Task),
                Task.due_date < _day(this_monday + timedelta(days=7), tz).start,
            )
        )
        or 0,
        rates=await _outreach_rates(
            session, user_id, day.today - timedelta(days=RATE_DAYS), day.today, tz
        ),
    )
