"""GET /metrics/dashboard (#138): the arithmetic, the windows and the tenancy.

Rows are written straight through the models, as in test_briefing.py: what
matters is *when* things fall relative to a period boundary in the operator's
timezone, and stage events with chosen timestamps cannot be made through the
API, which stamps them with the real clock.

The clock is pinned to 07:00 Berlin time on Friday 4 September 2026, so the
quarter is Q3 (1 July – 1 October), the month September and the week the one
starting Monday 31 August.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.main import app
from app.metrics import Period
from app.models import (
    Contact,
    Deal,
    DealStageEvent,
    Interaction,
    Organization,
    Project,
    Task,
)
from app.models.sequence import SequenceEnrollment, SequenceEnrollmentStep
from app.routers.briefing import current_time
from tests.conftest import Account

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 9, 4, 7, 0, tzinfo=BERLIN)

Sessions = async_sessionmaker[AsyncSession]


def berlin(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=BERLIN)


async def _seed(session_factory: Sessions, *rows: Any) -> None:
    async with session_factory() as session:
        session.add_all(rows)
        await session.commit()


def _deal(
    account: Account,
    title: str,
    stage: str = "lead",
    *,
    value: str | None = "1000.00",
    since: datetime = berlin("2026-09-01T09:00"),
    **fields: Any,
) -> Deal:
    """A fixed-price deal by default; `value=None` makes it open-ended — a day
    rate with no volume estimate, so no total can be derived."""
    if value is None:
        fields.update(value_type="rate_based", rate=Decimal("800.00"), rate_unit="day")
    else:
        fields.update(value_type="fixed", fixed_value=Decimal(value))
    fields.setdefault("created_at", since)
    return Deal(user_id=account.id, title=title, stage=stage, stage_changed_at=since, **fields)


def _event(deal: Deal, to_stage: str, at: datetime, from_stage: str | None = None) -> None:
    deal.stage_events.add(DealStageEvent(from_stage=from_stage, to_stage=to_stage, changed_at=at))


@pytest.fixture
def pinned_clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    monkeypatch.setattr(settings, "briefing_timezone", "Europe/Berlin")

    def pin(moment: datetime) -> None:
        app.dependency_overrides[current_time] = lambda: moment

    pin(NOW)
    return pin


async def _metrics(
    client: AsyncClient, account: Account, period: str = "quarter"
) -> dict[str, Any]:
    response = await client.get(
        "/metrics/dashboard", params={"period": period}, headers=account.headers
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# --- The endpoint and its period ---------------------------------------------


async def test_the_dashboard_needs_a_login(client: AsyncClient) -> None:
    response = await client.get("/metrics/dashboard")
    assert response.status_code == 401


async def test_an_unknown_period_is_refused(
    client: AsyncClient, alice: Account, pinned_clock: Callable[[datetime], None]
) -> None:
    response = await client.get(
        "/metrics/dashboard", params={"period": "fortnight"}, headers=alice.headers
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("period", "start", "end"),
    [
        ("week", "2026-08-31", "2026-09-07"),
        ("month", "2026-09-01", "2026-10-01"),
        ("quarter", "2026-07-01", "2026-10-01"),
        ("year", "2026-01-01", "2027-01-01"),
    ],
)
async def test_the_period_is_echoed_back_resolved(
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
    period: str,
    start: str,
    end: str,
) -> None:
    body = await _metrics(client, alice, period)
    assert body["period"] == {
        "kind": period,
        "start": start,
        "end": end,
        "timezone": "Europe/Berlin",
        "today": "2026-09-04",
    }


async def test_quarter_is_the_default(
    client: AsyncClient, alice: Account, pinned_clock: Callable[[datetime], None]
) -> None:
    response = await client.get("/metrics/dashboard", headers=alice.headers)
    assert response.json()["period"]["kind"] == "quarter"


async def test_the_period_turns_at_local_midnight_not_utc(
    client: AsyncClient, alice: Account, pinned_clock: Callable[[datetime], None]
) -> None:
    # 00:30 on 1 October in Berlin is still 30 September in UTC.
    pinned_clock(berlin("2026-10-01T00:30"))
    body = await _metrics(client, alice)
    assert body["period"]["start"] == "2026-10-01"
    assert body["period"]["end"] == "2027-01-01"


def test_period_bounds_carry_their_own_offset_across_a_dst_switch() -> None:
    # Q4 starts in summer time and ends in winter time: Berlin midnight is
    # 22:00Z on 30 September and 23:00Z on 31 December.
    period = Period.containing("quarter", berlin("2026-11-15T12:00"), BERLIN)
    assert period.start == berlin("2026-10-01T00:00")
    assert period.end == berlin("2027-01-01T00:00")
    assert period.start.utcoffset() != period.end.utcoffset()
    assert period.day.today == date(2026, 11, 15)


# --- A · Pipeline ------------------------------------------------------------


async def test_pipeline_groups_by_stage_and_currency_and_counts_open_ended_deals(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _deal(alice, "Bid A", "proposal", value="30000.00"),
        _deal(alice, "Bid B", "proposal", value="18000.50"),
        _deal(alice, "Day rate, no estimate", "proposal", value=None),
        _deal(alice, "US bid", "proposal", value="12000.00", currency="USD"),
        _deal(alice, "Fresh", "lead", value=None),
        # Not in play: not sent yet (#255), decided or finished.
        _deal(alice, "Unsent", "draft", value="99999.00"),
        _deal(alice, "Done", "completed", value="99999.00"),
        _deal(alice, "Gone", "lost", value="99999.00"),
        # Committed, not delivered.
        _deal(alice, "Won", "won", value="20000.00"),
        _deal(alice, "Running", "running", value=None),
    )

    pipeline = (await _metrics(client, alice))["pipeline"]

    assert pipeline["by_stage"] == [
        {"stage": "lead", "currency": "EUR", "count": 1, "value": "0.00", "open_ended": 1},
        {"stage": "proposal", "currency": "EUR", "count": 3, "value": "48000.50", "open_ended": 1},
        {"stage": "proposal", "currency": "USD", "count": 1, "value": "12000.00", "open_ended": 0},
    ]
    assert pipeline["committed"] == [
        {"currency": "EUR", "count": 2, "value": "20000.00", "open_ended": 1},
    ]
    # Nobody typed a probability, so every deal in play uses its stage's
    # default (lead 10, proposal 50): the open-ended ones are counted, not summed.
    assert pipeline["weighted"] == [
        {
            "currency": "EUR",
            "count": 4,
            "value": "24000.25",
            "open_ended": 2,
            "typed": 0,
            "defaulted": 4,
        },
        {
            "currency": "USD",
            "count": 1,
            "value": "6000.00",
            "open_ended": 0,
            "typed": 0,
            "defaulted": 1,
        },
    ]


async def test_weighted_pipeline_uses_typed_probability_or_stage_default_per_currency(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    saved = await client.put(
        "/deals/stage-probabilities",
        json=[{"stage": "lead", "probability": 20}],
        headers=alice.headers,
    )
    assert saved.status_code == 200, saved.text
    await _seed(
        session_factory,
        # Typed: 40% of 10000.
        _deal(alice, "Typed", "proposal", value="10000.00", probability=40),
        # The saved lead default: 20% of 1234.56 = 246.912.
        _deal(alice, "Defaulted", "lead", value="1234.56"),
        # Counted and defaulted, but no amount to weight.
        _deal(alice, "Open-ended", "qualified", value=None),
        # The repo's proposal default, in its own currency: 50% of 12000.
        _deal(alice, "US bid", "proposal", value="12000.00", currency="USD"),
        # None of these is in play.
        _deal(alice, "Archived", "proposal", value="99999.00", archived_at=NOW),
        _deal(alice, "Unsent", "draft", value="99999.00"),
        _deal(alice, "Won", "won", value="99999.00", probability=100),
    )

    weighted = (await _metrics(client, alice))["pipeline"]["weighted"]

    assert weighted == [
        {
            "currency": "EUR",
            "count": 3,
            "value": "4246.91",
            "open_ended": 1,
            "typed": 1,
            "defaulted": 2,
        },
        {
            "currency": "USD",
            "count": 1,
            "value": "6000.00",
            "open_ended": 0,
            "typed": 0,
            "defaulted": 1,
        },
    ]
    for row in weighted:
        assert row["typed"] + row["defaulted"] == row["count"]
    assert Decimal(weighted[0]["value"]) == Decimal("4246.91")


def _figures(
    count: int, value: str = "0.00", open_ended: int = 0, weighted: str = "0.00"
) -> dict[str, Any]:
    return {
        "count": count,
        "value": value,
        "open_ended": open_ended,
        "weighted": weighted,
    }


def _by_bucket(forecast: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The buckets that hold a deal, keyed by month or else by kind."""
    return {
        b["month"] or b["kind"]: {k: b[k] for k in ("count", "value", "open_ended", "weighted")}
        for b in forecast["buckets"]
        if b["count"]
    }


