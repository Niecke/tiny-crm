"""The morning briefing: what it picks up, how it reads, and that it leaves.

Rows are written straight through the models rather than the API — this is
not an endpoint, and the interesting cases are about *when* things fall
relative to a day boundary in the operator's timezone, which is easier to
control with explicit timestamps than through the form's conventions.

The clock is pinned to 07:00 Berlin time on Friday 4 September 2026, which is
05:00 UTC — early enough that "today in Berlin" and "today in UTC" agree on
the date but not on where the day starts.
"""

from __future__ import annotations

import io
import re
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.users import User
from app.briefing import (
    KEEP_IN_TOUCH_LISTED,
    MAX_LINES,
    Briefing,
    DayWindow,
    PermanentSlackError,
    SlackDeliveryError,
    TransientSlackError,
    briefing_mail,
    briefing_sections,
    briefing_summary,
    escape,
    gather_briefing,
    post_to_slack,
    render_slack,
    send_briefings,
)
from app.config import settings
from app.keep_in_touch import DueContact
from app.main import app
from app.models.capture import Capture
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.interaction import Interaction
from app.models.organization import Organization
from app.models.project import Project
from app.models.sequence import SequenceEnrollment, SequenceEnrollmentStep
from app.models.task import Task
from app.models.watch import Watch
from app.routers.briefing import current_time
from tests.conftest import Account

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 9, 4, 7, 0, tzinfo=BERLIN)  # Friday, 05:00Z
WINDOW = DayWindow.containing(NOW, BERLIN)


def berlin(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=BERLIN)


async def _seed(session_factory: async_sessionmaker[AsyncSession], *rows: Any) -> None:
    async with session_factory() as session:
        session.add_all(rows)
        await session.commit()