async def test_the_forecast_puts_each_deal_in_one_of_nine_buckets(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    dates = [
        date(2026, 9, 3),
        date(2026, 9, 4),
        date(2026, 9, 30),
        date(2026, 10, 1),
        date(2027, 2, 28),
        date(2027, 3, 1),
        None,
    ]
    await _seed(
        session_factory,
        *(_deal(alice, f"Closes {d}", expected_close_date=d) for d in dates),
    )

    (forecast,) = (await _metrics(client, alice))["pipeline"]["forecast"]

    assert forecast["currency"] == "EUR"
    assert [(b["kind"], b["month"], b["count"]) for b in forecast["buckets"]] == [
        ("overdue", None, 1),
        ("month", "2026-09-01", 2),
        ("month", "2026-10-01", 1),
        ("month", "2026-11-01", 0),
        ("month", "2026-12-01", 0),
        ("month", "2027-01-01", 0),
        ("month", "2027-02-01", 1),
        ("later", None, 1),
        ("no_date", None, 1),
    ]
    assert forecast["buckets"][3] == {"kind": "month", "month": "2026-11-01", **_figures(0)}


async def test_the_forecast_weights_each_deal_and_adds_up_to_the_pipeline(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    saved = await client.put(
        "/deals/stage-probabilities",
        json=[{"stage": "lead", "probability": 20}],
        headers=alice.headers,
    )
    assert saved.status_code == 200, saved.text
    september = date(2026, 9, 15)
    await _seed(
        session_factory,
        # Typed 40%, the saved lead default 20%, and one with no amount.
        _deal(
            alice,
            "Typed",
            "proposal",
            value="10000.00",
            probability=40,
            expected_close_date=september,
        ),
        _deal(alice, "Saved default", "lead", value="1000.00", expected_close_date=september),
        _deal(alice, "Open-ended", "qualified", value=None, expected_close_date=september),
        # The repo's proposal default, 50%.
        _deal(
            alice,
            "US bid",
            "proposal",
            value="12000.00",
            currency="USD",
            expected_close_date=date(2026, 9, 1),
        ),
        _deal(alice, "Undated", "negotiation", value=None),
        # None of these is in the forecast.
        _deal(alice, "Unsent", "draft", expected_close_date=september),
        _deal(alice, "Won", "won", expected_close_date=september),
        _deal(alice, "Lost", "lost", expected_close_date=september),
        _deal(alice, "Archived", "proposal", archived_at=NOW, expected_close_date=september),
    )

    body = await _metrics(client, alice)
    pipeline = body["pipeline"]
    eur, usd = pipeline["forecast"]

    assert [eur["currency"], usd["currency"]] == ["EUR", "USD"]
    assert _by_bucket(eur) == {
        "2026-09-01": _figures(3, "11000.00", 1, "4200.00"),
        "no_date": _figures(1, open_ended=1),
    }
    assert _by_bucket(usd) == {"overdue": _figures(1, "12000.00", 0, "6000.00")}
    for forecast in (eur, usd):
        stages = [s for s in pipeline["by_stage"] if s["currency"] == forecast["currency"]]
        for field in ("count", "open_ended"):
            assert sum(b[field] for b in forecast["buckets"]) == sum(s[field] for s in stages)
        assert sum(Decimal(b["value"]) for b in forecast["buckets"]) == sum(
            Decimal(s["value"]) for s in stages
        )
    overdue = sum(f["buckets"][0]["count"] for f in (eur, usd))
    assert overdue == body["attention"]["overdue_deals"]["count"]


async def test_the_forecast_turns_with_the_local_day(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    assert (await _metrics(client, alice))["pipeline"]["forecast"] == []

    await _seed(
        session_factory,
        _deal(alice, "Yesterday", expected_close_date=date(2026, 9, 30)),
    )
    # 30 September still in UTC, already 1 October in Berlin.
    pinned_clock(berlin("2026-10-01T00:30"))

    (forecast,) = (await _metrics(client, alice))["pipeline"]["forecast"]

    assert forecast["buckets"][0]["count"] == 1
    assert forecast["buckets"][1]["month"] == "2026-10-01"
    assert forecast["buckets"][1]["count"] == 0


async def test_every_group_is_in_the_response(
    client: AsyncClient, alice: Account, pinned_clock: Callable[[datetime], None]
) -> None:
    body = await _metrics(client, alice)
    assert set(body) == {
        "period",
        "pipeline",
        "velocity",
        "outcomes",
        "attention",
        "activity",
        "delivery",
        "trends",
        "outreach",
    }


# --- B · Velocity ------------------------------------------------------------


async def test_velocity_reports_median_age_and_the_oldest_deal_per_stage(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        # 2, 10 and 30 calendar days in proposal. 23:30 on the 2nd is two days
        # ago in Berlin even though it is under 32 hours.
        _deal(alice, "Recent", "proposal", since=berlin("2026-09-02T23:30")),
        _deal(alice, "Middle", "proposal", since=berlin("2026-08-25T10:00")),
        _deal(alice, "Parked", "proposal", since=berlin("2026-08-05T10:00")),
        _deal(alice, "Lead A", "lead", since=berlin("2026-09-03T10:00")),
        _deal(alice, "Lead B", "lead", since=berlin("2026-09-01T10:00")),
        _deal(alice, "Won", "won", since=berlin("2026-01-01T10:00")),
        # A letter that is still being written is not a deal that is not moving.
        _deal(alice, "Unsent", "draft", since=berlin("2026-03-01T10:00")),
    )

    by_stage = (await _metrics(client, alice))["velocity"]["by_stage"]

    assert [(s["stage"], s["count"], s["median_days_in_stage"]) for s in by_stage] == [
        ("lead", 2, 2.0),
        ("proposal", 3, 10.0),
    ]
    oldest = by_stage[1]["oldest"]
    assert oldest["title"] == "Parked"
    assert oldest["days_in_stage"] == 30


async def test_deals_entering_a_stage_are_counted_within_the_local_period(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    moved = _deal(alice, "Moved", "proposal")
    # Q2 locally: outside.
    _event(moved, "lead", berlin("2026-06-30T23:30"))
    # Q3 locally, though it is still 30 June in UTC: inside.
    _event(moved, "qualified", berlin("2026-07-01T00:30"), "lead")
    _event(moved, "proposal", berlin("2026-08-10T10:00"), "qualified")
    # Back and forth: still one deal entering proposal.
    _event(moved, "qualified", berlin("2026-08-11T10:00"), "proposal")
    _event(moved, "proposal", berlin("2026-08-12T10:00"), "qualified")
    other = _deal(alice, "Other", "won")
    _event(other, "proposal", berlin("2026-09-01T10:00"))
    _event(other, "won", berlin("2026-09-03T10:00"), "proposal")
    # Starting a draft is a move like any other, and first in the order.
    drafted = _deal(alice, "Drafted", "draft")
    _event(drafted, "draft", berlin("2026-09-02T10:00"))
    await _seed(session_factory, moved, other, drafted)

    entered = (await _metrics(client, alice))["velocity"]["entered"]

    assert entered == [
        {"stage": "draft", "count": 1},
        {"stage": "qualified", "count": 1},
        {"stage": "proposal", "count": 2},
        {"stage": "won", "count": 1},
    ]


async def test_conversion_counts_deals_that_went_further_and_not_lost_ones(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    # Skipped qualified: advanced out of lead all the same.
    skipper = _deal(alice, "Skipper", "proposal")
    _event(skipper, "lead", berlin("2026-08-01T10:00"))
    _event(skipper, "proposal", berlin("2026-08-02T10:00"), "lead")
    # Lost from lead: entered, did not advance.
    lost = _deal(alice, "Lost", "lost")
    _event(lost, "lead", berlin("2026-08-01T10:00"))
    _event(lost, "lost", berlin("2026-08-05T10:00"), "lead")
    # Won from negotiation.
    winner = _deal(alice, "Winner", "won")
    _event(winner, "lead", berlin("2026-08-01T10:00"))
    _event(winner, "negotiation", berlin("2026-08-10T10:00"), "lead")
    _event(winner, "won", berlin("2026-08-20T10:00"), "negotiation")
    # Prepared as a draft, then sent, and still sitting in lead. Sending it is
    # where it enters the funnel; the draft before it is not a stage to convert.
    waiting = _deal(alice, "Waiting", "lead")
    _event(waiting, "draft", berlin("2026-07-20T10:00"))
    _event(waiting, "lead", berlin("2026-08-01T10:00"), "draft")
    # Never sent.
    unsent = _deal(alice, "Unsent", "draft")
    _event(unsent, "draft", berlin("2026-08-01T10:00"))
    await _seed(session_factory, skipper, lost, winner, waiting, unsent)

    conversion = (await _metrics(client, alice))["velocity"]["conversion"]

    assert conversion == [
        {"stage": "lead", "entered": 4, "advanced": 2},
        {"stage": "qualified", "entered": 0, "advanced": 0},
        {"stage": "proposal", "entered": 1, "advanced": 0},
        {"stage": "negotiation", "entered": 1, "advanced": 1},
    ]


async def test_sales_cycle_is_the_median_from_opening_to_first_win_in_the_period(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    fast = _deal(alice, "Fast", "won", created_at=berlin("2026-08-01T10:00"))
    _event(fast, "won", berlin("2026-08-11T10:00"))  # 10 days
    slow = _deal(alice, "Slow", "running", created_at=berlin("2026-05-01T10:00"))
    _event(slow, "won", berlin("2026-07-31T10:00"))  # 91 days
    _event(slow, "running", berlin("2026-08-15T10:00"), "won")
    middle = _deal(alice, "Middle", "won", created_at=berlin("2026-07-01T10:00"))
    _event(middle, "won", berlin("2026-08-10T10:00"))  # 40 days
    # Won last quarter: outside the window.
    earlier = _deal(alice, "Earlier", "completed", created_at=berlin("2026-03-01T10:00"))
    _event(earlier, "won", berlin("2026-06-01T10:00"))
    await _seed(session_factory, fast, slow, middle, earlier)

    cycle = (await _metrics(client, alice))["velocity"]["sales_cycle"]
    assert cycle == {"deals": 3, "median_days": 40.0}


async def test_an_empty_pipeline_has_no_medians_rather_than_zeros(
    client: AsyncClient, alice: Account, pinned_clock: Callable[[datetime], None]
) -> None:
    velocity = (await _metrics(client, alice))["velocity"]
    assert velocity["by_stage"] == []
    assert velocity["sales_cycle"] == {"deals": 0, "median_days": None}


# --- C · Outcomes ------------------------------------------------------------


async def test_outcomes_report_deals_decided_in_the_period_per_currency(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    big = _deal(alice, "Big win", "won", value="30000.00")
    _event(big, "won", berlin("2026-08-10T10:00"), "negotiation")
    # Won and already started: one decision, not two.
    started = _deal(alice, "Started", "running", value="10000.00")
    _event(started, "won", berlin("2026-07-20T10:00"), "proposal")
    _event(started, "running", berlin("2026-08-01T10:00"), "won")
    day_rate = _deal(alice, "Day rate", "won", value=None)
    _event(day_rate, "won", berlin("2026-09-01T10:00"), "proposal")
    lost = _deal(alice, "Lost", "lost", value="60000.00")
    _event(lost, "lost", berlin("2026-08-20T10:00"), "proposal")
    dollars = _deal(alice, "Dollars", "lost", value="5000.00", currency="USD")
    _event(dollars, "lost", berlin("2026-09-02T10:00"), "lead")
    # Won last quarter, and only moved along in this one.
    earlier = _deal(alice, "Earlier", "running", value="99000.00")
    _event(earlier, "won", berlin("2026-06-01T10:00"), "proposal")
    _event(earlier, "running", berlin("2026-07-15T10:00"), "won")
    await _seed(session_factory, big, started, day_rate, lost, dollars, earlier)

    outcomes = (await _metrics(client, alice))["outcomes"]

    assert outcomes == {
        "won": [{"currency": "EUR", "count": 3, "value": "40000.00", "open_ended": 1}],
        "lost": [
            {"currency": "EUR", "count": 1, "value": "60000.00", "open_ended": 0},
            {"currency": "USD", "count": 1, "value": "5000.00", "open_ended": 0},
        ],
        # Three of five deals, but 40 of 100 thousand euros: the big one got away.
        "win_rate_by_count": 0.6,
        "win_rate_by_value": [
            {"currency": "EUR", "rate": 0.4},
            {"currency": "USD", "rate": 0.0},
        ],
        "lost_reasons": [{"category": None, "count": 2}],
        "by_source": [
            {
                "source": None,
                "won": 3,
                "lost": 2,
                "win_rate": 0.6,
                "won_value": [
                    {"currency": "EUR", "count": 3, "value": "40000.00", "open_ended": 1}
                ],
            }
        ],
    }
    # The day rate and the dollars were decided this week; the rest earlier.
    week = (await _metrics(client, alice, "week"))["outcomes"]
    assert week["won"] == [{"currency": "EUR", "count": 1, "value": "0.00", "open_ended": 1}]
    assert week["lost"] == [{"currency": "USD", "count": 1, "value": "5000.00", "open_ended": 0}]
    # Nothing on the euro side has an amount, so there is no rate to give.
    assert week["win_rate_by_value"] == [
        {"currency": "EUR", "rate": None},
        {"currency": "USD", "rate": 0.0},
    ]


async def test_a_deal_decided_twice_counts_once_by_where_it_ended_up(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    # Lost in July, won after all in August.
    turned = _deal(alice, "Turned round", "won")
    _event(turned, "lost", berlin("2026-07-10T10:00"), "proposal")
    _event(turned, "proposal", berlin("2026-08-01T10:00"), "lost")
    _event(turned, "won", berlin("2026-08-20T10:00"), "proposal")
    # Won in July, fell through in August.
    fell = _deal(alice, "Fell through", "lost")
    _event(fell, "won", berlin("2026-07-10T10:00"), "proposal")
    _event(fell, "lost", berlin("2026-08-20T10:00"), "won")
    # Lost and reopened: back in the pipeline, so neither.
    reopened = _deal(alice, "Reopened", "proposal")
    _event(reopened, "lost", berlin("2026-08-01T10:00"), "proposal")
    _event(reopened, "proposal", berlin("2026-08-05T10:00"), "lost")
    # A letter never sent was not turned down.
    dropped = _deal(alice, "Dropped draft", "lost")
    _event(dropped, "lost", berlin("2026-08-01T10:00"), "draft")
    # Archived: in no number (#140).
    archived = _deal(alice, "Archived", "won", archived_at=berlin("2026-09-01T10:00"))
    _event(archived, "won", berlin("2026-08-01T10:00"), "proposal")
    await _seed(session_factory, turned, fell, reopened, dropped, archived)

    outcomes = (await _metrics(client, alice))["outcomes"]

    assert outcomes["won"] == [{"currency": "EUR", "count": 1, "value": "1000.00", "open_ended": 0}]
    assert outcomes["lost"] == [
        {"currency": "EUR", "count": 1, "value": "1000.00", "open_ended": 0}
    ]
    assert outcomes["win_rate_by_count"] == 0.5


async def test_a_period_with_nothing_decided_has_no_win_rate_rather_than_zero(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    open_deal = _deal(alice, "Still open", "proposal")
    _event(open_deal, "proposal", berlin("2026-09-01T10:00"), "lead")
    await _seed(session_factory, open_deal)

    assert (await _metrics(client, alice))["outcomes"] == {
        "won": [],
        "lost": [],
        "win_rate_by_count": None,
        "win_rate_by_value": [],
        "lost_reasons": [],
        "by_source": [],
    }


def _decided(account: Account, title: str, stage: str, **fields: Any) -> Deal:
    deal = _deal(account, title, stage, **fields)
    _event(deal, stage, berlin("2026-08-10T10:00"), "proposal")
    return deal


async def test_lost_reasons_are_ranked_and_add_up_to_the_lost_deals(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    dropped = _deal(alice, "Dropped draft", "lost", lost_category="price")
    _event(dropped, "lost", berlin("2026-08-01T10:00"), "draft")
    reopened = _deal(alice, "Reopened", "proposal")
    _event(reopened, "lost", berlin("2026-08-01T10:00"), "proposal")
    _event(reopened, "proposal", berlin("2026-08-05T10:00"), "lost")
    await _seed(
        session_factory,
        # The uncategorised outnumber every category and still come last.
        *[_decided(alice, f"Unrecorded {n}", "lost") for n in range(3)],
        _decided(alice, "Too dear", "lost", lost_category="price"),
        _decided(alice, "Too dear too", "lost", lost_category="price"),
        _decided(alice, "Silent", "lost", lost_category="no_response"),
        _decided(alice, "Won", "won"),
        dropped,
        reopened,
    )

    outcomes = (await _metrics(client, alice))["outcomes"]

    assert outcomes["lost_reasons"] == [
        {"category": "price", "count": 2},
        {"category": "no_response", "count": 1},
        {"category": None, "count": 3},
    ]
    assert sum(r["count"] for r in outcomes["lost_reasons"]) == outcomes["lost"][0]["count"]


async def test_outcomes_by_source_keep_currencies_apart_and_no_source_last(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _decided(alice, "A", "won", source="referral", value="1000.00"),
        _decided(alice, "B", "won", source="referral", value="300.00", currency="USD"),
        _decided(alice, "C", "won", source="referral", value=None),
        _decided(alice, "D", "lost", source="referral"),
        _decided(alice, "E", "lost", source="event"),
        _decided(alice, "F", "won", source="inbound", value="50.00"),
        _decided(alice, "G", "won"),
    )

    by_source = (await _metrics(client, alice))["outcomes"]["by_source"]

    assert [(s["source"], s["won"], s["lost"], s["win_rate"]) for s in by_source] == [
        ("referral", 3, 1, 0.75),
        ("inbound", 1, 0, 1.0),
        ("event", 0, 1, 0.0),
        (None, 1, 0, 1.0),
    ]
    assert by_source[0]["won_value"] == [
        {"currency": "EUR", "count": 2, "value": "1000.00", "open_ended": 1},
        {"currency": "USD", "count": 1, "value": "300.00", "open_ended": 0},
    ]
    assert by_source[2]["won_value"] == []


# --- D · Attention -----------------------------------------------------------


async def test_attention_counts_match_the_briefing_and_link_to_their_lists(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        # Stalled: open, no next step.
        _deal(alice, "Quiet", "proposal"),
        # Overdue: expected close yesterday. Today is not overdue yet.
        _deal(alice, "Expired", "negotiation", expected_close_date=date(2026, 9, 3)),
        _deal(alice, "Closing today", "negotiation", expected_close_date=date(2026, 9, 4)),
        _deal(alice, "Won late", "won", expected_close_date=date(2026, 8, 1)),
        # A draft is neither: nothing was sent, so nothing is stalled or late.
        _deal(alice, "Unsent", "draft", expected_close_date=date(2026, 8, 1)),
        Task(user_id=alice.id, title="Slipped", due_date=berlin("2026-09-03T23:59")),
        Task(user_id=alice.id, title="Tonight", due_date=berlin("2026-09-04T23:59")),
        Interaction(
            user_id=alice.id, subject="Never confirmed", occurred_at=berlin("2026-09-01T10:00")
        ),
    )

    attention = (await _metrics(client, alice))["attention"]

    assert attention == {
        "stalled_deals": {
            "count": 3,
            "list": {"path": "/deals/", "params": {"stalled": "true"}, "field": None},
            "oldest_days": None,
        },
        "overdue_deals": {
            "count": 1,
            "list": {"path": "/deals/", "params": {"overdue": "true"}, "field": None},
            "oldest_days": None,
        },
        "overdue_tasks": {
            "count": 1,
            "list": {"path": "/briefing/", "params": {}, "field": "overdue_tasks"},
            "oldest_days": None,
        },
        "unconfirmed_interactions": {
            "count": 1,
            "list": {"path": "/briefing/", "params": {}, "field": "unconfirmed_interactions"},
            "oldest_days": None,
        },
        "revisit_deals": {
            "count": 0,
            "list": {"path": "/deals/", "params": {"revisit": "true"}, "field": None},
            "oldest_days": None,
        },
        "awaiting_reply": {
            "count": 0,
            "list": {
                "path": "/contacts/",
                "params": {"attention": "awaiting_reply"},
                "field": None,
            },
            "oldest_days": None,
        },
        "untouched_contacts": {
            "count": 0,
            "list": {"path": "/contacts/", "params": {"attention": "untouched"}, "field": None},
            "oldest_days": None,
        },
    }


async def test_the_overdue_filter_lists_what_the_dashboard_counts(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    bob: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _deal(alice, "Long expired", "proposal", expected_close_date=date(2026, 7, 1)),
        _deal(alice, "Expired", "negotiation", expected_close_date=date(2026, 9, 3)),
        _deal(alice, "Closing today", "negotiation", expected_close_date=date(2026, 9, 4)),
        _deal(alice, "No date", "lead"),
        _deal(alice, "Lost late", "lost", expected_close_date=date(2026, 8, 1)),
        _deal(alice, "Unsent", "draft", expected_close_date=date(2026, 8, 1)),
        _deal(bob, "Bob's", "proposal", expected_close_date=date(2026, 8, 1)),
    )

    response = await client.get("/deals/", params={"overdue": "true"}, headers=alice.headers)

    assert response.status_code == 200
    page = response.json()
    # Furthest past first.
    assert [d["title"] for d in page["items"]] == ["Long expired", "Expired"]
    assert page["total"] == (await _metrics(client, alice))["attention"]["overdue_deals"]["count"]


async def test_overdue_uses_the_local_day(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _deal(alice, "Due the 4th", "proposal", expected_close_date=date(2026, 9, 4)),
    )
    # 23:30Z on the 4th is already the 5th in Berlin.
    pinned_clock(datetime.fromisoformat("2026-09-04T23:30+00:00"))
    response = await client.get("/deals/", params={"overdue": "true"}, headers=alice.headers)
    assert response.json()["total"] == 1


async def _listed(client: AsyncClient, account: Account, row: str) -> list[str]:
    """Follow a row's list request, check it against its count, return the names."""
    body = await _metrics(client, account)
    group = body["delivery"] if row == "quiet_projects" else body["attention"]
    target = group[row]
    response = await client.get(
        target["list"]["path"], params=target["list"]["params"], headers=account.headers
    )
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["total"] == target["count"]
    return sorted(item.get("name") or item.get("title") for item in page["items"])


async def test_contacts_awaiting_a_reply(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    rows: list[Any] = []

    def contact(name: str, *entries: tuple[str, dict[str, Any]], **fields: Any) -> None:
        person = Contact(user_id=alice.id, name=name, **fields)
        rows.append(person)
        for at, entry in entries:
            rows.append(_done(alice, f"{name} {at}", at, contacts=[person], **entry))

    letter = ("2026-08-01T10:00", {"kind": "letter"})
    contact("Waiting", letter)
    contact("Mailed", ("2026-08-01T10:00", {"kind": "email"}))
    contact("Twice", letter, ("2026-08-10T10:00", {"kind": "letter"}))
    contact("Noted", letter, ("2026-08-10T10:00", {"kind": "note"}))
    contact("Stood up", letter, ("2026-08-10T10:00", {"kind": "meeting", "direction": "internal"}))
    contact("Wrote before", ("2026-07-01T10:00", {"direction": "inbound"}), letter)
    # A meeting still to come is no answer.
    contact("Meets later", letter, ("2026-09-10T10:00", {"kind": "meeting", "done": False}))
    contact("Edge", ("2026-06-06T00:00", {"kind": "letter"}))
    # Answered, or never waiting.
    contact("Replied", letter, ("2026-08-10T10:00", {"kind": "email", "direction": "inbound"}))
    contact("Met", letter, ("2026-08-10T10:00", {"kind": "meeting"}))
    contact("Called", letter, ("2026-08-10T10:00", {"kind": "call", "done": False}))
    # A call planned ahead that nobody confirmed is no answer either.
    planned = {"kind": "call", "done": False, "created_at": berlin("2026-08-02T10:00")}
    contact("Never called", letter, ("2026-08-10T10:00", planned))
    contact("Flagged", letter, do_not_contact=True)
    contact("Unsent", ("2026-08-01T10:00", {"kind": "letter", "done": False}))
    contact("Put away", ("2026-08-01T10:00", {"kind": "letter", "archived_at": NOW}))
    contact("Too old", ("2026-06-05T23:59", {"kind": "letter"}))
    contact("Phoned", ("2026-08-01T10:00", {"kind": "call"}))
    contact("Archived", letter, archived_at=NOW)
    await _seed(session_factory, *rows)

    assert await _listed(client, alice, "awaiting_reply") == [
        "Edge",
        "Mailed",
        "Meets later",
        "Never called",
        "Noted",
        "Stood up",
        "Twice",
        "Waiting",
        "Wrote before",
    ]


async def test_untouched_prospects_and_customers(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    rows: list[Any] = []
    long_ago = datetime(2025, 1, 1)

    def contact(name: str, *entries: tuple[str, dict[str, Any]], **fields: Any) -> None:
        fields.setdefault("lifecycle_status", "customer")
        fields.setdefault("created_at", long_ago)
        person = Contact(user_id=alice.id, name=name, **fields)
        rows.append(person)
        for at, entry in entries:
            rows.append(_done(alice, f"{name} {at}", at, contacts=[person], **entry))

    # 90 days before 4 September is 6 June, from local midnight.
    contact("Just outside", ("2026-06-05T23:59", {}))
    contact("Just inside", ("2026-06-06T00:00", {}))
    contact("Never", lifecycle_status="prospect")
    contact("New", created_at=datetime(2026, 9, 3))
    contact("Internal only", ("2026-08-01T10:00", {"direction": "internal"}))
    contact("Planned only", ("2026-09-10T10:00", {"done": False}))
    contact("Put away", ("2026-08-01T10:00", {"archived_at": NOW}))
    stale = {"done": False, "created_at": berlin("2026-07-01T10:00")}
    contact("Never confirmed", ("2026-08-01T10:00", stale))
    contact("Confirmed", ("2026-08-01T10:00", {**stale, "done": True}))
    # Logged by an agent: not marked done, and contact all the same.
    contact("Logged", ("2026-08-01T10:00", {"done": False}))
    contact("Lead", lifecycle_status="lead")
    contact("Former", lifecycle_status="former")
    contact("Unset", lifecycle_status=None)
    contact("Do not contact", do_not_contact=True)
    contact("Archived", archived_at=NOW)
    await _seed(session_factory, *rows)

    assert await _listed(client, alice, "untouched_contacts") == [
        "Internal only",
        "Just outside",
        "Never",
        "Never confirmed",
        "Planned only",
        "Put away",
    ]


async def test_lost_deals_due_for_a_revisit_are_what_the_list_shows(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _deal(alice, "Today", "lost", revisit_at=date(2026, 9, 4)),
        _deal(alice, "Long due", "lost", revisit_at=date(2026, 8, 1)),
        _deal(alice, "Tomorrow", "lost", revisit_at=date(2026, 9, 5)),
        _deal(alice, "No date", "lost"),
        _deal(alice, "Archived", "lost", revisit_at=date(2026, 8, 1), archived_at=NOW),
    )

    assert await _listed(client, alice, "revisit_deals") == ["Long due", "Today"]


# --- E · Activity ------------------------------------------------------------


async def test_activity_counts_what_happened_in_the_period(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    def done(subject: str, kind: str, at: str) -> Interaction:
        return Interaction(
            user_id=alice.id, subject=subject, kind=kind, occurred_at=berlin(at), done=True
        )

    await _seed(
        session_factory,
        done("Call 1", "call", "2026-09-01T10:00"),
        done("Call 2", "call", "2026-09-03T10:00"),
        done("Mail", "email", "2026-08-31T00:15"),  # Monday 00:15 local: this week.
        done("Sunday mail", "email", "2026-08-30T23:45"),  # last week
        # Planned, not happened: not work done.
        Interaction(
            user_id=alice.id, subject="Plan", kind="meeting", occurred_at=berlin("2026-09-05T10:00")
        ),
        _deal(alice, "New this week", since=berlin("2026-09-02T10:00")),
        _deal(alice, "New last month", since=berlin("2026-08-20T10:00")),
        Task(user_id=alice.id, title="This week", created=berlin("2026-09-01T10:00")),
        # Created long ago, finished this week: completed here, created there.
        Task(
            user_id=alice.id,
            title="Older",
            created=berlin("2026-07-15T10:00"),
            done=True,
            completed_at=berlin("2026-09-03T18:00"),
        ),
        Task(
            user_id=alice.id,
            title="Finished in August",
            created=berlin("2026-05-01T10:00"),
            done=True,
            completed_at=berlin("2026-08-10T10:00"),
        ),
        # Finished on Sunday night: last week's.
        Task(
            user_id=alice.id,
            title="Sunday",
            created=berlin("2026-05-01T10:00"),
            done=True,
            completed_at=berlin("2026-08-30T23:45"),
        ),
    )

    week = (await _metrics(client, alice, "week"))["activity"]
    assert week == {
        "interactions_by_kind": [
            {"kind": "call", "count": 2},
            {"kind": "meeting", "count": 0},
            {"kind": "event", "count": 0},
            {"kind": "email", "count": 1},
            {"kind": "letter", "count": 0},
            {"kind": "note", "count": 0},
            {"kind": "other", "count": 0},
        ],
        "interactions_by_direction": [
            {"direction": "outbound", "count": 3},
            {"direction": "inbound", "count": 0},
            {"direction": "internal", "count": 0},
        ],
        "deals_opened": 1,
        "tasks_created": 1,
        "tasks_completed": 1,
    }

    quarter = (await _metrics(client, alice, "quarter"))["activity"]
    assert quarter["deals_opened"] == 2
    assert quarter["tasks_created"] == 2
    assert quarter["tasks_completed"] == 3
    assert {k["kind"]: k["count"] for k in quarter["interactions_by_kind"]}["email"] == 2


async def test_interactions_by_direction_add_up_to_the_kinds(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _done(alice, "Out", "2026-08-01T10:00", kind="letter"),
        _done(alice, "In", "2026-08-02T10:00", kind="email", direction="inbound"),
        _done(alice, "In too", "2026-08-03T10:00", kind="call", direction="inbound"),
        _done(alice, "Planned", "2026-08-04T10:00", direction="internal", done=False),
    )

    activity = (await _metrics(client, alice))["activity"]

    assert activity["interactions_by_direction"] == [
        {"direction": "outbound", "count": 1},
        {"direction": "inbound", "count": 2},
        {"direction": "internal", "count": 0},
    ]
    assert sum(k["count"] for k in activity["interactions_by_kind"]) == 3


# --- F · Delivery ------------------------------------------------------------


def _project(account: Account, name: str, start: str, end: str | None = None, **f: Any) -> Project:
    return Project(
        user_id=account.id,
        name=name,
        start_date=date.fromisoformat(start),
        end_date=None if end is None else date.fromisoformat(end),
        **f,
    )


async def test_delivery_counts_each_deal_once_and_keeps_currencies_apart(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    shared = _deal(alice, "Shared", "running", value="10000.00")
    dollars = _deal(alice, "Dollars", "running", value="500.00", currency="USD")
    gone = _deal(alice, "Gone", "won", value="99999.00", archived_at=NOW)
    done = _deal(alice, "Done", "completed", value=None)
    await _seed(
        session_factory,
        _project(alice, "Phase one", "2026-08-01", deal=shared),
        _project(alice, "Phase two", "2026-09-01", "2026-09-04", deal=shared),
        _project(alice, "US work", "2026-09-04", deal=dollars),
        _project(alice, "Internal", "2026-08-01", "2026-12-31"),
        _project(alice, "Deal archived", "2026-08-01", deal=gone),
        _project(alice, "Archived", "2026-08-01", archived_at=NOW),
        _project(alice, "Not yet", "2026-09-05"),
        _project(alice, "Yesterday", "2026-08-01", "2026-09-03", deal=done),
        _project(alice, "Last quarter", "2026-05-01", "2026-06-30"),
        _project(alice, "First day", "2026-05-01", "2026-07-01"),
    )

    delivery = (await _metrics(client, alice))["delivery"]

    assert delivery["running"] == {
        "projects": 5,
        "without_deal": 2,
        "value": [
            {"currency": "EUR", "count": 1, "value": "10000.00", "open_ended": 0},
            {"currency": "USD", "count": 1, "value": "500.00", "open_ended": 0},
        ],
    }
    assert delivery["completed"] == {
        "projects": 2,
        "without_deal": 1,
        "value": [{"currency": "EUR", "count": 1, "value": "0.00", "open_ended": 1}],
    }


async def test_a_quiet_project_has_had_no_activity_in_thirty_days(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    # 30 days before 4 September is 5 August, from local midnight.
    inside, outside = berlin("2026-08-05T00:00"), berlin("2026-08-04T23:59")
    old = datetime(2026, 1, 1, tzinfo=BERLIN)
    # Planned ahead and never confirmed: the date passing is no activity.
    unconfirmed = _project(alice, "Never confirmed", "2026-07-01")

    def task(title: str, created: datetime = old, **fields: Any) -> Task:
        return Task(user_id=alice.id, title=title, created=created, **fields)

    worked = _project(alice, "Interaction", "2026-07-01")
    planned = _project(alice, "Planned only", "2026-07-01")
    stale = _project(alice, "Stale interaction", "2026-07-01")
    put_away = _project(alice, "Archived activity", "2026-07-01")
    await _seed(
        session_factory,
        _done(alice, "Call", "2026-08-05T00:00", projects=[worked]),
        _done(
            alice,
            "Planned call",
            "2026-09-01T10:00",
            done=False,
            created_at=berlin("2026-08-01T10:00"),
            projects=[unconfirmed],
        ),
        unconfirmed,
        _done(alice, "Next week", "2026-09-10T10:00", done=False, projects=[planned]),
        _done(alice, "Long ago", "2026-08-04T23:59", projects=[stale]),
        _done(alice, "Gone", "2026-09-01T10:00", archived_at=NOW, projects=[put_away]),
        _project(alice, "Silent", "2026-07-01"),
        _project(alice, "Task created", "2026-07-01", tasks=[task("New", inside)]),
        _project(
            alice,
            "Task completed",
            "2026-07-01",
            tasks=[task("Old", done=True, completed_at=inside)],
        ),
        _project(
            alice,
            "Stale tasks",
            "2026-07-01",
            tasks=[task("Older", outside, done=True, completed_at=outside)],
        ),
        _project(alice, "Just started", "2026-08-05"),
        _project(alice, "Started before", "2026-08-04"),
        _project(alice, "Ended", "2026-07-01", "2026-09-03"),
        worked,
        planned,
        stale,
        put_away,
    )

    assert await _listed(client, alice, "quiet_projects") == [
        "Archived activity",
        "Never confirmed",
        "Planned only",
        "Silent",
        "Stale interaction",
        "Stale tasks",
        "Started before",
    ]


# --- Trends ------------------------------------------------------------------


async def test_deals_opened_per_week_cover_ten_local_weeks_with_zeros(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        # This week (Monday 31 August), twice — one at 00:30 local on the
        # Monday, which is still Sunday in UTC.
        _deal(alice, "Monday night", since=berlin("2026-08-31T00:30")),
        _deal(alice, "Wednesday", since=berlin("2026-09-02T10:00")),
        # Sunday 23:30 local: last week.
        _deal(alice, "Sunday late", since=berlin("2026-08-30T23:30")),
        # The oldest week in the window, and the one before it (left out).
        _deal(alice, "Oldest", since=berlin("2026-06-29T09:00")),
        _deal(alice, "Too old", since=berlin("2026-06-28T09:00")),
        # Archived: put away, so not counted in any week.
        _deal(alice, "Archived", since=berlin("2026-09-01T09:00"), archived_at=NOW),
    )

    # The period does not matter: the series is always the last ten weeks.
    weekly = (await _metrics(client, alice, "year"))["trends"]["deals_opened_weekly"]

    assert len(weekly) == 10
    assert weekly[0] == {"start": "2026-06-29", "count": 1, "complete": True}
    assert weekly[-2] == {"start": "2026-08-24", "count": 1, "complete": True}
    assert weekly[-1] == {"start": "2026-08-31", "count": 2, "complete": False}
    assert sum(w["count"] for w in weekly) == 4
    assert [w["start"] for w in weekly][1:3] == ["2026-07-06", "2026-07-13"]


# --- Tenancy -----------------------------------------------------------------


def _everything(account: Account) -> list[Any]:
    """One of every row any metric counts, all of them inside every window."""
    deal = _deal(account, "Deal", "proposal", expected_close_date=date(2026, 9, 1))
    _event(deal, "lead", berlin("2026-09-01T09:00"))
    _event(deal, "proposal", berlin("2026-09-02T09:00"), "lead")
    won = _deal(account, "Won", "won", created_at=berlin("2026-09-01T08:00"))
    _event(won, "won", berlin("2026-09-02T09:00"))
    lost = _deal(
        account,
        "Lost",
        "lost",
        lost_category="price",
        source="referral",
        revisit_at=date(2026, 9, 1),
    )
    _event(lost, "lost", berlin("2026-09-02T09:00"), "lead")
    written_to = Contact(user_id=account.id, name="Written to")
    customer = Contact(
        user_id=account.id,
        name="Customer",
        lifecycle_status="customer",
        created_at=datetime(2026, 1, 1),
    )
    return [
        written_to,
        customer,
        _project(account, "Running", "2026-09-01", deal=won),
        _project(account, "Completed", "2026-07-01", "2026-09-01", deal=won),
        _project(account, "Quiet", "2026-07-01"),
        deal,
        won,
        lost,
        Task(
            user_id=account.id,
            title="Finished",
            created=berlin("2026-09-01T09:00"),
            done=True,
            completed_at=berlin("2026-09-02T09:00"),
        ),
        _deal(account, "Open-ended", "lead", value=None, currency="USD"),
        Task(
            user_id=account.id,
            title="Slipped",
            due_date=berlin("2026-09-01T10:00"),
            created=berlin("2026-09-01T09:00"),
        ),
        Interaction(
            user_id=account.id, subject="Never confirmed", occurred_at=berlin("2026-09-01T10:00")
        ),
        Interaction(
            user_id=account.id,
            subject="Call",
            kind="call",
            done=True,
            occurred_at=berlin("2026-09-02T10:00"),
        ),
        Interaction(
            user_id=account.id,
            subject="Letter",
            kind="letter",
            contacts=[written_to],
            done=True,
            occurred_at=berlin("2026-08-26T10:00"),
        ),
        Interaction(
            user_id=account.id,
            subject="Reply",
            kind="email",
            direction="inbound",
            done=True,
            occurred_at=berlin("2026-08-27T10:00"),
        ),
        Interaction(
            user_id=account.id,
            subject="Meeting",
            kind="meeting",
            done=True,
            occurred_at=berlin("2026-08-28T10:00"),
        ),
    ]


async def test_another_users_rows_are_absent_from_every_total(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    bob: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(session_factory, *_everything(alice))
    before = {p: await _metrics(client, alice, p) for p in ("week", "quarter", "year")}

    await _seed(session_factory, *_everything(bob), *_everything(bob))

    for period, body in before.items():
        assert await _metrics(client, alice, period) == body
    # And Bob's are his: twice Alice's counts, so nothing of hers leaked in.
    bob_body = await _metrics(client, bob)
    assert bob_body["attention"]["overdue_tasks"]["count"] == 2
    assert bob_body["velocity"]["sales_cycle"]["deals"] == 2
    # The fixture is worth something only if it shows up in Alice's totals.
    alice_body = before["quarter"]
    assert alice_body["pipeline"]["by_stage"]
    assert alice_body["pipeline"]["forecast"]
    assert alice_body["velocity"]["entered"]
    assert alice_body["velocity"]["sales_cycle"]["deals"] == 1
    assert alice_body["activity"]["tasks_completed"] == 1
    assert alice_body["outcomes"]["won"][0]["count"] == 1
    assert alice_body["outcomes"]["lost"][0]["count"] == 1
    assert bob_body["outcomes"]["won"][0]["count"] == 2
    assert alice_body["outcomes"]["lost_reasons"] == [{"category": "price", "count": 1}]
    assert [s["source"] for s in alice_body["outcomes"]["by_source"]] == ["referral", None]
    for row in ("revisit_deals", "awaiting_reply", "untouched_contacts"):
        assert alice_body["attention"][row]["count"] == 1
        assert bob_body["attention"][row]["count"] == 2
    directions = alice_body["activity"]["interactions_by_direction"]
    assert [d["count"] for d in directions] == [3, 1, 0]
    delivery = alice_body["delivery"]
    assert delivery["running"]["projects"] == 2
    assert delivery["completed"]["projects"] == 1
    assert delivery["quiet_projects"]["count"] == 1
    assert bob_body["delivery"]["running"]["projects"] == 4
    # The outreach group too: Bob's figures are twice Alice's, none of hers in them.
    outreach = alice_body["outreach"]
    assert outreach["last_week"]["letters_sent"] == 1
    assert outreach["last_week"]["inbound"] == 1
    assert outreach["last_week"]["conversations"] == 1
    assert outreach["overdue_tasks"] == 1
    assert bob_body["outreach"]["last_week"]["letters_sent"] == 2
    assert bob_body["outreach"]["overdue_tasks"] == 2


# --- G · Outreach ------------------------------------------------------------
#
# Today is Friday 4 September 2026. The last complete week is Monday 24 to
# Sunday 30 August; the 90 days run from 6 June up to, not including, today;
# the rates look back 180 days, to 8 March.


def _done(account: Account, subject: str, at: str, **fields: Any) -> Interaction:
    fields.setdefault("done", True)
    return Interaction(user_id=account.id, subject=subject, occurred_at=berlin(at), **fields)


async def _outreach(client: AsyncClient, account: Account, period: str = "quarter") -> Any:
    return (await _metrics(client, account, period))["outreach"]


async def test_a_first_inbound_call_is_the_reply_and_not_also_the_meeting(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    pinned_clock(berlin("2026-07-31T12:00"))
    dora = Contact(user_id=alice.id, name="Dora")
    await _seed(
        session_factory,
        dora,
        _done(
            alice,
            "Dora calls",
            "2026-06-10T10:00",
            kind="call",
            direction="inbound",
            contacts=[dora],
        ),
    )

    rates = (await _outreach(client, alice))["rates"]

    assert rates["reply_to_meeting"] == {"rate": 0.0, "advanced": 0, "out_of": 1}


async def test_the_windows_are_resolved_and_ignore_the_period(
    client: AsyncClient, alice: Account, pinned_clock: Callable[[datetime], None]
) -> None:
    body = await _outreach(client, alice)

    assert (body["last_week"]["start"], body["last_week"]["end"]) == ("2026-08-24", "2026-08-31")
    assert (body["last_90_days"]["start"], body["last_90_days"]["end"]) == (
        "2026-06-06",
        "2026-09-04",
    )
    assert (body["rates"]["start"], body["rates"]["end"]) == ("2026-03-08", "2026-09-04")
    assert await _outreach(client, alice, "week") == body
    assert await _outreach(client, alice, "year") == body


async def test_a_row_counts_in_the_week_it_falls_in_by_local_time(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    letter: dict[str, Any] = {"kind": "letter", "direction": "outbound"}
    await _seed(
        session_factory,
        _done(alice, "First minute", "2026-08-24T00:00", **letter),
        _done(alice, "Last minute", "2026-08-30T23:59", **letter),
        _done(alice, "Just before", "2026-08-23T23:59", **letter),
        _done(alice, "Just after", "2026-08-31T00:00", **letter),
        # Not done yet, archived, and not outbound: none is a letter sent.
        _done(alice, "Planned", "2026-08-25T10:00", done=False, **letter),
        _done(alice, "Archived", "2026-08-25T10:00", archived_at=NOW, **letter),
        _done(alice, "Received", "2026-08-25T10:00", kind="letter", direction="inbound"),
        _done(alice, "A mail", "2026-08-25T10:00", kind="email"),
    )

    body = await _outreach(client, alice)

    assert body["last_week"]["letters_sent"] == 2
    assert body["last_90_days"]["letters_sent"] == 4


async def test_the_ninety_days_end_at_the_start_of_today(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    inbound: dict[str, Any] = {"direction": "inbound", "kind": "email"}
    await _seed(
        session_factory,
        _done(alice, "Yesterday late", "2026-09-03T23:59", **inbound),
        _done(alice, "This morning", "2026-09-04T00:00", **inbound),
        _done(alice, "Oldest day", "2026-06-06T00:00", **inbound),
        _done(alice, "Day before that", "2026-06-05T23:59", **inbound),
    )

    body = await _outreach(client, alice)

    assert body["last_90_days"]["inbound"] == 2
    assert body["last_week"]["inbound"] == 0


async def test_conversations_are_meetings_and_calls_with_somebody_else(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _done(alice, "Call", "2026-08-25T10:00", kind="call"),
        _done(alice, "Meeting", "2026-08-25T11:00", kind="meeting", direction="inbound"),
        _done(alice, "Stand-up", "2026-08-25T12:00", kind="meeting", direction="internal"),
        _done(alice, "Mail", "2026-08-25T13:00", kind="email"),
        _done(alice, "Not yet", "2026-08-25T14:00", kind="call", done=False),
    )

    assert (await _outreach(client, alice))["last_week"]["conversations"] == 2


async def test_a_deal_moved_forward_counts_once_and_creation_and_loss_do_not(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    moved = _deal(alice, "Moved twice", "negotiation")
    _event(moved, "lead", berlin("2026-08-20T09:00"))
    _event(moved, "qualified", berlin("2026-08-25T09:00"), "lead")
    _event(moved, "proposal", berlin("2026-08-26T09:00"), "qualified")
    created = _deal(alice, "Created", "lead")
    _event(created, "lead", berlin("2026-08-25T09:00"))
    lost = _deal(alice, "Lost", "lost")
    _event(lost, "lost", berlin("2026-08-25T09:00"), "proposal")
    back = _deal(alice, "Moved back", "lead")
    _event(back, "lead", berlin("2026-08-25T09:00"), "proposal")
    old = _deal(alice, "Moved a month ago", "proposal")
    _event(old, "proposal", berlin("2026-07-25T09:00"), "lead")
    archived = _deal(alice, "Archived", "proposal", archived_at=NOW)
    _event(archived, "proposal", berlin("2026-08-25T09:00"), "lead")
    await _seed(session_factory, moved, created, lost, back, old, archived)

    body = await _outreach(client, alice)

    assert body["last_week"]["deals_moved_forward"] == 1
    assert body["last_90_days"]["deals_moved_forward"] == 2


async def test_new_conversations_are_counted_by_the_contacts_source(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    referred = Contact(user_id=alice.id, name="Referred", source="referral")
    unknown = Contact(user_id=alice.id, name="Unknown")
    known = Contact(user_id=alice.id, name="Known for a year", source="event")
    both = Contact(user_id=alice.id, name="Two meetings", source="referral")
    await _seed(
        session_factory,
        referred,
        unknown,
        known,
        both,
        _done(alice, "A", "2026-08-25T10:00", kind="call", contacts=[referred]),
        _done(alice, "B", "2026-08-25T10:00", kind="call", contacts=[unknown]),
        # Spoken to before: not a new conversation, this week or any.
        _done(alice, "C", "2026-01-10T10:00", kind="meeting", contacts=[known]),
        _done(alice, "D", "2026-08-26T10:00", kind="meeting", contacts=[known]),
        # Twice in the window is still one new contact.
        _done(alice, "E", "2026-08-25T10:00", kind="call", contacts=[both]),
        _done(alice, "F", "2026-08-27T10:00", kind="call", contacts=[both]),
    )

    week = (await _outreach(client, alice))["last_week"]

    assert week["conversations"] == 5
    assert week["new_conversations_by_source"] == [
        {"source": "referral", "count": 2},
        {"source": None, "count": 1},
    ]


async def test_open_offers_are_not_added_across_currencies(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _deal(alice, "Proposal", "proposal", value="1000.00"),
        _deal(alice, "Negotiation", "negotiation", value="500.00"),
        _deal(alice, "Dollars", "proposal", value="300.00", currency="USD"),
        _deal(alice, "Open-ended", "proposal", value=None),
        _deal(alice, "Qualified", "qualified", value="9999.00"),
        _deal(alice, "Archived", "proposal", value="9999.00", archived_at=NOW),
    )

    offers = (await _outreach(client, alice))["open_offers"]

    assert offers == [
        {"currency": "EUR", "count": 3, "value": "1500.00", "open_ended": 1},
        {"currency": "USD", "count": 1, "value": "300.00", "open_ended": 0},
    ]


async def test_overdue_tasks_are_the_briefings(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        Task(user_id=alice.id, title="Late", due_date=berlin("2026-09-03T23:59")),
        Task(user_id=alice.id, title="Today", due_date=berlin("2026-09-04T23:59")),
        Task(user_id=alice.id, title="Done", due_date=berlin("2026-09-01T10:00"), done=True),
    )

    assert (await _outreach(client, alice))["overdue_tasks"] == 1


async def test_a_rate_with_nothing_to_divide_by_is_null_and_still_has_its_counts(
    client: AsyncClient, alice: Account, pinned_clock: Callable[[datetime], None]
) -> None:
    rates = (await _outreach(client, alice))["rates"]

    for name in ("letter_to_reply", "reply_to_meeting", "meeting_to_offer", "offer_to_won"):
        assert rates[name] == {"rate": None, "advanced": 0, "out_of": 0}


async def test_the_four_rates_carry_both_counts(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    anna = Contact(user_id=alice.id, name="Anna")
    ben = Contact(user_id=alice.id, name="Ben")
    cara = Contact(user_id=alice.id, name="Cara")
    # Anna writes back to a letter, meets, and is sent an offer that is won.
    # Ben was written to and never answered. Cara's reply is from before the
    # window, so she is not counted as a first reply in it.
    sent_anna = _done(alice, "Letter to Anna", "2026-06-01T10:00", kind="letter", contacts=[anna])
    sent_ben = _done(alice, "Letter to Ben", "2026-06-02T10:00", kind="letter", contacts=[ben])
    offer = _deal(alice, "Anna's deal", "won")
    offer.contact = anna
    _event(offer, "lead", berlin("2026-06-05T09:00"))
    _event(offer, "proposal", berlin("2026-07-01T09:00"), "lead")
    _event(offer, "won", berlin("2026-07-20T09:00"), "proposal")
    stuck = _deal(alice, "Stuck", "proposal")
    stuck.contact = ben
    _event(stuck, "proposal", berlin("2026-08-01T09:00"), "lead")
    await _seed(
        session_factory,
        anna,
        ben,
        cara,
        sent_anna,
        sent_ben,
        _done(
            alice,
            "Anna answers",
            "2026-06-10T10:00",
            kind="email",
            direction="inbound",
            contacts=[anna],
        ),
        _done(alice, "Call with Anna", "2026-06-20T10:00", kind="call", contacts=[anna]),
        _done(alice, "Call with Ben", "2026-06-21T10:00", kind="call", contacts=[ben]),
        _done(
            alice,
            "Cara answers long ago",
            "2025-01-10T10:00",
            kind="email",
            direction="inbound",
            contacts=[cara],
        ),
        _done(alice, "Call with Cara", "2026-06-22T10:00", kind="call", contacts=[cara]),
        offer,
        stuck,
    )

    rates = (await _outreach(client, alice))["rates"]

    assert rates["letter_to_reply"] == {"rate": 0.5, "advanced": 1, "out_of": 2}
    assert rates["reply_to_meeting"] == {"rate": 1.0, "advanced": 1, "out_of": 1}
    # Anna, Ben and Cara were all first spoken to in the window; only Anna and
    # Ben have a deal that went to an offer afterwards.
    assert rates["meeting_to_offer"] == {"rate": 0.667, "advanced": 2, "out_of": 3}
    assert rates["offer_to_won"] == {"rate": 0.5, "advanced": 1, "out_of": 2}


async def test_keep_in_touch_due_is_the_size_of_the_list_and_only_the_users_own(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    bob: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    old = datetime(2026, 5, 1, 8, 0)
    await _seed(
        session_factory,
        Contact(user_id=alice.id, name="Due", keep_in_touch_days=30, created_at=old),
        Contact(user_id=alice.id, name="Also due", keep_in_touch_days=30, created_at=old),
        Contact(user_id=alice.id, name="Off", created_at=old),
        Contact(
            user_id=alice.id, name="Fresh", keep_in_touch_days=30, created_at=datetime(2026, 9, 1)
        ),
        Contact(user_id=bob.id, name="Bob's", keep_in_touch_days=30, created_at=old),
    )

    body = await _outreach(client, alice)
    listed = (await client.get("/keep-in-touch/", headers=alice.headers)).json()

    assert body["keep_in_touch_due"] == listed["total"] == 2
    assert (await _outreach(client, bob))["keep_in_touch_due"] == 1


async def test_partnerships_count_parties_and_those_with_a_recent_conversation(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    bob: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    acme = Organization(user_id=alice.id, name="ACME")
    quiet = Organization(user_id=alice.id, name="Quiet")
    anna = Contact(user_id=alice.id, name="Anna", relation_type="partner", organization=acme)
    # A second person at the same agency is not a second partnership.
    ben = Contact(user_id=alice.id, name="Ben", relation_type="partner", organization=acme)
    cleo = Contact(user_id=alice.id, name="Cleo", relation_type="partner", organization=quiet)
    solo = Contact(user_id=alice.id, name="Solo", relation_type="partner")
    gone = Contact(
        user_id=alice.id,
        name="Gone",
        relation_type="partner",
        archived_at=berlin("2026-08-01T09:00"),
    )
    customer = Contact(user_id=alice.id, name="Customer", relation_type="customer")
    theirs = Contact(user_id=bob.id, name="Theirs", relation_type="partner")
    await _seed(
        session_factory,
        anna,
        ben,
        cleo,
        solo,
        gone,
        customer,
        theirs,
        # Anna was spoken to this month; Cleo only left a note to self, Solo
        # last in the spring, and the customer does not count either way.
        _done(alice, "Coffee", "2026-08-20T10:00", kind="meeting", contacts=[anna]),
        _done(alice, "Note", "2026-08-25T10:00", direction="internal", contacts=[cleo]),
        _done(alice, "Spring", "2026-04-01T10:00", contacts=[solo]),
        _done(alice, "Sale", "2026-08-25T10:00", contacts=[customer]),
        _done(bob, "Theirs", "2026-08-25T10:00", contacts=[theirs]),
    )

    body = await _outreach(client, alice)

    assert body["partnerships"] == {"active": 1, "total": 3}
    assert (await _outreach(client, bob))["partnerships"] == {"active": 1, "total": 1}


# --- Sequences (#548) --------------------------------------------------------


def _sequence(
    account: Account,
    deal: Deal,
    *,
    status: str = "active",
    ended: str | None = None,
    task: Task | None = None,
) -> SequenceEnrollment:
    enrollment = SequenceEnrollment(
        user_id=account.id,
        deal_id=deal.id,
        template_name="Letters",
        status=status,
        started_at=berlin("2026-06-01T09:00"),
        ended_at=berlin(ended) if ended else None,
    )
    enrollment.steps = [
        SequenceEnrollmentStep(
            position=1,
            offset_days=0,
            channel="letter",
            title="Step",
            status="open" if task is not None else "done",
            task_id=task.id if task is not None else None,
        )
    ]
    return enrollment


async def test_replied_sequences_are_counted_by_the_day_they_ended(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    bob: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    deals = [_deal(alice, f"Deal {n}") for n in range(5)]
    theirs = _deal(bob, "Theirs")
    await _seed(session_factory, *deals, theirs)
    await _seed(
        session_factory,
        _sequence(alice, deals[0], status="replied", ended="2026-08-26T10:00"),
        _sequence(alice, deals[1], status="replied", ended="2026-07-01T10:00"),
        _sequence(alice, deals[2], status="stopped", ended="2026-08-26T10:00"),
        _sequence(alice, deals[3], status="replied", ended="2026-05-01T10:00"),
        _sequence(bob, theirs, status="replied", ended="2026-08-26T10:00"),
    )

    body = await _outreach(client, alice)

    assert body["last_week"]["sequences_replied"] == 1
    assert body["last_90_days"]["sequences_replied"] == 2


async def test_sequence_steps_due_count_until_next_monday_and_include_overdue_ones(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    deals = [_deal(alice, f"Deal {n}") for n in range(6)]
    tasks = [
        Task(
            id=uuid.uuid4(), user_id=alice.id, title="Overdue", due_date=berlin("2026-09-01T23:59")
        ),
        Task(
            id=uuid.uuid4(), user_id=alice.id, title="Sunday", due_date=berlin("2026-09-06T23:59")
        ),
        Task(
            id=uuid.uuid4(), user_id=alice.id, title="Monday", due_date=berlin("2026-09-07T00:00")
        ),
        Task(
            id=uuid.uuid4(),
            user_id=alice.id,
            title="Done",
            due_date=berlin("2026-09-02T23:59"),
            done=True,
        ),
        Task(
            id=uuid.uuid4(),
            user_id=alice.id,
            title="Archived",
            due_date=berlin("2026-09-02T23:59"),
            archived_at=NOW,
        ),
        Task(id=uuid.uuid4(), user_id=alice.id, title="Plain", due_date=berlin("2026-09-02T23:59")),
    ]
    await _seed(session_factory, *deals, *tasks)
    await _seed(
        session_factory,
        *(_sequence(alice, d, task=t) for d, t in zip(deals[:5], tasks[:5], strict=True)),
    )

    body = await _outreach(client, alice)

    assert body["sequence_steps_due"] == 2