async def _briefing_for(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> Briefing:
    async with session_factory() as session:
        user = await session.get(User, account.id)
        assert user is not None
        return await gather_briefing(session, user, WINDOW)


def _task(account: Account, title: str, due: datetime | None, **fields: Any) -> Task:
    """A task as the database hands one back.

    `priority` and `done` are NOT NULL with Python-side defaults, which are
    applied on flush — so an object built here and never flushed would carry
    None where a real row carries 0, and the rendering tests would be
    asserting against a state that cannot reach production.
    """
    fields.setdefault("priority", 0)
    fields.setdefault("done", False)
    return Task(user_id=account.id, title=title, due_date=due, **fields)


def _interaction(account: Account, subject: str, at: datetime, **fields: Any) -> Interaction:
    return Interaction(user_id=account.id, subject=subject, occurred_at=at, **fields)


def _watch(account: Account, name: str, due: datetime, **fields: Any) -> Watch:
    return Watch(
        user_id=account.id,
        name=name,
        url=f"https://example.com/{name}",
        recurrence_rule="weekly",
        next_due_at=due,
        **fields,
    )


def _capture(account: Account, raw: str, created_at: datetime, **fields: Any) -> Capture:
    return Capture(
        user_id=account.id,
        raw=raw,
        name=raw,
        created_at=created_at,
        **fields,
    )


def _deal(account: Account, title: str, since: datetime, **fields: Any) -> Deal:
    """A deal that entered its current stage at `since`.

    Built directly, not through `apply_stage`: the age is the thing under
    test, and the router would stamp it with the real clock.
    """
    fields.setdefault("stage", "proposal")
    return Deal(user_id=account.id, title=title, stage_changed_at=since, **fields)


# --- The day boundary --------------------------------------------------------


def test_the_window_is_the_operators_calendar_day() -> None:
    assert WINDOW.today.isoformat() == "2026-09-04"
    # Local midnight in September is 22:00Z the evening before.
    assert WINDOW.start == datetime(2026, 9, 3, 22, 0, tzinfo=UTC)
    assert WINDOW.end == datetime(2026, 9, 4, 22, 0, tzinfo=UTC)


def test_a_utc_moment_late_in_the_evening_is_already_tomorrow_locally() -> None:
    # 23:30Z on the 3rd is 01:30 Berlin on the 4th: the window is the 4th.
    window = DayWindow.containing(datetime(2026, 9, 3, 23, 30, tzinfo=UTC), BERLIN)
    assert window.today.isoformat() == "2026-09-04"


def test_days_late_counts_calendar_days_not_full_periods() -> None:
    # Filed as 23:59 yesterday, seven hours ago: one day late, not zero.
    assert WINDOW.days_late(berlin("2026-09-03T23:59")) == 1
    assert WINDOW.days_late(berlin("2026-09-01T09:00")) == 3
    assert WINDOW.days_late(berlin("2026-09-04T00:00")) == 0
    assert WINDOW.days_late(berlin("2026-09-05T00:00")) == 0


# --- What is gathered --------------------------------------------------------


async def test_tasks_split_into_overdue_and_due_today(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _seed(
        session_factory,
        _task(alice, "Slipped last week", berlin("2026-08-28T23:59")),
        _task(alice, "Slipped yesterday", berlin("2026-09-03T23:59")),
        # 23:59 local is 21:59Z — still today here, and the whole reason the
        # window is not computed in UTC.
        _task(alice, "Due tonight", berlin("2026-09-04T23:59")),
        _task(alice, "Due first thing", berlin("2026-09-04T00:30"), priority=2),
        _task(alice, "Due tomorrow", berlin("2026-09-05T00:30")),
        _task(alice, "No date", None),
        _task(alice, "Already done", berlin("2026-09-01T23:59"), done=True),
        _task(bob, "Bob's overdue", berlin("2026-09-01T23:59")),
    )

    briefing = await _briefing_for(session_factory, alice)

    # Most overdue first.
    assert [t.title for t in briefing.overdue_tasks] == ["Slipped last week", "Slipped yesterday"]
    # High priority first within the day.
    assert [t.title for t in briefing.tasks_today] == ["Due first thing", "Due tonight"]


async def test_planned_interactions_today_and_the_ones_never_confirmed(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _seed(
        session_factory,
        _interaction(alice, "Kickoff", berlin("2026-09-04T10:00"), kind="meeting"),
        _interaction(alice, "Send the deck", berlin("2026-09-04T09:00"), kind="email"),
        _interaction(alice, "Late-night call", berlin("2026-09-04T23:30"), kind="call"),
        _interaction(alice, "Already happened", berlin("2026-09-04T08:00"), done=True),
        _interaction(alice, "Next week", berlin("2026-09-07T10:00")),
        # Planned, its time passed, never ticked: the log says it happened
        # and nobody confirmed it.
        _interaction(alice, "Forgotten follow-up", berlin("2026-09-01T11:00")),
        # Logged after the fact — the form marks those done on the way in.
        _interaction(alice, "Logged note", berlin("2026-09-01T12:00"), done=True),
        _interaction(bob, "Bob's meeting", berlin("2026-09-04T10:00")),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [i.subject for i in briefing.interactions_today] == [
        "Send the deck",
        "Kickoff",
        "Late-night call",
    ]
    assert [i.subject for i in briefing.unconfirmed_interactions] == ["Forgotten follow-up"]


async def test_watches_due_today_or_overdue_and_never_a_paused_one(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _seed(
        session_factory,
        # Due this afternoon: belongs in this morning's briefing, not
        # tomorrow's as overdue. The API's ?due=true would not list it yet.
        _watch(alice, "karriere", berlin("2026-09-04T15:00")),
        _watch(
            alice, "ted", berlin("2026-08-30T09:00"), last_checked_at=berlin("2026-08-23T09:00")
        ),
        _watch(alice, "paused", berlin("2026-08-01T09:00"), active=False),
        _watch(alice, "next-week", berlin("2026-09-08T09:00")),
        _watch(bob, "bobs", berlin("2026-08-01T09:00")),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [w.name for w in briefing.watches_due] == ["ted", "karriere"]


async def test_captures_waiting_are_listed_oldest_first(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    """No date filter: a capture has no due date, which is why it is here."""
    await _seed(
        session_factory,
        _capture(alice, "recent", berlin("2026-09-04T06:00")),
        _capture(alice, "ancient", berlin("2026-07-14T09:00")),
        _capture(alice, "already written to", berlin("2026-08-01T09:00"), status="converted"),
        _capture(alice, "decided against", berlin("2026-08-02T09:00"), status="dismissed"),
        _capture(bob, "bobs", berlin("2026-07-01T09:00")),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [c.raw for c in briefing.captures_waiting] == ["ancient", "recent"]


async def test_captures_alone_make_a_briefing_worth_sending(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    """Otherwise the one thing with no other way to resurface stays silent."""
    await _seed(session_factory, _capture(alice, "Jane Doe", berlin("2026-08-20T09:00")))

    briefing = await _briefing_for(session_factory, alice)

    assert not briefing.is_empty


async def test_a_waiting_capture_says_how_long_it_has_waited(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _seed(
        session_factory,
        _capture(alice, "Jane Doe", berlin("2026-08-20T09:00"), url="https://example.com/jane"),
        _capture(alice, "John Roe", berlin("2026-09-03T09:00")),
        _capture(alice, "Today Person", berlin("2026-09-04T06:00")),
    )

    briefing = await _briefing_for(session_factory, alice)
    payload = render_slack(briefing)
    text = _text_of(payload)

    assert "People to write to" in text
    assert "waiting 15 days" in text
    # Singular, not "1 days".
    assert "waiting 1 day" in text
    # Captured this morning: no age claim at all.
    assert "Today Person" in text
    # The link is clickable when there is one.
    assert "<https://example.com/jane|Jane Doe>" in text
    # And the preview line counts them.
    assert "3 to write" in payload["text"]


async def test_open_deals_with_no_next_step_are_listed_longest_waiting_first(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    quiet = _deal(alice, "Quiet proposal", berlin("2026-08-01T09:00"))
    older = _deal(alice, "Older lead", berlin("2026-07-01T09:00"), stage="lead")
    tasked = _deal(alice, "Has a task", berlin("2026-06-01T09:00"))
    undated = _deal(alice, "Has an undated task", berlin("2026-06-01T09:00"))
    finished_task = _deal(alice, "Task already done", berlin("2026-08-15T09:00"))
    meeting_next_week = _deal(alice, "Meeting next week", berlin("2026-06-01T09:00"))
    meeting_this_morning = _deal(alice, "Meeting this morning", berlin("2026-06-01T09:00"))
    only_history = _deal(alice, "Only past calls", berlin("2026-08-20T09:00"))
    running = _deal(alice, "Running engagement", berlin("2026-05-01T09:00"), stage="running")
    lost = _deal(alice, "Lost", berlin("2026-05-01T09:00"), stage="lost")
    # Not sent yet: nobody owes an answer, so there is nothing to chase (#255).
    unsent = _deal(alice, "Unsent letter", berlin("2026-04-01T09:00"), stage="draft")
    await _seed(
        session_factory,
        quiet,
        older,
        tasked,
        undated,
        finished_task,
        meeting_next_week,
        meeting_this_morning,
        only_history,
        running,
        lost,
        unsent,
        _deal(bob, "Bob's quiet deal", berlin("2026-05-01T09:00")),
        _task(alice, "Chase", berlin("2026-09-01T23:59"), deal=tasked),
        _task(alice, "Someday", None, deal=undated),
        _task(alice, "Sent it", berlin("2026-08-20T23:59"), deal=finished_task, done=True),
        _interaction(alice, "Workshop", berlin("2026-09-08T10:00"), deals=[meeting_next_week]),
        # 06:00 today, an hour before the briefing, not yet ticked: on today's
        # calendar, so the deal has not been forgotten.
        _interaction(alice, "Early call", berlin("2026-09-04T06:00"), deals=[meeting_this_morning]),
        # Yesterday and never confirmed: that is the "planned, never
        # confirmed" section's problem — it is not a next step.
        _interaction(alice, "Missed call", berlin("2026-09-03T10:00"), deals=[only_history]),
        _interaction(alice, "Intro", berlin("2026-08-20T10:00"), deals=[only_history], done=True),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [d.title for d in briefing.stalled_deals] == [
        "Older lead",
        "Quiet proposal",
        "Task already done",
        "Only past calls",
    ]


async def test_a_stalled_deal_alone_makes_a_briefing_worth_sending(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _seed(session_factory, _deal(alice, "Forgotten", berlin("2026-08-01T09:00")))

    briefing = await _briefing_for(session_factory, alice)

    assert not briefing.is_empty


async def test_a_stalled_deal_says_who_it_is_with_and_how_long_it_has_sat(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    """The issue's done-when: seed a forgotten deal, and the briefing names it."""
    maria = Contact(user_id=alice.id, name="Maria")
    acme = Organization(user_id=alice.id, name="ACME & Sons")
    await _seed(
        session_factory,
        _deal(
            alice,
            "Website <relaunch>",
            berlin("2026-08-23T09:00"),
            contact=maria,
            organization=acme,
        ),
        _deal(alice, "Tender", berlin("2026-09-03T15:00"), stage="qualified", organization=acme),
        _deal(alice, "Inbound enquiry", berlin("2026-09-04T06:30"), stage="lead"),
    )

    briefing = await _briefing_for(session_factory, alice)
    payload = render_slack(briefing)
    text = _text_of(payload)

    assert "*Deals with no next step* (3)" in text
    assert "• *Website &lt;relaunch&gt;* · Maria · ACME &amp; Sons · _12 days in proposal_" in text
    # Singular, not "1 days".
    assert "• *Tender* · ACME &amp; Sons · _1 day in qualified_" in text
    # Entered this morning, with nobody named on it yet.
    assert "• *Inbound enquiry* · _in lead since today_" in text
    # The notification preview counts them, or they never show in it.
    assert payload["text"] == "Fri 4 Sep: 3 with no next step"


async def test_deals_past_their_expected_close_are_listed_furthest_past_first(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    since = berlin("2026-06-01T09:00")
    await _seed(
        session_factory,
        _deal(alice, "Expired", since, stage="negotiation", expected_close_date=date(2026, 9, 3)),
        _deal(alice, "Long expired", since, expected_close_date=date(2026, 7, 1)),
        # Today is not past yet.
        _deal(alice, "Closing today", since, expected_close_date=date(2026, 9, 4)),
        _deal(alice, "No date", since, stage="lead"),
        # Decided either way: the forecast was answered, not missed.
        _deal(alice, "Lost late", since, stage="lost", expected_close_date=date(2026, 8, 1)),
        _deal(alice, "Won late", since, stage="won", expected_close_date=date(2026, 8, 1)),
        # A date on a letter that has not been sent is a plan (#255).
        _deal(alice, "Unsent", since, stage="draft", expected_close_date=date(2026, 8, 1)),
        _deal(
            alice,
            "Put away",
            since,
            expected_close_date=date(2026, 8, 1),
            archived_at=berlin("2026-08-15T09:00"),
        ),
        _deal(bob, "Bob's", since, expected_close_date=date(2026, 8, 1)),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [d.title for d in briefing.overdue_deals] == ["Long expired", "Expired"]


async def test_a_deal_is_past_its_close_date_on_the_operators_day_not_utcs(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _seed(
        session_factory,
        _deal(
            alice, "Due the 4th", berlin("2026-06-01T09:00"), expected_close_date=date(2026, 9, 4)
        ),
    )

    async with session_factory() as session:
        user = await session.get(User, alice.id)
        assert user is not None
        # 23:30Z on the 4th is already the 5th in Berlin.
        late = DayWindow.containing(datetime(2026, 9, 4, 23, 30, tzinfo=UTC), BERLIN)
        briefing = await gather_briefing(session, user, late)

    assert [d.title for d in briefing.overdue_deals] == ["Due the 4th"]
    assert (await _briefing_for(session_factory, alice)).overdue_deals == []


async def test_an_expired_forecast_says_who_it_is_with_and_by_how_much(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    maria = Contact(user_id=alice.id, name="Maria")
    acme = Organization(user_id=alice.id, name="ACME & Sons")
    # Each has a task, so none of them is also in "no next step".
    relaunch = _deal(
        alice,
        "Website <relaunch>",
        berlin("2026-08-01T09:00"),
        contact=maria,
        organization=acme,
        expected_close_date=date(2026, 8, 23),
    )
    tender = _deal(
        alice,
        "Tender",
        berlin("2026-08-01T09:00"),
        stage="negotiation",
        expected_close_date=date(2026, 9, 3),
    )
    await _seed(
        session_factory,
        relaunch,
        tender,
        _task(alice, "Chase", berlin("2026-09-10T23:59"), deal=relaunch),
        _task(alice, "Call", berlin("2026-09-10T23:59"), deal=tender),
    )

    briefing = await _briefing_for(session_factory, alice)
    payload = render_slack(briefing)
    text = _text_of(payload)

    assert not briefing.is_empty
    assert "*Deals past expected close* (2)" in text
    assert (
        "• *Website &lt;relaunch&gt;* · Maria · ACME &amp; Sons · proposal"
        " · _12 days past expected close_" in text
    )
    # Singular, not "1 days".
    assert "• *Tender* · negotiation · _1 day past expected close_" in text
    # The notification preview counts them, or they never show in it.
    assert payload["text"] == "Fri 4 Sep: 2 past expected close"


def _tender(account: Account, title: str, deadline: datetime | None, **fields: Any) -> Deal:
    """An open tender closing at `deadline`. A draft by default, so it is never
    also a deal with no next step and the tender section is tested alone."""
    fields.setdefault("stage", "draft")
    fields.setdefault("deal_kind", "tender")
    return _deal(account, title, berlin("2026-08-01T09:00"), submission_deadline=deadline, **fields)


async def test_tender_deadlines_from_today_to_two_weeks_out_are_listed_soonest_first(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _seed(
        session_factory,
        _tender(alice, "In 13 days", berlin("2026-09-17T12:00"), stage="proposal"),
        _tender(alice, "This morning", berlin("2026-09-04T00:30")),
        _tender(alice, "Undecided", berlin("2026-09-10T10:00")),
        # Left out:
        _tender(alice, "Closed last night", berlin("2026-09-03T23:59")),
        _tender(alice, "In 14 days", berlin("2026-09-18T00:00")),
        _tender(
            alice, "No bid", berlin("2026-09-08T10:00"), fit="no", fit_reason="Labour leasing."
        ),
        _tender(alice, "Lost", berlin("2026-09-08T10:00"), stage="lost"),
        _tender(alice, "Won", berlin("2026-09-08T10:00"), stage="won"),
        _tender(
            alice, "Archived", berlin("2026-09-08T10:00"), archived_at=berlin("2026-09-01T09:00")
        ),
        _tender(alice, "Not a tender", berlin("2026-09-08T10:00"), deal_kind="direct"),
        _tender(alice, "No deadline", None),
        _tender(bob, "Bob's tender", berlin("2026-09-08T10:00")),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [d.title for d in briefing.tender_deadlines] == [
        "This morning",
        "Undecided",
        "In 13 days",
    ]


async def test_a_tender_deadline_alone_makes_a_briefing_worth_sending(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _seed(session_factory, _tender(alice, "BBG IT-DL", berlin("2026-09-10T10:00")))

    briefing = await _briefing_for(session_factory, alice)

    assert [d.title for d in briefing.stalled_deals] == []
    assert not briefing.is_empty


async def test_a_tender_deadline_is_today_on_the_operators_day_not_utcs(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    # 00:30 Berlin on the 5th is 22:30Z on the 4th.
    await _seed(session_factory, _tender(alice, "Early close", berlin("2026-09-05T00:30")))

    async with session_factory() as session:
        user = await session.get(User, alice.id)
        assert user is not None
        # 23:30Z on the 4th is already the 5th in Berlin: the deadline is
        # today, though UTC would call it yesterday and leave it out.
        late = DayWindow.containing(datetime(2026, 9, 4, 23, 30, tzinfo=UTC), BERLIN)
        briefing = await gather_briefing(session, user, late)

    assert [d.title for d in briefing.tender_deadlines] == ["Early close"]
    assert late.days_until(briefing.tender_deadlines[0].submission_deadline or NOW) == 0


async def test_a_tender_deadline_says_for_whom_and_exactly_when_and_comes_first(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    bbg = Organization(user_id=alice.id, name="BBG & Partner")
    await _seed(
        session_factory,
        _tender(
            alice,
            "IT-DL <Rahmen>",
            # 08:00Z is 10:00 in Berlin: the line says the operator's time.
            datetime(2026, 9, 10, 8, 0, tzinfo=UTC),
            organization=bbg,
            fit="solo",
            fit_reason="Our stack.",
        ),
        _tender(alice, "Closes tonight", berlin("2026-09-04T12:00")),
        _task(alice, "Slipped", berlin("2026-09-02T23:59")),
    )

    briefing = await _briefing_for(session_factory, alice)
    payload = render_slack(briefing)
    text = _text_of(payload)

    assert (
        "• *IT-DL &lt;Rahmen&gt;* · BBG &amp; Partner · Thu 10 Sep 10:00 · _in 6 days_ · bid solo"
        in text
    )
    assert "• *Closes tonight* · Fri 04 Sep 12:00 · _today_" in text
    sections = [b["text"]["text"] for b in payload["blocks"] if b["type"] == "section"]
    assert sections[0].startswith("*Tender deadlines* (2)")
    assert payload["text"] == "Fri 4 Sep: 2 tender deadlines · 1 overdue"


async def test_lost_deals_due_for_a_second_look_are_listed_oldest_date_first(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    since = berlin("2026-06-01T09:00")
    await _seed(
        session_factory,
        _deal(alice, "Due today", since, stage="lost", revisit_at=date(2026, 9, 4)),
        _deal(alice, "Due long ago", since, stage="lost", revisit_at=date(2026, 8, 1)),
        # Not yet.
        _deal(alice, "Next week", since, stage="lost", revisit_at=date(2026, 9, 11)),
        _deal(alice, "Never", since, stage="lost"),
        # Reopened: live again, nothing to revisit. apply_stage clears the
        # date; this row proves the query does not lean on that alone.
        _deal(alice, "Reopened", since, stage="proposal", revisit_at=date(2026, 8, 1)),
        _deal(
            alice,
            "Put away",
            since,
            stage="lost",
            revisit_at=date(2026, 8, 1),
            archived_at=berlin("2026-08-15T09:00"),
        ),
        _deal(bob, "Bob's", since, stage="lost", revisit_at=date(2026, 8, 1)),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [d.title for d in briefing.revisit_deals] == ["Due long ago", "Due today"]


async def test_a_lost_deal_to_revisit_alone_makes_a_briefing_worth_sending(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _seed(
        session_factory,
        _deal(alice, "Not this quarter", NOW, stage="lost", revisit_at=date(2026, 9, 4)),
    )

    assert not (await _briefing_for(session_factory, alice)).is_empty


async def test_a_lost_deal_is_due_for_revisit_on_the_operators_day_not_utcs(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _seed(
        session_factory,
        _deal(
            alice,
            "Revisit the 5th",
            berlin("2026-06-01T09:00"),
            stage="lost",
            revisit_at=date(2026, 9, 5),
        ),
    )

    async with session_factory() as session:
        user = await session.get(User, alice.id)
        assert user is not None
        # 23:30Z on the 4th is already the 5th in Berlin.
        late = DayWindow.containing(datetime(2026, 9, 4, 23, 30, tzinfo=UTC), BERLIN)
        briefing = await gather_briefing(session, user, late)

    assert [d.title for d in briefing.revisit_deals] == ["Revisit the 5th"]
    assert (await _briefing_for(session_factory, alice)).revisit_deals == []


async def test_a_lost_deal_to_revisit_says_who_why_and_since_when(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    maria = Contact(user_id=alice.id, name="Maria")
    acme = Organization(user_id=alice.id, name="ACME & Sons")
    await _seed(
        session_factory,
        _deal(
            alice,
            "Website <relaunch>",
            berlin("2026-06-01T09:00"),
            stage="lost",
            contact=maria,
            organization=acme,
            lost_category="no_response",
            revisit_at=date(2026, 8, 23),
        ),
        _deal(alice, "Tender", NOW, stage="lost", revisit_at=date(2026, 9, 4)),
    )

    payload = render_slack(await _briefing_for(session_factory, alice))
    text = _text_of(payload)

    assert "*Lost deals to revisit* (2)" in text
    assert (
        "• *Website &lt;relaunch&gt;* · Maria · ACME &amp; Sons · lost on no response"
        " · _due for a second look for 12 days_" in text
    )
    # No category, and due today.
    assert "• *Tender* · _due for a second look today_" in text
    assert payload["text"] == "Fri 4 Sep: 2 to revisit"


async def test_contacts_to_keep_in_touch_with_make_a_section_in_slack(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _seed(
        session_factory,
        Contact(
            user_id=alice.id,
            name="Maria",
            keep_in_touch_days=30,
            created_at=datetime(2026, 7, 5, 8, 0),
        ),
        Contact(
            user_id=bob.id,
            name="Bob's",
            keep_in_touch_days=30,
            created_at=datetime(2026, 7, 5, 8, 0),
        ),
    )

    briefing = await _briefing_for(session_factory, alice)
    payload = render_slack(briefing)
    text = _text_of(payload)

    assert not briefing.is_empty
    assert "*Keep in touch* (1)" in text
    assert "• *Maria* · _61 days quiet_ · due to hear from you" in text
    assert payload["text"] == "Fri 4 Sep: 1 to keep in touch"
    assert "Bob" not in text


async def test_a_contact_whose_only_reason_is_a_lost_deal_stays_in_that_section(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    maria = Contact(user_id=alice.id, name="Maria", created_at=datetime(2026, 7, 5, 8, 0))
    await _seed(
        session_factory,
        _deal(
            alice,
            "Not this quarter",
            berlin("2026-06-01T09:00"),
            stage="lost",
            contact=maria,
            revisit_at=date(2026, 9, 1),
        ),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [d.title for d in briefing.revisit_deals] == ["Not this quarter"]
    assert briefing.keep_in_touch == []
    assert "Keep in touch" not in _text_of(render_slack(briefing))


async def test_a_finished_project_is_a_reason_to_keep_in_touch_with_its_name_on_the_line(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    maria = Contact(user_id=alice.id, name="Maria", created_at=datetime(2025, 1, 5, 8, 0))
    project = Project(
        user_id=alice.id, name="Portal", start_date=date(2025, 1, 1), end_date=date(2025, 12, 1)
    )
    project.contacts.append(maria)
    await _seed(session_factory, maria, project)

    text = _text_of(render_slack(await _briefing_for(session_factory, alice)))

    assert "project finished, gone quiet · project Portal" in text


async def test_a_clear_day_is_empty(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await _seed(session_factory, _task(alice, "Someday", None))

    briefing = await _briefing_for(session_factory, alice)

    assert briefing.is_empty


# --- How it reads ------------------------------------------------------------


def _text_of(payload: dict[str, Any]) -> str:
    """Every mrkdwn string in the message, joined — enough to assert on."""
    parts: list[str] = []
    for block in payload["blocks"]:
        if "text" in block:
            parts.append(block["text"]["text"])
        for element in block.get("elements", []):
            parts.append(element["text"])
    return "\n".join(parts)


def _user(account: Account, name: str | None = None) -> User:
    return User(id=account.id, email=account.email, hashed_password="x", name=name)


def test_mrkdwn_control_characters_are_escaped() -> None:
    assert escape("<urgent> A & B > C") == "&lt;urgent&gt; A &amp; B &gt; C"


def test_the_message_says_who_and_what_and_how_late(alice: Account) -> None:
    contact = Contact(user_id=alice.id, name="Maria <ACME>")
    briefing = Briefing(
        user=_user(alice, name="Alice"),
        window=WINDOW,
        overdue_tasks=[
            _task(
                alice,
                "Chase the proposal",
                berlin("2026-09-01T23:59"),
                priority=2,
                contact=contact,
                recurrence_rule="weekly",
            )
        ],
        interactions_today=[
            Interaction(
                user_id=alice.id,
                subject="Kickoff",
                kind="meeting",
                occurred_at=berlin("2026-09-04T10:00"),
                duration_minutes=45,
                contacts=[contact],
            )
        ],
        watches_due=[
            Watch(
                user_id=alice.id,
                name="TED",
                url="https://ted.europa.eu/search?q=a|b",
                recurrence_rule="weekly",
                next_due_at=berlin("2026-08-30T09:00"),
                last_checked_at=berlin("2026-08-23T09:00"),
            )
        ],
    )

    payload = render_slack(briefing, app_url="https://crm.example.com")
    text = _text_of(payload)

    assert payload["blocks"][0]["text"]["text"] == "Friday, 4 September 2026"
    assert "❗ *Chase the proposal* · Maria &lt;ACME&gt; · _3 days overdue_ · repeats" in text
    # Time in the operator's zone, not the 08:00Z the database holds.
    assert "10:00 · *Kickoff* · meeting · with Maria &lt;ACME&gt; · 45 min" in text
    # A source is a link, and the one character that would cut the URL short
    # is encoded.
    assert "<https://ted.europa.eu/search?q=a%7Cb|TED> · _5 days overdue_" in text
    assert "for Alice · <https://crm.example.com|Open tinyCRM>" in text
    # The notification preview carries the counts on its own.
    assert payload["text"] == "Fri 4 Sep: 1 overdue · 1 on the calendar · 1 to sweep"


def test_a_clear_day_still_produces_a_message(alice: Account) -> None:
    payload = render_slack(Briefing(user=_user(alice), window=WINDOW))

    assert "Clear day" in _text_of(payload)
    assert "for alice@example.com" in _text_of(payload)
    assert payload["text"] == "Fri 4 Sep: nothing due"


def test_a_long_section_is_capped_with_a_count_of_the_rest(alice: Account) -> None:
    briefing = Briefing(
        user=_user(alice),
        window=WINDOW,
        overdue_tasks=[
            _task(alice, f"Task {n:02d}", berlin("2026-09-01T23:59")) for n in range(MAX_LINES + 5)
        ],
    )

    text = _text_of(render_slack(briefing))

    assert f"*Overdue* ({MAX_LINES + 5})" in text
    assert f"Task {MAX_LINES - 1:02d}" in text
    assert f"Task {MAX_LINES:02d}" not in text
    assert "…and 5 more" in text


def test_a_never_swept_source_says_so_rather_than_counting_days(alice: Account) -> None:
    briefing = Briefing(
        user=_user(alice),
        window=WINDOW,
        watches_due=[
            Watch(
                user_id=alice.id,
                name="Fresh",
                url="https://example.com/fresh",
                recurrence_rule="weekly",
                next_due_at=berlin("2026-08-01T09:00"),
            ),
            Watch(
                user_id=alice.id,
                name="Later today",
                url="https://example.com/later",
                recurrence_rule="weekly",
                next_due_at=berlin("2026-09-04T15:00"),
                last_checked_at=berlin("2026-08-28T15:00"),
            ),
        ],
    )

    text = _text_of(render_slack(briefing))

    assert "Fresh> · never swept" in text
    assert "Later today> · due today" in text


# --- The mail ----------------------------------------------------------------


def _every_section(alice: Account) -> Briefing:
    maria = Contact(user_id=alice.id, name="Maria")
    deal = Deal(
        user_id=alice.id,
        title="Big deal",
        stage="proposal",
        stage_changed_at=berlin("2026-08-20T09:00"),
        expected_close_date=date(2026, 8, 30),
        contact=maria,
    )
    tender = Deal(
        user_id=alice.id,
        title="Tender",
        stage="draft",
        deal_kind="tender",
        stage_changed_at=berlin("2026-08-20T09:00"),
        submission_deadline=berlin("2026-09-07T12:00"),
    )
    lost = Deal(
        user_id=alice.id,
        title="Lost one",
        stage="lost",
        stage_changed_at=berlin("2026-06-20T09:00"),
        lost_category="timing",
        revisit_at=date(2026, 9, 1),
    )
    return Briefing(
        user=_user(alice, name="Alice"),
        window=WINDOW,
        tender_deadlines=[tender],
        overdue_tasks=[_task(alice, "Late", berlin("2026-09-01T23:59"), priority=2)],
        tasks_today=[_task(alice, "Today", berlin("2026-09-04T23:59"))],
        interactions_today=[
            Interaction(
                user_id=alice.id,
                subject="Kickoff",
                kind="meeting",
                occurred_at=berlin("2026-09-04T10:00"),
                contacts=[maria],
            )
        ],
        unconfirmed_interactions=[
            Interaction(
                user_id=alice.id,
                subject="Lunch",
                kind="meeting",
                occurred_at=berlin("2026-09-01T12:00"),
            )
        ],
        watches_due=[
            Watch(
                user_id=alice.id,
                name="TED",
                url="https://ted.europa.eu/",
                recurrence_rule="weekly",
                next_due_at=berlin("2026-09-04T09:00"),
            )
        ],
        captures_waiting=[
            _capture(alice, "Jane", berlin("2026-08-30T09:00"), url="https://x.test/j")
        ],
        stalled_deals=[deal],
        overdue_deals=[deal],
        revisit_deals=[lost],
        keep_in_touch=[
            DueContact(
                contact=maria,
                reasons=["interval"],
                last_contact_at=None,
                days_quiet=45,
                last_interaction=Interaction(subject="Rahmenvertrag"),
            )
        ],
    )


SECTION_TITLES = [
    "Tender deadlines",
    "Overdue",
    "Due today",
    "On the calendar today",
    "Planned, never confirmed",
    "Sources to sweep",
    "People to write to",
    "Deals with no next step",
    "Deals past expected close",
    "Lost deals to revisit",
    "Keep in touch",
]


def test_the_mail_has_every_section_in_slacks_order_in_text_and_html(alice: Account) -> None:
    briefing = _every_section(alice)

    mail = briefing_mail(briefing, "https://crm.example.com")

    positions = [mail.text.index(f"{title} (") for title in SECTION_TITLES]
    assert positions == sorted(positions)
    html_positions = [mail.html.index(f"{title} (") for title in SECTION_TITLES]
    assert html_positions == sorted(html_positions)
    # The same wording as Slack's lines, minus the markup.
    assert "• ❗ Late · 3 days overdue" in mail.text
    assert "• 10:00 · Kickoff · meeting · with Maria" in mail.text
    assert "<strong>Late</strong>" in mail.html
    assert (
        mail.subject
        == "tinyCRM briefing · Fri 4 Sep: " + render_slack(briefing)["text"].split(": ", 1)[1]
    )
    assert mail.to_address == "alice@example.com"
    assert "Friday, 4 September 2026" in mail.text
    assert "Friday, 4 September 2026" in mail.html


def test_the_mail_links_to_the_app_and_to_the_notification_settings(alice: Account) -> None:
    mail = briefing_mail(Briefing(user=_user(alice), window=WINDOW), "https://crm.example.com/")

    for body in (mail.text, mail.html):
        links = set(re.findall(r"https://[^\s\"'<>)]+", body))
        assert "https://crm.example.com/account#notifications" in links
        assert {urlsplit(link).netloc for link in links} >= {"crm.example.com"}


def test_the_mail_lists_every_line_where_slack_stops_at_the_cap(alice: Account) -> None:
    briefing = Briefing(
        user=_user(alice),
        window=WINDOW,
        overdue_tasks=[
            _task(alice, f"Task {n:02d}", berlin("2026-09-01T23:59")) for n in range(20)
        ],
    )

    mail = briefing_mail(briefing, "https://crm.example.com")
    slack = _text_of(render_slack(briefing))

    assert "Overdue (20)" in mail.text
    assert mail.text.count("• ") == 20
    assert mail.html.count("<li") == 20
    assert "Task 19" in mail.text and "Task 19" in mail.html
    assert slack.count("• ") == MAX_LINES
    assert "Task 19" not in slack
    assert "…and 5 more" in slack
    assert "more" not in mail.text.replace("Open tinyCRM", "")


def test_a_section_loaded_in_part_counts_all_of_it_in_slack_and_the_mail(
    alice: Account,
) -> None:
    due = [
        DueContact(
            contact=Contact(user_id=alice.id, name=f"Contact {n:02d}"),
            reasons=["interval"],
            last_contact_at=None,
            days_quiet=45,
        )
        for n in range(KEEP_IN_TOUCH_LISTED)
    ]
    briefing = Briefing(
        user=_user(alice), window=WINDOW, keep_in_touch=due, keep_in_touch_total=300
    )

    mail = briefing_mail(briefing, "https://crm.example.com/")
    slack = _text_of(render_slack(briefing))

    assert "*Keep in touch* (300)" in slack
    assert f"…and {300 - MAX_LINES} more" in slack
    for body in (mail.text, mail.html):
        assert "Keep in touch (300)" in body
        assert f"…and {300 - KEEP_IN_TOUCH_LISTED} more" in body
        assert "https://crm.example.com/keep-in-touch" in body


def test_a_clear_day_says_so_in_the_mail_too(alice: Account) -> None:
    mail = briefing_mail(Briefing(user=_user(alice), window=WINDOW), "https://crm.example.com")

    assert "Clear day" in mail.text
    assert "Clear day" in mail.html
    assert mail.subject == "tinyCRM briefing · Fri 4 Sep: nothing due"


def test_the_mail_escapes_what_was_typed_in(alice: Account) -> None:
    briefing = Briefing(
        user=_user(alice, name="<b>Alice</b>"),
        window=WINDOW,
        overdue_tasks=[_task(alice, "<script>alert(1)</script> & co", berlin("2026-09-01T23:59"))],
    )

    mail = briefing_mail(briefing, "https://crm.example.com")

    assert "<script>" not in mail.html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; co" in mail.html
    assert "<b>Alice</b>" not in mail.html
    # Plain text is not markup.
    assert "<script>alert(1)</script> & co" in mail.text


def test_only_web_addresses_become_links_in_the_mail(alice: Account) -> None:
    briefing = Briefing(
        user=_user(alice),
        window=WINDOW,
        captures_waiting=[
            _capture(alice, "Evil", berlin("2026-09-01T09:00"), url="javascript:alert(1)"),
            _capture(
                alice, "Fine", berlin("2026-09-01T09:00"), url="https://example.com/x?a=1&b=2"
            ),
        ],
    )

    mail = briefing_mail(briefing, "https://crm.example.com")

    assert "javascript:" not in mail.html
    assert "Evil" in mail.html
    assert '<a href="https://example.com/x?a=1&amp;b=2"' in mail.html
    assert "Fine (https://example.com/x?a=1&b=2)" in mail.text
    assert "javascript:" not in mail.text


def test_a_malformed_url_does_not_break_the_mail(alice: Account) -> None:
    briefing = Briefing(
        user=_user(alice),
        window=WINDOW,
        captures_waiting=[
            _capture(alice, "Broken", berlin("2026-09-01T09:00"), url="http://[abc"),
        ],
    )

    mail = briefing_mail(briefing, "https://crm.example.com")

    assert "Broken" in mail.html
    assert "Broken" in mail.text
    assert "http://[abc" not in mail.html


def test_rates_round_half_up_like_the_page() -> None:
    from app.digest import format_rate
    from app.schemas.metrics import Rate

    assert format_rate(Rate(rate=0.125, advanced=1, out_of=8)) == "13% · 1 of 8"


# --- Delivery ----------------------------------------------------------------


class _Posted:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, webhook_url: str, payload: dict[str, Any]) -> None:
        self.calls.append((webhook_url, payload))


async def _choose_slack(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Accounts default to the briefing by mail; the script posts to Slack."""
    async with session_factory() as session:
        for user in await session.scalars(select(User)):
            user.briefing_channel = "slack"
        await session.commit()


async def test_one_message_per_active_user_and_none_for_a_deactivated_one(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _seed(
        session_factory,
        User(
            id=uuid.uuid4(),
            email="carol@example.com",
            hashed_password="x",
            is_active=False,
            is_verified=True,
        ),
        _task(alice, "Alice's task", berlin("2026-09-04T23:59")),
        _task(bob, "Bob's task", berlin("2026-09-01T23:59")),
    )
    await _choose_slack(session_factory)
    posted = _Posted()

    briefings = await send_briefings(
        session_factory,
        webhook_url="https://hooks.slack.test/abc",
        tz=BERLIN,
        now=NOW,
        post=posted,
    )

    assert [b.user.email for b in briefings] == ["alice@example.com", "bob@example.com"]
    assert [url for url, _ in posted.calls] == ["https://hooks.slack.test/abc"] * 2
    assert posted.calls[0][1]["text"] == "Fri 4 Sep: 1 due today"
    assert posted.calls[1][1]["text"] == "Fri 4 Sep: 1 overdue"


async def test_a_refused_delivery_ends_the_run(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await _choose_slack(session_factory)

    def refuse(webhook_url: str, payload: dict[str, Any]) -> None:
        raise SlackDeliveryError("Slack refused the message: HTTP 404 no_service")

    with pytest.raises(SlackDeliveryError, match="no_service"):
        await send_briefings(
            session_factory,
            webhook_url="https://hooks.slack.test/abc",
            tz=BERLIN,
            now=NOW,
            post=refuse,
        )


class _Response(io.BytesIO):
    """Just enough of an HTTPResponse to be used as a context manager."""

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def test_slack_saying_ok_is_a_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[urllib.request.Request] = []

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        seen.append(request)
        return _Response(b"ok")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    post_to_slack("https://hooks.slack.test/abc", {"text": "hi", "blocks": []})

    (request,) = seen
    assert request.full_url == "https://hooks.slack.test/abc"
    assert request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/json"
    assert request.data == b'{"text": "hi", "blocks": []}'


def test_a_4xx_from_slack_is_reported_with_its_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        raise urllib.error.HTTPError(
            request.full_url,
            404,
            "Not Found",
            # HTTPError wants real response headers here; nothing under test
            # reads them, and building a Message just to satisfy the signature
            # would say less about the case than this does.
            None,  # type: ignore[arg-type]
            io.BytesIO(b"no_service"),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(SlackDeliveryError, match="HTTP 404 no_service"):
        post_to_slack("https://hooks.slack.test/abc", {"text": "hi", "blocks": []})


def test_a_200_that_is_not_ok_is_not_a_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    # A captive portal or a misrouted proxy answers 200 with HTML.
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout: _Response(b"<html>login</html>")
    )

    with pytest.raises(SlackDeliveryError, match="unexpected reply"):
        post_to_slack("https://hooks.slack.test/abc", {"text": "hi", "blocks": []})


def test_a_webhook_without_a_scheme_is_permanent(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        raise urllib.error.URLError("unknown url type: hooks.slack.test/abc")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(PermanentSlackError):
        post_to_slack("hooks.slack.test/abc", {})


def test_an_unreachable_slack_is_reported_without_the_webhook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        raise urllib.error.URLError(OSError("Name or service not known"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(SlackDeliveryError) as excinfo:
        post_to_slack("https://hooks.slack.test/secret-token", {"text": "hi", "blocks": []})

    # The URL is a credential; the error goes to the job log.
    assert "secret-token" not in str(excinfo.value)
    assert "Name or service not known" in str(excinfo.value)


def test_the_window_survives_a_dst_switch() -> None:
    # 25 October 2026: clocks go back in Berlin, the day is 25 hours long.
    # Compared as instants — subtracting two datetimes that share a tzinfo
    # ignores the offsets, which is exactly the trap the window avoids.
    window = DayWindow.containing(datetime(2026, 10, 25, 7, 0, tzinfo=BERLIN), BERLIN)
    assert window.end.astimezone(UTC) - window.start.astimezone(UTC) == timedelta(hours=25)


# --- The endpoint ------------------------------------------------------------
#
# GET /briefing serves the same gather_briefing() to the dashboard. What it
# picks up is covered above; these prove the wiring: whose rows, which day,
# and that the day counts come from the operator's calendar, not the client's.


@pytest.fixture
def pinned_clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """Pin the endpoint's clock and timezone; returns a setter for the time."""
    monkeypatch.setattr(settings, "briefing_timezone", "Europe/Berlin")

    def pin(moment: datetime) -> None:
        app.dependency_overrides[current_time] = lambda: moment

    pin(NOW)
    return pin


async def test_the_briefing_endpoint_needs_a_login(client: AsyncClient) -> None:
    response = await client.get("/briefing/")
    assert response.status_code == 401


async def test_the_endpoint_serves_todays_briefing_with_its_day_counts(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    contact = Contact(user_id=alice.id, name="Maria")
    await _seed(
        session_factory,
        _task(alice, "Slipped", berlin("2026-09-02T23:59"), priority=2),
        _task(alice, "Due tonight", berlin("2026-09-04T23:59"), recurrence_rule="weekly"),
        _interaction(
            alice, "Kickoff", berlin("2026-09-04T10:00"), kind="meeting", contacts=[contact]
        ),
        _interaction(alice, "Forgotten follow-up", berlin("2026-09-01T11:00")),
        _watch(alice, "karriere", berlin("2026-09-04T15:00")),
        _capture(alice, "Jane Doe", berlin("2026-08-20T09:00"), url="https://example.com/jane"),
        _deal(
            alice,
            "Quiet proposal",
            berlin("2026-08-23T09:00"),
            contact=contact,
            expected_close_date=date(2026, 9, 1),
        ),
        _deal(
            alice,
            "BBG IT-DL",
            berlin("2026-08-23T09:00"),
            stage="draft",
            deal_kind="tender",
            submission_deadline=berlin("2026-09-07T12:00"),
        ),
    )

    response = await client.get("/briefing/", headers=alice.headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["date"] == "2026-09-04"
    assert body["timezone"] == "Europe/Berlin"

    [slipped] = body["overdue_tasks"]
    assert (slipped["title"], slipped["days_late"], slipped["priority"]) == ("Slipped", 2, 2)
    [tonight] = body["tasks_today"]
    assert (tonight["title"], tonight["days_late"], tonight["repeats"]) == ("Due tonight", 0, True)

    [kickoff] = body["interactions_today"]
    assert (kickoff["subject"], kickoff["kind"], kickoff["with_names"]) == (
        "Kickoff",
        "meeting",
        ["Maria"],
    )
    [forgotten] = body["unconfirmed_interactions"]
    assert (forgotten["subject"], forgotten["days_late"]) == ("Forgotten follow-up", 3)

    [watch] = body["watches_due"]
    assert (watch["name"], watch["never_swept"], watch["days_late"]) == ("karriere", True, 0)

    [capture] = body["captures_waiting"]
    assert (capture["display_name"], capture["days_waiting"]) == ("Jane Doe", 15)

    [deal] = body["stalled_deals"]
    assert (deal["title"], deal["stage"], deal["contact_name"], deal["days_in_stage"]) == (
        "Quiet proposal",
        "proposal",
        "Maria",
        12,
    )
    # The same deal, asked a different question: its forecast has expired too.
    [expired] = body["overdue_deals"]
    assert (
        expired["title"],
        expired["stage"],
        expired["contact_name"],
        expired["expected_close_date"],
        expired["days_overdue"],
    ) == ("Quiet proposal", "proposal", "Maria", "2026-09-01", 3)

    [tender] = body["tender_deadlines"]
    assert (tender["title"], tender["organization_name"], tender["fit"], tender["days_left"]) == (
        "BBG IT-DL",
        None,
        None,
        3,
    )
    assert tender["submission_deadline"].startswith("2026-09-07T10:00:00")


async def test_the_endpoint_lists_lost_deals_to_revisit(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _deal(
            alice,
            "Not this quarter",
            berlin("2026-06-01T09:00"),
            stage="lost",
            contact=Contact(user_id=alice.id, name="Maria"),
            lost_category="timing",
            revisit_at=date(2026, 9, 1),
        ),
    )

    body = (await client.get("/briefing/", headers=alice.headers)).json()

    [revisit] = body["revisit_deals"]
    assert (
        revisit["title"],
        revisit["contact_name"],
        revisit["lost_category"],
        revisit["revisit_at"],
        revisit["days_since_revisit"],
    ) == ("Not this quarter", "Maria", "timing", "2026-09-01", 3)


async def test_the_endpoints_today_is_the_operators_not_utcs(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    # 22:30Z on the 4th is already 00:30 on the 5th in Berlin: the task due
    # on the 4th has become one day late, though UTC still calls it today.
    pinned_clock(datetime(2026, 9, 4, 22, 30, tzinfo=UTC))
    await _seed(session_factory, _task(alice, "Due on the 4th", berlin("2026-09-04T23:59")))

    body = (await client.get("/briefing/", headers=alice.headers)).json()

    assert body["date"] == "2026-09-05"
    assert body["tasks_today"] == []
    assert [(t["title"], t["days_late"]) for t in body["overdue_tasks"]] == [("Due on the 4th", 1)]


async def test_the_endpoint_shows_nobody_elses_day(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    bob: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        _task(alice, "Alice's overdue", berlin("2026-09-01T23:59")),
        _interaction(alice, "Alice's meeting", berlin("2026-09-04T10:00")),
        _watch(alice, "alices", berlin("2026-09-01T09:00")),
        _capture(alice, "Alice's capture", berlin("2026-09-01T09:00")),
        _deal(
            alice, "Alice's deal", berlin("2026-09-01T09:00"), expected_close_date=date(2026, 9, 1)
        ),
        _deal(
            alice,
            "Alice's tender",
            berlin("2026-09-01T09:00"),
            deal_kind="tender",
            submission_deadline=berlin("2026-09-07T12:00"),
        ),
        _deal(
            alice,
            "Alice's lost deal",
            berlin("2026-09-01T09:00"),
            stage="lost",
            revisit_at=date(2026, 9, 1),
        ),
    )

    body = (await client.get("/briefing/", headers=bob.headers)).json()

    for section in (
        "overdue_tasks",
        "tasks_today",
        "interactions_today",
        "unconfirmed_interactions",
        "watches_due",
        "captures_waiting",
        "stalled_deals",
        "overdue_deals",
        "tender_deadlines",
        "revisit_deals",
    ):
        assert body[section] == [], section


def _http_error(code: int) -> Callable[[urllib.request.Request, float], _Response]:
    def fake(request: urllib.request.Request, timeout: float) -> _Response:
        raise urllib.error.HTTPError(
            request.full_url,
            code,
            "x",
            None,  # type: ignore[arg-type]
            io.BytesIO(b"nope"),
        )

    return fake


@pytest.mark.parametrize("code", [429, 500, 503])
def test_slack_being_busy_or_down_is_transient(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", _http_error(code))

    with pytest.raises(TransientSlackError):
        post_to_slack("https://hooks.slack.test/abc", {})


@pytest.mark.parametrize("code", [400, 403, 404, 410])
def test_slack_refusing_the_message_is_permanent(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", _http_error(code))

    with pytest.raises(PermanentSlackError):
        post_to_slack("https://hooks.slack.test/abc", {})


def test_a_200_that_is_not_ok_is_permanent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: _Response(b"<html>"))

    with pytest.raises(PermanentSlackError):
        post_to_slack("https://hooks.slack.test/abc", {})


@pytest.mark.parametrize(
    "error", [urllib.error.URLError(OSError("dns")), TimeoutError("read timed out")]
)
def test_a_network_error_or_a_slow_read_is_transient_and_hides_the_webhook(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fake(request: urllib.request.Request, timeout: float) -> _Response:
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", fake)

    with pytest.raises(TransientSlackError) as excinfo:
        post_to_slack("https://hooks.slack.test/secret-token", {})

    assert "secret-token" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None


def test_an_invalid_webhook_is_permanent_and_is_not_quoted() -> None:
    with pytest.raises(PermanentSlackError) as excinfo:
        post_to_slack("not-a-url-secret-token", {})

    assert "secret-token" not in str(excinfo.value)


async def test_the_endpoint_lists_contacts_to_keep_in_touch_with(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    bob: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    maria = Contact(
        user_id=alice.id, name="Maria", keep_in_touch_days=30, created_at=datetime(2026, 7, 5, 8, 0)
    )
    call = _interaction(alice, "Rahmenvertrag", berlin("2026-07-20T10:00"), kind="call")
    call.contacts.append(maria)
    await _seed(
        session_factory,
        maria,
        call,
        Contact(user_id=bob.id, name="Bob's", keep_in_touch_days=30),
    )

    body = (await client.get("/briefing/", headers=alice.headers)).json()

    [row] = body["keep_in_touch"]
    assert (row["name"], row["days_quiet"], row["reasons"], row["last_subject"]) == (
        "Maria",
        46,
        ["interval"],
        "Rahmenvertrag",
    )
    assert (await client.get("/briefing/", headers=bob.headers)).json()["keep_in_touch"] == []


async def test_the_endpoint_caps_the_keep_in_touch_rows_and_counts_all_of_them(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    await _seed(
        session_factory,
        *[
            Contact(
                user_id=alice.id,
                name=f"Contact {n:03}",
                keep_in_touch_days=30,
                created_at=datetime(2026, 1, 5, 8, 0),
            )
            for n in range(KEEP_IN_TOUCH_LISTED + 7)
        ],
    )

    body = (await client.get("/briefing/", headers=alice.headers)).json()

    assert len(body["keep_in_touch"]) == KEEP_IN_TOUCH_LISTED
    assert body["keep_in_touch_total"] == KEEP_IN_TOUCH_LISTED + 7


# --- Sequences (#548) ---------------------------------------------------------


def _enrollment(
    account: Account,
    deal: Deal,
    *,
    status: str = "active",
    open_task: Task | None = None,
    ended_at: datetime | None = None,
    steps: int = 3,
    open_position: int = 2,
) -> SequenceEnrollment:
    enrollment = SequenceEnrollment(
        user_id=account.id,
        deal_id=deal.id,
        template_name="Letter + LinkedIn",
        status=status,
        started_at=berlin("2026-08-20T09:00"),
        ended_at=ended_at,
    )
    enrollment.steps = [
        SequenceEnrollmentStep(
            position=position,
            offset_days=1,
            channel="letter",
            title="Step",
            status="open" if open_task is not None and position == open_position else "pending",
            task_id=open_task.id if open_task is not None and position == open_position else None,
        )
        for position in range(1, steps + 1)
    ]
    return enrollment


async def test_a_sequence_step_says_which_step_it_is_and_is_counted(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    the_deal = _deal(alice, "ACME", berlin("2026-08-23T09:00"), id=uuid.uuid4())
    due = _task(alice, "Send LinkedIn request", berlin("2026-09-03T23:59"), id=uuid.uuid4())
    plain = _task(alice, "Plain", berlin("2026-09-04T23:59"), id=uuid.uuid4())
    await _seed(session_factory, the_deal, due, plain)
    await _seed(session_factory, _enrollment(alice, the_deal, open_task=due))

    briefing = await _briefing_for(session_factory, alice)

    assert briefing.sequence_steps == {due.id: (2, 3)}
    assert briefing.sequence_steps_due == 1
    [overdue] = [s for s in briefing_sections(briefing) if s.title == "Overdue"]
    assert "step 2 of 3" in "".join(span.text for span in overdue.lines[0])
    assert "1 sequence steps due" in briefing_summary(briefing)
    body = (await client.get("/briefing/", headers=alice.headers)).json()
    assert body["sequence_steps_due"] == 1
    [row] = body["overdue_tasks"]
    assert (row["sequence_step"], row["sequence_step_count"]) == (2, 3)
    assert body["tasks_today"][0]["sequence_step"] is None


async def test_a_sequence_that_ended_in_a_reply_is_listed_since_the_previous_weekday(
    session_factory: async_sessionmaker[AsyncSession],
    client: AsyncClient,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    fresh = _deal(alice, "Answered", berlin("2026-08-23T09:00"), id=uuid.uuid4())
    old = _deal(alice, "Answered long ago", berlin("2026-08-23T09:00"), id=uuid.uuid4())
    other = _deal(alice, "Stopped by hand", berlin("2026-08-23T09:00"), id=uuid.uuid4())
    await _seed(session_factory, fresh, old, other)
    await _seed(
        session_factory,
        _enrollment(alice, fresh, status="replied", ended_at=berlin("2026-09-03T16:00")),
        _enrollment(alice, old, status="replied", ended_at=berlin("2026-09-02T16:00")),
        _enrollment(alice, other, status="stopped", ended_at=berlin("2026-09-03T16:00")),
    )

    briefing = await _briefing_for(session_factory, alice)

    assert [r.deal.title for r in briefing.sequences_replied] == ["Answered"]
    assert not briefing.is_empty
    [section] = [s for s in briefing_sections(briefing) if s.title == "Replied, sequence stopped"]
    assert "Answered" in "".join(span.text for span in section.lines[0])
    body = (await client.get("/briefing/", headers=alice.headers)).json()
    assert [r["deal_title"] for r in body["sequences_replied"]] == ["Answered"]


async def test_on_a_monday_the_replies_since_friday_are_listed(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    monday = DayWindow.containing(berlin("2026-09-07T07:00"), BERLIN)
    friday_reply = _deal(alice, "Friday", berlin("2026-08-23T09:00"), id=uuid.uuid4())
    thursday_reply = _deal(alice, "Thursday", berlin("2026-08-23T09:00"), id=uuid.uuid4())
    await _seed(session_factory, friday_reply, thursday_reply)
    await _seed(
        session_factory,
        _enrollment(alice, friday_reply, status="replied", ended_at=berlin("2026-09-04T15:00")),
        _enrollment(alice, thursday_reply, status="replied", ended_at=berlin("2026-09-03T15:00")),
    )

    async with session_factory() as session:
        user = await session.get(User, alice.id)
        assert user is not None
        briefing = await gather_briefing(session, user, monday)

    assert [r.deal.title for r in briefing.sequences_replied] == ["Friday"]
